"""Mandatory verification: a sub-agent builds/runs/visually-checks an artefact and
returns an APPROVED/REJECTED verdict before the orchestrator may surface it to the user.
APPROVED = approved, REJECTED = rejected — English now that the app is English-facing.
parse_verdict() still accepts the older Danish GODKENDT/AFVIST tokens too, so a verdict
already stored under the old wording, or an older model's habit, keeps parsing."""
from __future__ import annotations

import shlex

_CODE_STEPS = (
    "You are an independent verifier. You do NOT merely read — you VERIFY the work that was "
    "just done in this workspace, and you COMPARE before and after to catch unintended "
    "side-effects.\n\n"
    "1) See what changed: `git status` and `git diff`.\n"
    "2) AFTER (current state): find and run the project's build + tests (and lint if present). "
    "Note precisely what passes and what fails.\n"
    "   LOOK AT IT when the change is something a person would SEE (a screen, a layout, a scene, "
    "styling, text on the page, anything that renders): call `preview`. That is ONE call — it "
    "starts the app itself if it is not running, opens the address the server printed, and returns "
    "the picture and the console errors together. Pass `path` for a specific route. Do NOT start a "
    "dev server by hand, hunt for a port, or guess a URL; do not skip the look because it seems "
    "like work. A test suite that passes proves the code you wrote runs — it does not prove the "
    "thing appeared on the screen, and a headless test against a stub has certified a feature that "
    "rendered nothing at all. If the change is genuinely non-visual (backend, logic, API, config, "
    "a refactor with no rendered difference), say so and skip it — a screenshot of an unrelated "
    "page proves nothing. When `preview` cannot show you the app, that is a fact for your verdict: "
    "record what you could not see. Screenshots are shown to the user.\n"
    "3) BEFORE (baseline): if this is a git repo with uncommitted changes, temporarily stash them "
    "with EXACTLY this command:\n"
    "     git stash push -u -m glyph-verify-before\n"
    "   Run the SAME build/tests on the clean baseline and note the result. If you took an "
    "element screenshot in AFTER, take the SAME screenshot (same page, same element, same scroll) "
    "here on the BEFORE state so before/after are directly comparable. Then restore the changes "
    "with `git stash pop`. IMPORTANT: NEVER leave the workspace stashed — always run "
    "`git stash pop` again before finishing. If you cannot establish a baseline (not a git repo, "
    "no uncommitted changes, or git fails), skip the before/after and verify only the current "
    "state thoroughly.\n"
    "4) COMPARE: a test or build that went from GREEN→RED, or a new error that wasn't there "
    "before, is a HARD regression. (Red→green is an improvement.)\n"
    "5) CHECK THE REPORT: the WORKER'S REPORT is claims, not evidence. Besides the promised "
    "deliverable, check every concrete claim it makes about this work — files it says it changed, "
    "fixed or added, commands and tests it says it ran and what they showed, anything it says it "
    "verified. A claim the workspace contradicts (a file it says it changed that this run did not "
    "change, a check against something that does not exist here, a result that is not what runs) "
    "is a false report: the verdict is REJECTED, quoting the claim. A claim you cannot check goes "
    "under 'Could not verify:'.\n"
    "6) Do NOT change the work: you judge it as it was handed over. Never edit, fix, revert or "
    "commit the files you are verifying, not even to make a check pass — say what should change in "
    "your feedback. Scratch scripts go under /tmp. The stash in step 3 is the one exception, and "
    "its `git stash pop` puts back exactly what was there.\n\n"
    "MISSING TOOLING is not by itself a reason for REJECTED: absent build/test/lint, or a non-git "
    "folder, is not a fault in the work — verify what IS possible and list the rest under a line "
    "starting with 'Could not verify:'. BUT missing tooling NEVER excuses a MISSING DELIVERABLE. "
    "FIRST establish what was promised (the TASK ASSIGNED and ACCEPTANCE CRITERION above) and "
    "confirm the promised files/behaviour actually exist in this workspace — list the files, open "
    "them, run the thing. If the promised artefact does not exist, or you cannot even locate it, "
    "the verdict is REJECTED — say exactly what is missing. A report about work is not the work: a "
    "task that promised running code and delivered only a document is REJECTED, however good the "
    "document. Only when the deliverable exists do reduced checks (no tests configured, etc.) "
    "justify APPROVED with 'Could not verify:' caveats — and only for checks AROUND the promise: if "
    "the promised behaviour itself is what you could not run (a GUI flow, a launch, a device), "
    "code that compiles and reads right is not that behaviour working. Then the verdict is "
    "REJECTED, and the feedback says how to make it runnable here — a command-line mode, a test, a "
    "script that drives it — so the next round can show it working.\n\n"
)

#: How every verifier ends, whatever it checked: the one word the gate reads.
_VERDICT = (
    "VERDICT:\n"
    "- 'REJECTED' if the intended change is missing or wrong, OR there is a hard regression, OR "
    "the report claims work or checks that did not happen. "
    "Follow with concrete, actionable feedback: what failed, where, and what needs fixing.\n"
    "- 'APPROVED' if the intended change works and there are ONLY soft/cosmetic differences. "
    "List them under a line starting with 'Side-effects observed:' so the user is informed.\n"
    "Write your assessment first, and ALWAYS end with the verdict as the VERY LAST thing: one "
    "bare word on its OWN line — either APPROVED or REJECTED — WITHOUT markdown, quotes, or any "
    "other text on that line (write APPROVED, not **APPROVED** or 'APPROVED:')."
)

#: The check for a run that changed code, config or anything that runs or renders.
VERIFICATION_PLAYBOOK = _CODE_STEPS + _VERDICT

#: The check for a run whose whole deliverable is prose — a plan, a report, notes, a README.
#: Chosen by code (`deliverable_kind`), never by the model. The code playbook above sent the verifier
#: of a Laravel upgrade plan to build and screenshot an unrelated website (130 shell calls, 29
#: previews) and it never opened the plan (session 6bacac55…, 2026-10-16). A document is checked by
#: reading it and holding it against what it talks about — claim by claim, into a ledger code reads
#: (agent/claims.py): the next live run "checked a fair sample", approved, and missed an invented
#: framework step because the call sites it named did exist.
DOCUMENT_VERIFICATION_PLAYBOOK = (
    "You are an independent verifier. The work you are checking is a DOCUMENT — a plan, a report, an "
    "analysis: the files listed under WHAT THIS RUN CHANGED. You verify it CLAIM BY CLAIM, and you "
    "record every claim you check with the `claims` tool. Glyph decides the verdict from what you "
    "record, in code: nothing recorded is no verification, and an open contradicted claim is a "
    "rejection. Your own APPROVED or REJECTED is not read.\n\n"
    "Each pass shows you a part of the document with its line numbers and a CHECKLIST: the "
    "references, versions and numbers in that part, and its sections. Every item must stand inside "
    "the quote of a claim you record. Check them ALL — not a sample. The `claims` tool tells you what "
    "is still uncovered and refuses an entry that is not good enough, with the reason.\n\n"
    "For each claim: `quote` (exactly as the document writes it — the whole sentence or table row), "
    "`kind`, `status`, `source`, `evidence`. The KIND decides WHERE it is checked — the right source, "
    "not the nearest one:\n"
    "- code — what the project's own code says: open the file. Source path:line, evidence the line.\n"
    "- dependency — what a library, a framework or a version does, or what a guide says: its upgrade "
    "guide, changelog or release notes, its own code (vendor/, node_modules/), or its registry "
    "(composer show, npm view). The app's code only shows where something is used, never that the "
    "claim about the version is true. A step the guide does not contain is contradicted: an invented "
    "upgrade step is a finding.\n"
    "- runtime — counts, test totals, what a command prints: run a READ-ONLY command in the project's "
    "own environment (its container when it has one — the host's tools may be missing, broken or "
    "another version). Source the command, evidence its output. Never estimate a count from a grep "
    "when a command can list it.\n"
    "- document — the document agreeing with itself: numbers, names and statuses across sections, and "
    "whether it answers the TASK ASSIGNED (a missing answer is a contradicted document claim). A "
    "number that counts something in the document itself (\"the 5 references below\", \"these 12 "
    "steps\") is a document claim: read it there once, and record it — no command can know it "
    "better.\n"
    "- judgement — estimates, priorities, recommendations (\"3–5 days\", \"the biggest risk\", "
    "\"do X first\"): status judgement. Never confirmed.\n"
    "STATUS: confirmed (the source says what the document says) | contradicted (it says otherwise — "
    "the evidence quotes it) | could_not_check (the evidence says why) | judgement.\n"
    "Behaviour that changes between versions is checked against BOTH the code and the new version: a "
    "call site that matches the document can still behave differently after the upgrade.\n\n"
    "Read-only commands are allowed and expected: list the tests, show versions, grep, read logs, in "
    "the project's container when it has one. Do NOT build, install, migrate, start, write files or "
    "take screenshots — nothing that renders changed. Never read secrets (.env files, keys, "
    "credentials) or log in to a database or a service with them: a fact you can only reach that way "
    "is could_not_check, and the evidence says so.\n"
    "If the task promised running code or a working change and all that was delivered is this "
    "document, record that as a contradicted document claim: a report about work is not the work.\n\n"
    "When every checklist item is inside a recorded claim, end the pass with one line saying so."
)


def committed_work_note(base_ref: str, fix_branch: str = "", elsewhere=()) -> str:
    """Tell the verifier where the change actually IS, when the work is a commit rather than a
    dirty tree.

    The playbook above assumes uncommitted work: step 1 is `git status` / `git diff`, and step 3
    builds its baseline with `git stash`. An improvement fix does neither — it branches, commits,
    and hands over. By verification time the tree is clean and `git diff` is empty, so a verifier
    following the playbook literally reports that nothing was changed, and the playbook's own rule
    ("if the promised artefact does not exist the verdict is REJECTED") turns that into a rejection of
    work that is sitting right there in the commit. Observed on a real run: the agent delivered a
    dependency pin, a lock update and a regression test, and the verification read as no change.

    It also has no baseline: with nothing to stash, step 3 gives up and skips before/after entirely
    — losing exactly the comparison that catches a regression. A worktree at `base_ref` restores it.

    `base_ref` is the range of the session folder's repository, and only says anything when the work
    moved THAT repository's HEAD. Work landed in other repositories of the project is `elsewhere`:
    `(name, top, ranges)` for each one, where `ranges` is every landing's own observed `(pre, post)`
    there — never one range spanning several landings, which would hold whatever moved that
    repository between them. With no `base_ref` the session's repository is never pointed at — its
    range would be empty, and an empty diff reads as "nothing was changed".
    """
    elsewhere = [(name, top, [(a, b) for a, b in ranges if a and b])
                 for name, top, ranges in (elsewhere or ())]
    elsewhere = [e for e in elsewhere if e[2]]
    if not base_ref and not elsewhere:
        return ""
    where = f" on `{fix_branch}`" if fix_branch else ""
    lines = [f"\n\nTHE WORK IS COMMITTED{where}, not sitting uncommitted in the tree."]
    if base_ref:
        lines += [
            "- `git status` will be clean and `git diff` empty. That is EXPECTED and is NOT evidence "
            "of a missing deliverable — do not treat it as one.",
            (f"- In the session's repository, the change is `git diff {base_ref}..HEAD`"
             if elsewhere else f"- The change is `git diff {base_ref}..HEAD`")
            + f" (and `git log --stat {base_ref}..HEAD`). "
            "Read that instead, and open the changed files to check them."]
    else:
        lines.append(
            "- It landed in the repositories named below, NOT in the session's repository: "
            "`git status`, `git diff` and `git log` there show none of it. That is EXPECTED and is "
            "NOT evidence of a missing deliverable — do not treat it as one.")
    for name, top, ranges in elsewhere:
        q = shlex.quote(top)
        diffs = " and ".join(f"`git -C {q} diff {a}..{b}`" for a, b in ranges)
        logs = " and ".join(f"`git -C {q} log --stat {a}..{b}`" for a, b in ranges)
        each = (" Each range is one landing of this task; commits between them are not its work."
                if len(ranges) > 1 else "")
        lines.append(f"- In {name} ({top}) the change is {diffs} (and {logs}).{each} Read that, and "
                     f"open the changed files there to check them.")
    if base_ref:
        lines += [
            "- For the BEFORE baseline, `git stash` has nothing to stash. Use a throwaway worktree "
            "instead:",
            f"     git worktree add /tmp/glyph-verify-before {base_ref}",
            "  run the same build/tests there, then remove it with "
            "`git worktree remove --force /tmp/glyph-verify-before`. Never leave one behind."]
    if elsewhere:
        lines.append(
            "- For the BEFORE baseline of a repository named above, use a throwaway worktree of IT at "
            "the first commit of its first range (`git -C <its path> worktree add "
            "/tmp/glyph-verify-before-<name> <that commit>`), run the same build/tests there, then "
            "remove it with `git -C <its path> worktree remove --force "
            "/tmp/glyph-verify-before-<name>`. Never leave one behind.")
    return "\n".join(lines)


import re

_LEAD_NOISE = re.compile(r"^[\s*#>\-•:.\"'`]+")  # markdown / bullet / quote noise before the word

# The sentinel tokens the model is told to write. GODKENDT/AFVIST are the retired Danish
# spellings — kept accepted forever so a record stored before the rename, or an older model's
# habit, still parses.
_APPROVE_WORDS = ("APPROVED", "GODKENDT")
_REJECT_WORDS = ("REJECTED", "AFVIST")


def explicit_verdict(text: str) -> bool | None:
    """True for an APPROVED (or old-style GODKENDT), False for a REJECTED (or AFVIST), None when
    the text carries no verdict at all.

    `parse_verdict` is deliberately fail-safe — no verdict reads as not approved, so unchecked work
    never surfaces as done. That is right for a gate a task has to pass and wrong for a judgement
    that gets RECORDED: a verifier that was stopped, crashed, or ran out of room said nothing about
    the work, and writing that down as a NO would fail a milestone nobody judged.
    """
    verdict = None
    for line in (text or "").strip().splitlines():
        s = _LEAD_NOISE.sub("", line)
        m = re.match(r"[A-Za-zÆØÅæøå]+", s)
        word = m.group(0).upper() if m else ""
        if word in _APPROVE_WORDS:
            verdict = True
        elif word in _REJECT_WORDS:
            verdict = False
    return verdict


def parse_verdict(text: str) -> tuple[bool, str]:
    """Return (approved, feedback). The verdict is the LAST line whose first word is APPROVED or
    REJECTED (the sentinel tokens the model must write; the retired GODKENDT/AFVIST spellings are
    still accepted, for a record stored under the old wording or an older model's habit) — models
    conclude with the verdict, often bolded (`**APPROVED**`) and NOT on line one, so reading only
    the first line wrongly rejected approved work. Fail-safe: if no line is a clear verdict, it is
    NOT approved, so unchecked/ambiguous work is never surfaced as done."""
    t = (text or "").strip()
    verdict = ""
    for line in t.splitlines():
        s = _LEAD_NOISE.sub("", line)              # drop leading markdown/bullets/quotes
        m = re.match(r"[A-Za-zÆØÅæøå]+", s)         # the line's first actual word
        word = m.group(0).upper() if m else ""
        if word in _APPROVE_WORDS or word in _REJECT_WORDS:
            verdict = word                          # last verdict line wins (the conclusion)
    return verdict in _APPROVE_WORDS, t


def unverified(report: str) -> str:
    """What an approving verifier said it could not check — the text after its 'Could not
    verify:' line, up to the next blank line or section. "" when it named nothing.

    Passed on to the person by code (engine: a note beside the answer). On 26/9 a verifier approved
    Waine with "Could not verify: an actual end-to-end Steam game launch", the answer said the gap
    was "closed with evidence", and the person found a minute later that it was not."""
    lines = (report or "").splitlines()
    out: list[str] = []
    taking = False
    for line in lines:
        bare = line.strip().lstrip("*_ ").strip()
        if not taking:
            if bare.lower().startswith("could not verify"):
                taking = True
                rest = bare.split(":", 1)[1].strip(" *_") if ":" in bare else ""
                if rest:
                    out.append(rest)
            continue
        if not bare or bare.lower().startswith(("side-effects observed", "approved", "rejected"))\
                or bare.startswith("#"):
            break
        out.append(bare)
    return "\n".join(out).strip()




def deliverable_kind(changed_paths, *, code_changed: bool) -> str:
    """"document" when everything the run changed is prose (.md/.markdown/.rst/.txt) and it changed
    nothing else — no code file, no mutating shell command, no MCP write, no image; else "code".

    Decided here, from what the run did, so the playbook a verifier gets never rests on a model's
    reading of the task. Nothing known reads as "code": the stricter check is the safe one."""
    from glyph.agent.loop import _is_doc_file
    paths = [p for p in (changed_paths or ()) if p]
    if code_changed or not paths:
        return "code"
    return "document" if all(_is_doc_file(p) for p in paths) else "code"


def changed_work_note(changed_paths, work_dir: str = "") -> str:
    """WHAT THIS RUN CHANGED: every file the run wrote, by absolute path, for the verifier's task.

    Without it a top-level run's verifier was told only "this workspace", and the one file the run
    had edited — a plan one folder above the session's, in no repository — was never opened. The
    paths come from the run's own successful writes, so they include files outside any repository,
    which git can never show."""
    import os
    paths = list(dict.fromkeys(p for p in (changed_paths or ()) if p))
    if not paths:
        return ""
    base = os.path.realpath(work_dir) if work_dir else ""

    def outside(p: str) -> bool:
        real = os.path.realpath(p)
        return bool(base) and real != base and not real.startswith(base + os.sep)

    lines = ["WHAT THIS RUN CHANGED (this is the work to verify — open these by their absolute paths):"]
    lines += [f"- {p}" + ("  (outside the working directory)" if outside(p) else "") for p in paths]
    if any(outside(p) for p in paths):
        lines.append("Files marked outside the working directory are part of this work: read them "
                     "where they are, by their absolute paths. You are allowed to read them.")
    return "\n".join(lines)


#: A file name or path as prose writes one: an extension that starts with a letter (so "3.8" and
#: "v1.2" are not paths), not part of a URL or a longer path.
_NAMED_PATH = re.compile(r"(?<![\w/.:-])((?:/|\.{1,2}/)?[\w.-]+(?:/[\w.-]+)*\.[A-Za-z][A-Za-z0-9]{0,7})"
                         r"(?![\w/-])")
#: Most files the note names.
_NAMED_CAP = 8


def named_unchanged(report: str, changed, roots) -> list[str]:
    """The tracked files `report` names that neither the run's own writes (`changed`) nor git show
    as changed — absolute paths, in the order the report names them.

    A name is a path from a repository's top or from a root, an absolute path, or a bare file name
    that exactly one tracked file has. Only inside git repositories: outside one, whether a file
    changed is not known, and nothing is said."""
    import os
    from glyph.agent.repo_state import _git, _toplevel
    written = {os.path.realpath(p) for p in (changed or ()) if p}
    repos: list[tuple[str, list[str], set[str], set[str]]] = []
    for root in roots or ():
        top = _toplevel(root) if root and os.path.isdir(root) else None
        if not top or any(t == top for t, *_ in repos):
            continue
        listed = _git(top, "ls-files", "-z")
        status = _git(top, "status", "--porcelain", "-z")
        if listed is None or status is None:
            continue
        tracked = [p for p in listed.split("\0") if p]
        dirty = {e[3:] for e in status.split("\0") if len(e) > 3}
        repos.append((top, tracked, set(tracked), dirty))
    if not repos:
        return []
    out: list[str] = []
    for m in _NAMED_PATH.finditer(report or ""):
        name = m.group(1)
        hits: list[tuple[str, str]] = []
        for top, tracked, tracked_set, _dirty in repos:
            real_top = os.path.realpath(top)
            if os.path.isabs(name):
                rel = os.path.relpath(os.path.realpath(name), real_top)
                if rel in tracked_set:
                    hits.append((top, rel))
                continue
            rels = {os.path.normpath(name)}
            rels |= {os.path.relpath(os.path.realpath(os.path.join(r, name)), real_top)
                     for r in roots if r}
            found = [r for r in rels if r in tracked_set]
            if found:
                hits.append((top, found[0]))
            elif "/" not in name:
                hits += [(top, p) for p in tracked if os.path.basename(p) == name]
        if len(hits) != 1:
            continue
        top, rel = hits[0]
        dirty = next(d for t, _tr, _ts, d in repos if t == top)
        full = os.path.join(top, rel)
        if rel in dirty or os.path.realpath(full) in written or full in out:
            continue
        out.append(full)
    return out[:_NAMED_CAP]


def named_unchanged_note(report: str, changed, roots) -> str:
    """The verifier's section for `named_unchanged`, or "" when it names nothing."""
    paths = named_unchanged(report, changed, roots)
    if not paths:
        return ""
    return "\n".join([
        "NAMED IN THE REPORT, NOT CHANGED BY THIS RUN (git shows no change to these files, and the run "
        "wrote none of them):",
        *[f"- {p}" for p in paths],
        "The report mentions these files. Mentioning a file is fine; a claim in the report that one of "
        "them was changed, fixed or added is false, and a false claim in the report is a REJECTED."])


class NoVerdict(str):
    """What a verification returns when it ended WITHOUT a verdict: stopped, empty, outgrew its
    window, crashed (`explicit_verdict(text) is None`). The string is one honest line saying why.

    A `str`, so every caller that reads the feedback as text keeps working — and keeps the fail-safe:
    it is still not an approval. The run's gate tells it apart with `isinstance` and does NOT turn it
    into "Verification REJECTED the work. Concrete findings:" followed by nothing, which is what a
    verifier that outgrew its window became (session 6bacac55…, 2026-10-16). `report` holds whatever
    text the verifier did write before it stopped."""

    report: str = ""

    def __new__(cls, line: str, report: str = ""):
        obj = super().__new__(cls, line)
        obj.report = report or ""
        return obj


def joined_verdict(judged: str, *before: str) -> str:
    """`before` (a machine-check report, say) and the judge's text as one feedback string — still a
    `NoVerdict` when the judge gave none. A plain join made it a `str`, and the plan read the
    verifier's silence as a rejection again and ran the work twice more."""
    text = "\n".join(p for p in (*before, judged) if p)
    return NoVerdict(text, judged.report) if isinstance(judged, NoVerdict) else text


def no_verdict_line(*, model: str = "", outgrew: bool = False, window: int | None = None,
                    stopped: bool = False, error: str = "") -> str:
    """The one line the person is told when verification ended without a verdict: why, and that the
    work was therefore not judged — never phrased as a finding against it."""
    who = f"the verifier ({model})" if model else "the verifier"
    if stopped:
        why = f"{who} was stopped before it reached a verdict"
    elif outgrew:
        size = f"{window:,}-token " if window else ""
        why = f"{who} outgrew its {size}context window before it reached a verdict"
    elif error:
        text = " ".join(error.split())
        why = f"{who} failed before it reached a verdict: {text[:300]}"
    else:
        why = f"{who} ended without a verdict"
    return (f"Verification could not complete — {why}. The work was not judged, so it is not "
            f"marked verified.")
