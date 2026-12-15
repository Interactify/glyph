"""A second opinion on a plan: when one is owed, what the reviewer is told, and how it is labelled.

What matters gets a second opinion (docs/harness.md, law 10). Two models planned the same
multi-repository change; each found what the other missed, and one made a plausible false claim.
The person usually runs one model, so the second opinion is most often that model again with a
fresh context and read-only tools — useful, because the planner's context is full of its own
reasoning, and labelled as exactly that, never as an independent model it is not.

This module is the rule and the words; the engine (`Engine._second_opinion`) runs it.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass, field

from glyph.agent.citations import Checked, find_citations, why_unconfirmed

#: The reviewer's wall-clock bound. It also has its own step cap (`SECOND_OPINION_MAX_STEPS`); this
#: is the deadline for a model that answers slowly rather than one that takes many steps.
SECOND_OPINION_TIMEOUT_S = 300.0

#: Hard step cap for a second opinion run. Without a dedicated cap, `llm_max_steps = 0` (unlimited)
#: let a reviewer spend 30–55 sequential read-only turns opening files until the wall-clock deadline
#: cut it off. With the full dependency tree in the prompt, a thorough review needs far fewer steps.
SECOND_OPINION_MAX_STEPS = 16

#: How far into that bound the reviewer is told to stop investigating and write what it has, in one
#: last turn with no tools. Cut off at the bound itself, ten minutes of checking were thrown away
#: and the person got only "it took longer than 600 seconds" (2026-10-15, 55 read-only calls).
WRAP_UP_AT = 0.8

#: The plan reviewer's last turn. The CHECKED line is read in code: the partial verdict says how
#: much of the review it rests on, so it never reads as a full one.
WRAP_UP = ("Time is nearly up, and you can no longer use tools. Stop investigating and write your "
           "second opinion now, from what you have already checked, in the form asked for. A claim "
           "you did not get to is unverified, never confirmed. Just before the VERDICT line, add one "
           "line `CHECKED: <n> of 5` — how many of the five claims you actually checked against the "
           "code.")

#: The second check's last turn: the verdicts it reached, in the JSON asked for.
WRAP_UP_FINDINGS = ("Time is nearly up, and you can no longer use tools. Stop investigating and give "
                    "your verdicts now, from what you have already read, ending with the JSON asked "
                    "for. A finding you did not get to is unverified, never confirmed.")

#: Why a finding the second check never reached reads as unverified.
NOT_REACHED = "not checked before the time limit"

#: An answer citing at least this many file references argues from the code at length — a plan in
#: prose, even when no task tree was written.
MIN_CITED = 5

#: Session kinds that never get one. They are themselves a judgement (review, explore), turn one into
#: board items (findings), only record what a repository is (diagnose), or have nobody reading the
#: conversation while the review would hold the one shared queue for up to ten minutes: a user
#: test (usertest), an issue/PR run (github), a cron's run
#: (scheduled). Fix and build runs (a session with a proposal) and autopilot's unattended runs are
#: left out by `eligible_run`'s own arguments — they have no kind of their own.
NEVER_KINDS = frozenset({"review", "explore", "findings", "diagnose",
                         "usertest", "github", "scheduled",
                         # nobody is reading an ideas run, and file_ideas checks each idea's
                         # sources on its own
                         "ideas",
                         # the second check of findings is itself the judgement
                         "check",
                         # nobody is reading a survey run, and every finding it files is checked
                         "survey"})

#: The reviewer's whole tool set. Anything else a registry holds — a writer, or a tool nobody named
#: (an MCP server's) — is taken out, so `find_tool` cannot fetch it back.
READS = frozenset({"files", "code_search", "find_tool", "preview", "search",
                   "recall", "skills", "vision"})
#: What it is shown first: the verifier's core minus the shell, which can write.
CORE = frozenset({"files", "code_search", "find_tool", "preview"})

#: How many reviewed answers are remembered (per server lifetime) so none is reviewed twice. A key
#: is recorded BEFORE its review runs, so a review that crashed or timed out is not retried for the
#: same answer — one failed attempt, one note, not a loop.
REMEMBERED_ANSWERS = 500

#: Said, once, when the run is stopped while the review is under way.
STOPPED_NOTICE = "The run was stopped before the second opinion finished."

#: The reviewed answer, tree and citation list are each cut to this many characters.
MAX_ANSWER_CHARS = 8000
MAX_TREE_CHARS = 24000
MAX_LISTED = 40

INSTRUCTION = """\
You are giving a second opinion on a plan or an answer for the request below. \
You can read the code but not change it, and there is no one to ask.

Name the five claims the plan leans on most — especially where one part calls, reads or displays \
another, or one task produces a contract consumed by another. For a task tree, the outline below \
already lists every task's `after`, `interfaces`, `done when` and `checks`: audit the dependency \
graph from that outline instead of opening every blueprint file. For code claims, try to disprove \
each with code_search and files rather than trusting prose. Report each as confirmed (file:line or \
task id), refuted (what shows otherwise), or unverified. Then note what is missing or wrong in the \
order of work. Cite file:line for every code claim from a file you read. The answer's checked file \
references are listed below.

Only once you have tried and failed to disprove the claims may you agree, in one sentence; do not \
invent problems or restate the plan. At most 300 words. Answer in the request's language.

End with one last line, in English whatever language you answer in: `VERDICT: holds` when every \
claim was confirmed, `VERDICT: problems` when one was refuted or something is missing or wrong, \
otherwise `VERDICT: unsure`."""

#: The verdicts the reviewer's last line may give. `holds`: every claim it named was confirmed;
#: `problems`: one was refuted, or something is missing or wrong; `unsure`: neither could be shown.
#: Anything else — a missing line, a word not on this list, two of them — is NO verdict (""), which
#: the conversation shows as "read its notes" and never as a pass.
REVIEW_VERDICTS = ("holds", "problems", "unsure")

_VERDICT_LINE = re.compile(r"^\W*verdict\b\W*(.*)$", re.IGNORECASE)
#: What may follow "VERDICT:": the bare word, then at most a period. No parenthetical — one can say
#: anything ("holds (but src/a.py:3 is refuted)") — and no trailing clause either: "holds,
#: except src/a.py:3 is refuted" and "mostly holds" are not a pass — nor any other verdict.
_VERDICT_WORD = re.compile(r"^(holds|problems|unsure)\s*\.?$", re.IGNORECASE)


def eligible_run(*, kind: str, force_skill: str, run_mode: str, deep_research: bool,
                 proposal: bool = False, unattended: bool = False) -> bool:
    """Whether a finished top-level run may get a second opinion at all.

    Sub-agents and the verifier never reach a run's tail — they are `run_agent` calls inside it —
    so they need no rule here. A plan-task run is left out by ruling: it plans and hands straight
    over to execution. `proposal`: the session fixes or builds a proposal (Improve, autopilot);
    `unattended`: nobody is behind the session."""
    if deep_research or run_mode == "execute_plan" or force_skill == "plan-task":
        return False
    if proposal or unattended:
        return False
    return (kind or "normal") not in NEVER_KINDS


def wants_second_opinion(answer: str, wrote_tree: bool, *, changed_files: bool = False) -> bool:
    """The run wrote or replaced a task tree (`wrote_tree`: a task_write that succeeded, on a plan
    a person will be offered), or it changed no files and its answer cites at least MIN_CITED file
    references — an investigation or a plan in prose. An answer citing the files it just changed is
    a report of finished work; the verifier's business, not this."""
    if wrote_tree:
        return True
    return not changed_files and len(find_citations(answer or "")) >= MIN_CITED


def review_label(reviewer_model: str | None, run_model: str | None) -> str:
    """Named only when it really is another model — read off the clients that were built, because a
    configured `verification_model` is overridden by single-model mode."""
    if reviewer_model and reviewer_model != run_model:
        return f"model {reviewer_model}"
    return "same model, fresh context"


def answer_key(session_id: str, answer: str, tree: str) -> str:
    return hashlib.sha256(f"{session_id}\0{answer}\0{tree}".encode()).hexdigest()


def _format_checks(checks: list) -> str:
    parts: list[str] = []
    for c in checks or []:
        if not isinstance(c, dict):
            continue
        t = c.get("type") or ""
        val = c.get("cmd") or c.get("command") or c.get("path") or c.get("url") or ""
        if t and val:
            parts.append(f"{t}({val})")
        elif t:
            parts.append(str(t))
    return ", ".join(parts)


def render_tree(nodes: list, header: str = "") -> str:
    """The task tree as an outline the reviewer can read: every node's title, dependency edges
    (`after`), checks, interfaces, and what a leaf is checked by. Pure text; bounded."""
    by_id = {n.id: n for n in nodes}
    roots = [n for n in nodes if not getattr(n, "parent", None) or n.parent not in by_id]
    lines: list[str] = [header] if header else []
    seen: set[str] = set()

    def walk(n, depth: int) -> None:
        if n.id in seen:
            return
        seen.add(n.id)
        pad = "  " * depth
        lines.append(f"{pad}- [{n.id}] {n.title}")
        children = getattr(n, "children", None) or []
        after = getattr(n, "after", None) or []
        if after:
            lines.append(f"{pad}    after: {', '.join(str(a) for a in after)}")
        elif not children:
            lines.append(f"{pad}    after: (none)")
        checks_str = _format_checks(getattr(n, "checks", None) or [])
        if checks_str:
            lines.append(f"{pad}    checks: {checks_str[:300]}")
        for label, value in (("does", getattr(n, "body", "")),
                             ("done when", getattr(n, "acceptance", "")),
                             ("interfaces", getattr(n, "interfaces", ""))):
            value = " ".join((value or "").split())
            if value:
                lines.append(f"{pad}    {label}: {value[:400]}")
        for cid in children:
            if cid in by_id:
                walk(by_id[cid], depth + 1)

    for r in roots:
        walk(r, 0)
    text = "\n".join(lines)
    return text if len(text) <= MAX_TREE_CHARS else text[:MAX_TREE_CHARS] + "\n… (cut)"


def render_checked(checked: list[Checked]) -> str:
    """One line per checked citation: confirmed, or why not."""
    out = []
    for k in checked[:MAX_LISTED]:
        verdict = "confirmed" if k.status == "ok" else f"NOT confirmed — {why_unconfirmed(k)}"
        out.append(f"- `{k.citation.raw}`: {verdict}")
    if len(checked) > MAX_LISTED:
        out.append(f"- and {len(checked) - MAX_LISTED} more")
    return "\n".join(out)


def review_task(request: str, answer: str, tree: str, checked: list[Checked]) -> str:
    """What the reviewer is handed: the request, the work, and what the citation check found."""
    parts = [f"THE PERSON'S REQUEST:\n{(request or '').strip()[:2000]}"]
    if tree.strip():
        parts.append(f"THE TASK TREE THAT WAS WRITTEN:\n{tree.strip()}")
    if (answer or "").strip():
        a = answer.strip()
        parts.append("THE ANSWER:\n" + (a if len(a) <= MAX_ANSWER_CHARS
                                        else a[:MAX_ANSWER_CHARS] + "\n… (cut)"))
    if checked:
        parts.append("THE ANSWER'S FILE REFERENCES, CHECKED AGAINST THE CODE:\n"
                     + render_checked(checked))
    parts.append("Give your second opinion.")
    return "\n\n".join(parts)


def plain(text: str) -> str:
    """Markdown emphasis and code marks removed: the message is shown as a plain-text note."""
    return re.sub(r"\*\*|__|`", "", text or "")


def message(label: str, reply: str, note: str | None) -> str:
    """The one message the conversation gets, as plain words (it is shown as a note)."""
    text = f"Second opinion ({label}):\n\n{plain((reply or '').strip())}"
    return f"{text}\n\n{plain(note)}" if note else text


def parse_review_verdict(reply: str) -> tuple[str, str]:
    """The verdict on the reply's last line, and the reply without that line.

    Lenient about the dress — `**Verdict:** Problems.`, `verdict - holds`, a code mark — and strict
    about the word: one of REVIEW_VERDICTS on its own (a period may follow), or
    there is no verdict (""). Only the LAST
    non-empty line is read, because that is where it was asked for; a "verdict" said mid-review is
    prose. A line that names no clear verdict is left in the text, so the reader still sees it."""
    text = (reply or "").rstrip()
    lines = text.split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return "", text
    m = _VERDICT_LINE.match(lines[-1].strip().replace("*", "").replace("`", "").replace("_", " "))
    if not m:
        return "", text
    word = _VERDICT_WORD.match(m.group(1).strip())
    if not word:
        return "", text
    return word.group(1).lower(), "\n".join(lines[:-1]).rstrip()


def answer_digest(answer: str) -> str:
    """Which answer a review checked: a digest of the exact text it was handed (UTF-8). The
    conversation finds the report by it — position cannot say, because a run's messages are written
    when it ends and the person's next message the moment it is sent. The frontend computes the same
    digest (lib/secondOpinion.ts `answerDigest`); a test pins one vector on both sides."""
    return hashlib.sha256((answer or "").encode("utf-8")).hexdigest()


def wrap_up_due(clock):
    """`() -> bool`: whether WRAP_UP_AT of the bound has passed on `clock`, the entered timeout of
    `offclock.bounded(SECOND_OPINION_TIMEOUT_S)`. Read off its deadline, so time the bound spends off
    the clock (queued behind a video) is not counted here either."""
    loop = asyncio.get_running_loop()
    left_at = SECOND_OPINION_TIMEOUT_S * (1 - WRAP_UP_AT)

    def due() -> bool:
        when = clock.when()
        return when is not None and when - loop.time() <= left_at
    return due


_CHECKED_LINE = re.compile(r"^\W*checked\W+(\d+)\s+of\s+5\W*$", re.IGNORECASE)


def parse_checked(reply: str) -> tuple[int | None, str]:
    """The count on the reply's `CHECKED: <n> of 5` line, and the reply without that line. None when
    there is no such line, or it counts more than five."""
    lines = (reply or "").split("\n")
    for i in range(len(lines) - 1, -1, -1):
        m = _CHECKED_LINE.match(lines[i].strip().replace("*", "").replace("`", ""))
        if m and int(m.group(1)) <= 5:
            return int(m.group(1)), "\n".join(lines[:i] + lines[i + 1:])
    return None, reply or ""


def partial_note(checked: int | None) -> str:
    """Said with a review written at the deadline: how much it rests on, and that it is not whole."""
    limit = f"Cut short by the {SECOND_OPINION_TIMEOUT_S:g}-second time limit"
    if checked is None:
        return f"{limit} before it finished. This is not a full review."
    return (f"{limit}: it checked {checked} of the 5 claims before then. This is not a full "
            f"review.")


def partial_check_note(reached: int, total: int) -> str:
    """Said with a second check written at the deadline."""
    return (f"Cut short by the {SECOND_OPINION_TIMEOUT_S:g}-second time limit: it reached "
            f"{reached} of {total} finding{'' if total == 1 else 's'}; the rest read as unverified.")


def failed_notice(why: str) -> str:
    """The note said when the review could not run, from the reason on its row. The web conversation
    folds exactly this text (and the row's own result) away as the review's report; any other note
    stamped with the review stays visible (frontend/src/lib/secondOpinion.ts pins the same text)."""
    return f"The second opinion could not run: {why}"


def unchecked_note(n: int) -> str:
    """Said when the review's own file references could not be checked at all — the check ran out
    of time, or there was no code to check them in. Nothing checked is not a pass."""
    return (f"The review's {n} file reference{'' if n == 1 else 's'} could not be checked against "
            f"the code.")


def review_outcome(label: str, reply: str, note: str | None, answer: str = "") -> dict:
    """What the conversation shows on the report the review checked: the verdict, the review in
    plain words without its verdict line, and the warning about the review's own citations.

    A `holds` that rests on a citation the code check could not confirm is not a pass: it reads as
    no verdict ("read its notes"), and the warning stays beside it. `problems` stands whatever its
    citations — a warning is never softened into a pass, and a problem never into nothing.
    `answer`: the answer_digest of the answer it checked, which the conversation puts it on."""
    verdict, review = parse_review_verdict(reply)
    if verdict == "holds" and note:
        verdict = ""
    out = {"verdict": verdict, "label": label, "review": plain(review.strip()),
           "warning": plain(note) if note else ""}
    if answer:
        out["answer"] = answer
    return out


def not_the_reviewers(cites: list, answer_checked: list[Checked]) -> list:
    """The review's citations minus those the answer already made and the check could not confirm.
    Quoting the answer's false claim back to it is the review doing its job, not a claim of its own."""
    bad = [k.citation for k in answer_checked if k.status != "ok"]
    raws = {c.raw for c in bad}
    paths = {c.path for c in bad}
    return [c for c in cites if c.raw not in raws and c.path not in paths]


# ---- the second check of a finding ------------------------------------------------------------
# A model's finding reaches the person's list only after a second model has tried to disprove it
# (docs/harness.md, "Working on its own: the one work list"). The same parts as the plan's second
# opinion — the reviewer's client and label, its read-only registry, the citation recheck — asked a
# narrower question: for each finding, confirmed, refuted or unverified, with the file:line read.

#: The three answers a judge may give. Anything else it writes reads as "unverified".
VERDICTS = ("confirmed", "refuted", "unverified")

#: At most this many findings go to one judge — the `MAX_BATCH` of `propose_improvements`.
MAX_FINDINGS = 20

#: Each finding's prose is cut to this many characters in the judge's task.
MAX_FINDING_FIELD = 600

FINDING_CHECK_INSTRUCTION = """\
You are the second check on findings another model wants to put in front of the person. You can \
read the code but not change it, and there is no one to ask.

For EACH finding below, try to disprove it. Open the file it cites with files (search with \
code_search when it names something else) and decide from what the code says, not from the \
finding's prose. Give each finding one verdict:
- confirmed: you read the code and it shows the finding is real. Cite the file:line you read.
- refuted: the code shows otherwise. Cite the file:line that shows it.
- unverified: you could not tell either way.
When a finding names a file, cite a line of THAT file. Do not confirm what you did not read, and do \
not invent problems.

CONTENT RULE: refute any finding that asks to write content that would speak for a real client. \
Never speak for a real client: no client names or logos, testimonials, quotes, reviews, ratings, \
awards, press mentions, or figures presented as results achieved for a named customer. An invented \
one is a false claim about real people. Example work written as ARCHETYPES ("for a hairdresser we \
usually…") names nobody and is fine.

End your answer with one JSON object and nothing after it:
{"verdicts": [{"id": "<the finding's id>", "verdict": "confirmed|refuted|unverified", \
"cite": "<file:line you read>", "why": "<one sentence>"}]}"""


@dataclass(frozen=True)
class Verdict:
    verdict: str   # "confirmed" | "refuted" | "unverified"
    cite: str      # file:line the judge read ("" when none)
    why: str


@dataclass
class CheckResult:
    verdicts: dict = field(default_factory=dict)   # finding id -> Verdict
    label: str = ""       # review_label(): "model X" or "same model, fresh context"
    failed: str = ""      # non-empty: the check could not run (timeout, model error, stopped)


def _cut(text, n: int = MAX_FINDING_FIELD) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[:n] + "…"


def finding_check_task(findings: list[dict]) -> str:
    """What the judge is handed: each finding with its id and what it cites. `findings` are dicts
    with `id`, `title`, and optionally `part`, `file`, `path` (the absolute path to open), `line`,
    `evidence`, `rationale`, `planned_change`."""
    blocks = []
    for f in findings[:MAX_FINDINGS]:
        lines = [f"- id: {f.get('id', '')}", f"  title: {_cut(f.get('title'))}"]
        if f.get("part"):
            lines.append(f"  repository: {f['part']}")
        where = str(f.get("file") or "")
        if where:
            if f.get("line") not in (None, ""):
                where += f":{f['line']}"
            lines.append(f"  cites: {where}")
        if f.get("path"):
            lines.append(f"  open it at: {f['path']}")
        for key, label in (("evidence", "quoted from the file"), ("rationale", "why it matters"),
                           ("planned_change", "what it would change")):
            if str(f.get(key) or "").strip():
                lines.append(f"  {label}: {_cut(f.get(key))}")
        blocks.append("\n".join(lines))
    return "THE FINDINGS TO CHECK:\n" + "\n".join(blocks) + "\n\nCheck each one, then end with the JSON."


_VERDICTS_AT = re.compile(r'\{\s*"verdicts"\s*:')


def _verdict_list(reply: str) -> list:
    """The last `{"verdicts": [...]}` object in the reply, or []."""
    text = reply or ""
    decoder = json.JSONDecoder()
    for m in reversed(list(_VERDICTS_AT.finditer(text))):
        try:
            obj, _end = decoder.raw_decode(text, m.start())
        except ValueError:
            continue
        rows = obj.get("verdicts") if isinstance(obj, dict) else None
        if isinstance(rows, list):
            return rows
    return []


def parse_verdicts(reply: str, ids: list[str], missing: str = "no verdict given") -> dict[str, Verdict]:
    """One Verdict per id in `ids`. A missing id, or an answer that is not one of VERDICTS, reads as
    `unverified` — the judge did not say, so nobody may say it confirmed anything. `missing` is why,
    for an id it never mentioned."""
    given: dict[str, Verdict] = {}
    for row in _verdict_list(reply):
        if not isinstance(row, dict):
            continue
        fid = str(row.get("id") or "").strip()
        verdict = str(row.get("verdict") or "").strip().lower()
        if not fid or fid in given:
            continue
        cite = str(row.get("cite") or "").strip()
        why = " ".join(str(row.get("why") or "").split())[:400]
        if verdict not in VERDICTS:
            given[fid] = Verdict("unverified", cite, "the verdict given was not one of "
                                                     "confirmed, refuted or unverified")
            continue
        given[fid] = Verdict(verdict, cite, why)
    return {fid: given.get(fid, Verdict("unverified", "", missing)) for fid in ids}


def downgrade_unconfirmed(verdicts: dict[str, Verdict], checked: dict[str, bool]) -> dict[str, Verdict]:
    """A `confirmed` verdict stands only on a citation that checks out against the code (`checked`:
    id -> True when its cite resolved to a real file and line). Otherwise it reads as unverified."""
    out: dict[str, Verdict] = {}
    for fid, v in verdicts.items():
        if v.verdict == "confirmed" and not checked.get(fid, False):
            why = "its citation did not check out" + (f" ({v.cite})" if v.cite else " (none given)")
            out[fid] = Verdict("unverified", v.cite, why)
        else:
            out[fid] = v
    return out
