# backend/glyph/knowledge/blueprint.py
"""Durable, recursive task tree — the orchestrator's plan + progress on disk, so a small
local model never has to hold the whole plan in its context. One blueprint per session;
each node is a human-editable markdown file plus a manifest.json ledger for fast traversal."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

_LARGE_LEN = 400
_CRITERIA_RE = re.compile(r'\. |\s·\s|\sand\s|\sog\s|\+')

_ORIENT_DONE_CAP = 8       # most-recent done leaves shown in the brief
_ORIENT_UPCOMING_CAP = 6   # upcoming leaf titles shown
_ORIENT_FILES_CAP = 6      # files listed per done leaf before "+k more"
_ORIENT_RESULT_CAP = 300   # per-result char cap (defensive re-cap in the block)


def looks_large(node: "TaskNode") -> bool:
    """Mirror of the frontend `looksLarge`: returns True when a *leaf* node looks too
    large to execute as-is and should be decomposed further.

    Rules (in order):
    1. If the node has children → False (already decomposed; not a leaf).
    2. If len(body) + len(acceptance) > 400 → True (too long to be a single atomic task).
    3. If the acceptance string splits into ≥3 non-empty criteria on the delimiters
       `. `, ` · `, ` and `, ` og ` (Danish back-compat), or `+` → True.
    4. Otherwise → False.
    """
    if node.children:
        return False
    body = node.body or ""
    acc = node.acceptance or ""
    if len(body) + len(acc) > _LARGE_LEN:
        return True
    criteria = [c.strip() for c in _CRITERIA_RE.split(acc) if c.strip()]
    return len(criteria) >= 3


def _has_passing_verdict(node: "TaskNode") -> bool:
    """True when the leaf's recorded check_results represent a PASSING verdict — reusing the exact
    accept_verdict logic that decided pass/fail when the results were written. Empty check_results
    → False (no signal): a leaf with no recorded verdict is treated as unverified."""
    if not node.check_results:
        return False
    # The two shapes where the machine checks did NOT decide, so the verdict was the verifier's and
    # was never recorded: every check skipped (zero signal), or a check that could not run at all.
    if all(r.get("passed") is None for r in node.check_results):
        return False
    if any(r.get("broken") for r in node.check_results):
        return False
    from glyph.agent.accept_runner import accept_verdict
    # A pass that rests only on checks this leaf wrote itself was on its way to the verifier, not to
    # done. Those results are stored with the mark on them before the verifier runs, so a process
    # that died while it was judging must not come back to a green tick nobody gave.
    passed, _warnings, independent = accept_verdict(
        node.check_results, is_own=lambda r: bool(r.get("self_authored") or r.get("not_the_work")))
    return bool(passed) and bool(independent)


def resolve_blueprint_base(working_dir: str | None, global_project_dir: str, slug: str | None = None) -> str:
    """Where a session's blueprint + scope live: inside the chosen project folder (<working_dir>/.glyph)
    when one is set, else the global per-project app dir. CRUCIAL: when a `slug` is given, prefer the
    candidate base that ALREADY holds this session's data — so setting/changing the working dir AFTER
    scoping never orphans a completed scope or task tree (the scope was written to the app dir while the
    folder was still empty; without this, Phase 2 would look in <working_dir>/.glyph and find nothing)."""
    wd_base = str(Path(working_dir) / ".glyph") if working_dir else None
    # Prefer a base that already holds this session's BLUEPRINT (task tree). Do NOT check scope here:
    # scope always lives in the stable app dir (_scope_store), so checking it would wrongly pull the
    # blueprint there too — the task tree belongs in the working dir when one is set.
    if slug:
        for base in (b for b in (wd_base, global_project_dir) if b):
            if (Path(base) / "blueprints" / slug).is_dir():
                return base
    return wd_base or global_project_dir


def inherited_promise(child, parent) -> dict:
    """What a new child takes from the parent it is written under: `covers`, `reference`,
    `makes_reference`. Returned as kwargs so both doors into a container use the identical rule.

    Why it exists: only LEAVES cover a requirement (plan_review._leaves), so the moment a covering
    task gains children it stops counting, its requirement reads as uncovered, and the next run's
    gate refuses the plan naming a requirement whose task is being worked on right then. There are
    two ways a task gains children — `decompose` (the context split, task_decompose, the milestone
    fix task) and `task_write` with a `parent` — and neither changes what the work is FOR.

    Inherit-unless-stated, the same rule `components` already uses: a child that names its own
    promise keeps it. Copied, never moved — the parent keeps its values. The cost is asymmetric,
    which is why "deliberately empty" is not expressible here: an over-eager inherit makes a
    subtask claim what its siblings claim too, which the review unions away, while a missing one
    blocks the person's run. `makes_reference` is copied as-is — the rule only asks that at least
    one covering leaf makes the reference, so nothing has to decide which child owns it.

    `parent` may be None (a child written under an id that does not exist): then nothing is
    inherited and the child keeps exactly what it was given."""
    return {
        "covers": list(getattr(child, "covers", None) or getattr(parent, "covers", None) or []),
        "reference": (getattr(child, "reference", "") or getattr(parent, "reference", "") or ""),
        "makes_reference": bool(getattr(child, "makes_reference", False)
                                or getattr(parent, "makes_reference", False)),
    }


_STATUSES = ("todo", "in_progress", "done", "blocked", "cancelled")
#: Finished, whether or not its work was done: what the rollup and `is_complete` count as settled.
#: A cancelled task is not done — it is settled with a reason (`cancel_reason`), and nothing runs it.
SETTLED = ("done", "cancelled")
#: `added_by` on the pieces of a CONTEXT split — a leaf that outgrew its window, split while the plan
#: ran. What `context_split_depth` counts, so a chain of splits has a bottom.
CONTEXT_SPLIT = "context split"


def context_split_depth(store, slug: str, node) -> int:
    """How many context splits `node` is already deep: it and each ancestor up its parent chain that
    a context split produced (`added_by == CONTEXT_SPLIT`). 0 for a planner's task."""
    depth, seen, cur = 0, set(), node
    while cur is not None and cur.id not in seen:
        seen.add(cur.id)
        if cur.added_by == CONTEXT_SPLIT:
            depth += 1
        if not cur.parent or cur.parent == cur.id:
            break
        cur = store.get_node(slug, cur.parent)
    return depth


# Valid node ids: lowercase alphanumeric + hyphens/underscores, must not collide with manifest
_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]*$')
#: An id is a file name (`<id>.md`), so it has the file system's limit. Well under it: 255 bytes is
#: the cap on this machine, and the id is also what every other record refers to.
_ID_MAX = 100


@dataclass
class TaskNode:
    id: str
    title: str
    status: str = "todo"          # todo | in_progress | done | blocked | cancelled
    acceptance: str = ""          # how a reviewer checks this is done
    interfaces: str = ""          # what it consumes/produces vs sibling tasks
    parent: str | None = None
    children: list[str] = field(default_factory=list)
    delegation_id: str | None = None
    checks: list[dict] = field(default_factory=list)
    check_results: list[dict] = field(default_factory=list)
    body: str = ""                # task detail / instructions for the executor
    auto_decomposed: bool = False  # True once auto_decompose_tree has split this node (prevents re-split)
    result: str = ""              # truncated final message from the leaf sub-agent (orientation brief)
    # How long that message was BEFORE truncation. Without it, "was this cut?" can only be guessed
    # from the text — and the guess is wrong in both directions: a model whose own sentence ends in
    # "…" reads as cut, and a node written before the marker existed reads as complete. 0 means
    # unknown (every node written before this field), not zero-length.
    result_chars: int = 0
    result_files: list[str] = field(default_factory=list)  # paths this leaf's commit changed
    # Component boundary this task works inside. A LIST because a genuinely cross-cutting change
    # (one field threaded through three components) is the one legitimate exception — and it is
    # authorized HERE, by the planner at tree-write time, which the human reviews before the run.
    # The executing model must never widen its own scope.
    components: list[str] = field(default_factory=list)
    # The repository this task works in — a part's name; "" when the project has one, when the task
    # spans several, or when the node was written before this field existed. A task tree that spans
    # several repositories has no other way to say where a task belongs: `working_dir` is where the
    # session STANDS, one directory for the whole run. Written by task_write (the planner's, or read
    # off the task's own checks: agent/task_part.py).
    part: str = ""
    # The tasks (ids) this one needs finished before it starts — written by the planner, the only
    # thing the plan runner schedules by (agent/plan_ready.py). [] = it can start right away. None =
    # not said (every node written before this field): it waits until the task before it has
    # finished, which is how every plan ran before. A container's `after` applies to every task
    # inside it.
    after: list[str] | None = None
    # What the project's repositories looked like when this task FIRST started — every repository's
    # HEAD and a fingerprint of what was already uncommitted (`dirty`, None when unknowable). Stored
    # on the task, not in the run, because the question it answers — "which checks did this task
    # write itself?" — has to survive a retry in a later run, a restart, and a split: all three used
    # to start counting from scratch and hand a task back the gate its earlier attempt wrote.
    baseline: dict = field(default_factory=dict)
    # The paths judged this task's own at its latest verdict, across every attempt. Kept after it is
    # done: a milestone's own checks are judged against what the tasks under it changed.
    touched: list[str] = field(default_factory=list)
    # A MILESTONE's fix loop. How many times the engine has added (or retried) a task to make this
    # container's own promise hold — on the node itself, because every kind of failure has to count:
    # kept on the verdict record, a milestone that failed its own declared CHECK never got one, and
    # the loop added fix tasks without end. Only the person's Run plan gives the budget back.
    fix_rounds: int = 0
    # On a task the ENGINE added to make a milestone hold: that milestone's id. Such a task is judged
    # with its milestone, straight after it, instead of by a verifier of its own asking the very
    # question the milestone judge just said no to.
    fix_for: str = ""
    # On a container: why its own promise has not been judged (the judge said nothing, or the run was
    # stopped or paused first). "" once a judgement is recorded. Not a NO — but not done either.
    unjudged: str = ""
    # When this task's ownership was last SETTLED — what it changed recorded in `touched`, and its
    # baseline let go. A task reopened after that starts a fresh baseline: what it wrote before is
    # already in `touched`. Without the mark it looked like a task from before baselines existed, and
    # was dated back to its first attempt — everything committed since by anyone read as its own.
    settled_at: str = ""
    # On a milestone: handed to the person at its cap ("" when not). The escalation is filed once per
    # budget — cleared whenever its fix rounds change, it holds, or its promise is rewritten.
    handed_over: str = ""
    # The requirement ids (requirements ledger) this task delivers. Plan review traces every
    # feature/quality requirement to at least one task through this list.
    covers: list[str] = field(default_factory=list)
    # A task that COMPARES against a reference: the reference file and how to compare. The verifier
    # is handed it (engine `_make_verifier`), so "looks AAA" is judged against something concrete.
    reference: str = ""
    # A task that PRODUCES a reference (target image, chosen reference game + camera, benchmark).
    makes_reference: bool = False
    # The task's completion report (agent/report.py): its own four lines, plus what code read off
    # git, its checks and its verdict. {} on every node written before reports existed.
    report: dict = field(default_factory=dict)
    # Why the task was cancelled — said to the person and kept. "" for a task that never was.
    cancel_reason: str = ""
    # "coordinator" on a task the coordinator added or split off while the plan ran — it skipped plan
    # review, so it is marked to be audited. CONTEXT_SPLIT on a piece of a leaf that outgrew its
    # context. "" for a planner's task.
    added_by: str = ""
    # The coordinator's instruction for the next attempt of a task it revised. Said once, to the
    # attempt that reads it (engine `take_revision`, which clears it), and cleared when the task
    # settles (done/cancelled) — a later Reset must not hand a new attempt a stale instruction.
    retry_note: str = ""
    # Why the attempt before that revise failed — set only when the coordinator revised a BLOCKED
    # task, so a task that never ran is never told it failed. Lives and dies with `retry_note`.
    retry_failed: str = ""


def _escape_fv(v: str) -> str:
    """Escape a frontmatter value so newlines don't break the YAML-like single-line format."""
    return v.replace("\\", "\\\\").replace("\n", "\\n")


def _unescape_fv(v: str) -> str:
    """Reverse _escape_fv: turn literal \\n back into newlines."""
    # Process escape sequences left-to-right to avoid double-unescaping
    result = []
    i = 0
    while i < len(v):
        if v[i] == "\\" and i + 1 < len(v):
            nxt = v[i + 1]
            if nxt == "n":
                result.append("\n")
                i += 2
                continue
            elif nxt == "\\":
                result.append("\\")
                i += 2
                continue
        result.append(v[i])
        i += 1
    return "".join(result)


def truncate_result(text: str, limit: int = 300) -> str:
    """Deterministic, LLM-free compaction of a leaf sub-agent's final message for the
    orientation brief: strip, collapse ALL runs of whitespace (incl. newlines) to single
    spaces, then cut to ``limit`` chars. One-line output so it round-trips through the
    single-line frontmatter cleanly. Empty/None → "".

    A cut ends in "…". Without it a cut summary and a complete short answer are the same string,
    so the next task cannot tell there is more — measured on the real trees, the cut lands
    mid-word and the substance is on the far side of it. The marker costs one character (it
    replaces the last one, so ``limit`` still holds) and is what ``orientation_block`` reads to
    decide whether pointing at the stored full answer is worth a line."""
    collapsed = " ".join((text or "").split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[:max(0, limit - 1)].rstrip() + "\u2026"


def _was_cut(n: TaskNode, summary: str) -> bool:
    """Was this task's answer truncated, so that fetching the rest would actually add something?

    Answered from the recorded original length when there is one — the only way to get it right in
    both directions. `result_chars` is 0 on every node written before it existed, and those are
    exactly the trees a resumed plan reads, so they fall back to the one signal such a file carries:
    a stored result sitting exactly on the cap was cut, because the writer cut it there."""
    if n.result_chars:
        return n.result_chars > len(summary)
    # Legacy nodes only. The old writer stored `collapsed[:300].rstrip()`, and the frontmatter
    # parser strips the value again on the way back in (blueprint.py:225) — so a cut that landed on
    # one of the single spaces `" ".join(split())` leaves behind reads back as 299, not 300. Both
    # lengths mean "cut". A genuinely complete answer of exactly that length is the false positive
    # this accepts: it costs one tool call on a tree written before the field existed.
    return len(summary) >= _ORIENT_RESULT_CAP - 1


def _first_line(text: str, limit: int = 120) -> str:
    """First non-empty, stripped line of ``text``, cut to ``limit`` chars. "" if none."""
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line[:limit]
    return ""


def _fmt_files(files: list[str]) -> str:
    """Comma-join up to _ORIENT_FILES_CAP file paths; overflow becomes "+k more"."""
    paths = [f for f in (files or []) if f]
    if len(paths) <= _ORIENT_FILES_CAP:
        return ", ".join(paths)
    return ", ".join(paths[:_ORIENT_FILES_CAP]) + f" +{len(paths) - _ORIENT_FILES_CAP} more"


def _int_or_zero(v) -> int:
    """A node file written before `result_chars` existed has no line at all; a hand-edited one may
    have anything. Either way the honest answer is "unknown", which is what 0 means here."""
    try:
        return max(0, int(str(v).strip()))
    except (TypeError, ValueError):
        return 0


def _node_md(n: TaskNode) -> str:
    return (
        f"---\nid: {n.id}\ntitle: {_escape_fv(n.title)}\nstatus: {n.status}\n"
        f"parent: {n.parent or ''}\nchildren: {','.join(n.children)}\n"
        f"delegation_id: {n.delegation_id or ''}\n"
        f"checks: {json.dumps(n.checks)}\n"
        f"check_results: {json.dumps(n.check_results)}\n"
        f"auto_decomposed: {'1' if n.auto_decomposed else '0'}\n"
        f"result: {_escape_fv(n.result)}\n"
        f"result_chars: {n.result_chars}\n"
        f"result_files: {json.dumps(n.result_files)}\n"
        f"components: {json.dumps(n.components)}\n"
        f"part: {n.part or ''}\n"
        f"after: {json.dumps(n.after)}\n"
        f"baseline: {json.dumps(n.baseline)}\n"
        f"touched: {json.dumps(n.touched)}\n"
        f"fix_rounds: {int(n.fix_rounds or 0)}\n"
        f"fix_for: {n.fix_for or ''}\n"
        f"unjudged: {_escape_fv(n.unjudged or '')}\n"
        f"settled_at: {n.settled_at or ''}\n"
        f"handed_over: {n.handed_over or ''}\n"
        f"covers: {json.dumps(n.covers)}\n"
        f"reference: {_escape_fv(n.reference or '')}\n"
        f"makes_reference: {'1' if n.makes_reference else '0'}\n"
        f"report: {json.dumps(n.report)}\n"
        f"cancel_reason: {_escape_fv(n.cancel_reason or '')}\n"
        f"added_by: {n.added_by or ''}\n"
        f"retry_note: {_escape_fv(n.retry_note or '')}\n"
        f"retry_failed: {_escape_fv(n.retry_failed or '')}\n"
        f"acceptance: {_escape_fv(n.acceptance)}\ninterfaces: {_escape_fv(n.interfaces)}\n---\n\n{n.body}\n"
    )


_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n", re.DOTALL)

# Frontmatter keys serialized with json.dumps (NOT _escape_fv) in _node_md. Their raw value
# must be handed to json.loads unmodified — running it through _unescape_fv would turn the
# JSON string's \n / \\ escapes back into real newlines/backslashes and break parsing.
_JSON_KEYS = {"checks", "check_results", "result_files", "components", "baseline", "touched", "covers",
              "report", "after"}


def _parse_md(text: str) -> TaskNode:
    meta: dict = {}
    body = text
    if text.startswith("---"):
        # Locate the CLOSING delimiter as a newline-bounded '---' line, not any '---'
        # substring. Field values never contain a real newline (_escape_fv escapes '\n'
        # to a literal backslash-n), so a value like "Did the thing. --- Next: stuff"
        # can never itself form a line that is exactly '---' — the only genuine
        # '\n---\n' in the text is the real frontmatter boundary. This makes values
        # containing '---' safe without any new escaping, and existing files (whose
        # delimiter is already a full '---' line) parse identically.
        m = _FRONTMATTER_RE.match(text)
        if m:
            for line in m.group(1).strip().splitlines():
                if ":" in line:
                    k, _, v = line.partition(":")
                    key = k.strip()
                    raw = v.strip()
                    meta[key] = raw if key in _JSON_KEYS else _unescape_fv(raw)
            body = text[m.end():].lstrip("\n")
    kids = [c for c in (meta.get("children", "").split(",")) if c]
    checks_raw = meta.get("checks") or "[]"
    try:
        checks = json.loads(checks_raw)
        assert isinstance(checks, list)
    except Exception:
        checks = []
    check_results_raw = meta.get("check_results") or "[]"
    try:
        check_results = json.loads(check_results_raw)
        assert isinstance(check_results, list)
    except Exception:
        check_results = []
    result_files_raw = meta.get("result_files") or "[]"
    try:
        result_files = json.loads(result_files_raw)
        assert isinstance(result_files, list)
    except Exception:
        result_files = []
    # absent in every node file written before component boundaries existed → [] (unscoped, as before)
    try:
        components = json.loads(meta.get("components") or "[]")
        assert isinstance(components, list)
    except Exception:
        components = []
    try:
        baseline = json.loads(meta.get("baseline") or "{}")
        assert isinstance(baseline, dict)
    except Exception:
        baseline = {}
    try:
        touched = json.loads(meta.get("touched") or "[]")
        assert isinstance(touched, list)
    except Exception:
        touched = []
    covers_raw = meta.get("covers") or "[]"
    try:
        covers = json.loads(covers_raw)
        assert isinstance(covers, list)
    except Exception:
        covers = []
    after_raw = meta.get("after")          # None only when the line itself is absent (an old node)
    after: list[str] | None
    if after_raw is None:
        after = None
    else:
        try:
            parsed_after = json.loads(after_raw)
        except Exception:
            parsed_after = None
        after = ([str(x) for x in parsed_after if x] if isinstance(parsed_after, list) else None)
    try:
        report = json.loads(meta.get("report") or "{}")
        assert isinstance(report, dict)
    except Exception:
        report = {}
    return TaskNode(
        id=meta.get("id", ""), title=meta.get("title", ""),
        status=meta.get("status", "todo"), acceptance=meta.get("acceptance", ""),
        interfaces=meta.get("interfaces", ""), parent=(meta.get("parent") or None),
        children=kids, delegation_id=(meta.get("delegation_id") or None),
        checks=checks, check_results=check_results, body=body.strip(),
        auto_decomposed=meta.get("auto_decomposed", "0") == "1",
        result_chars=_int_or_zero(meta.get("result_chars")),
        result=meta.get("result", ""),
        result_files=result_files,
        components=[str(c) for c in components if c],
        part=meta.get("part", ""),
        after=after,
        baseline=baseline,
        touched=[str(t) for t in touched if t],
        fix_rounds=_int_or_zero(meta.get("fix_rounds")),
        fix_for=meta.get("fix_for", ""),
        unjudged=meta.get("unjudged", ""),
        settled_at=meta.get("settled_at", ""),
        handed_over=meta.get("handed_over", ""),
        covers=[str(c) for c in covers if c],
        reference=meta.get("reference", ""),
        makes_reference=meta.get("makes_reference", "0") == "1",
        report=report,
        cancel_reason=meta.get("cancel_reason", ""),
        added_by=meta.get("added_by", ""), retry_note=meta.get("retry_note", ""),
        retry_failed=meta.get("retry_failed", ""),
    )


def _normalise_id(node_id: str) -> str:
    """A model's id made into one the tree can hold — "Step-2", "step 2" and "Step.2" all become
    "step-2". Returns "" when nothing usable is left. A split used to write the children it could
    and raise on the first one it could not: the ones already on disk stayed as orphans under a
    parent that did not list them, and the caller was told nothing had been split out."""
    node_id = (node_id or "").strip()
    if _ID_RE.match(node_id) and node_id != "manifest" and len(node_id) <= _ID_MAX:
        return node_id                          # already an id: left exactly as it is
    out = re.sub(r"[^a-z0-9_-]+", "-", node_id.lower()).strip("-_")
    out = re.sub(r"^[^a-z0-9]+", "", out)
    # An id is a file name: a model that answered with a sentence used to pass validation and then
    # fail on the write, after the children before it were already on disk.
    return "" if out == "manifest" else out[:_ID_MAX].rstrip("-_")


def _validate_id(node_id: str) -> None:
    """Raise ValueError if node_id is unsafe or reserved."""
    if not node_id:
        raise ValueError("node id must not be empty")
    if "/" in node_id or "\\" in node_id or ".." in node_id:
        raise ValueError(f"node id contains illegal path characters: {node_id!r}")
    if node_id == "manifest":
        raise ValueError("node id 'manifest' is reserved")
    if not _ID_RE.match(node_id):
        raise ValueError(
            f"node id {node_id!r} is invalid — must match ^[a-z0-9][a-z0-9_-]*$"
        )


class BlueprintStore:
    def __init__(self, project_dir: str):
        self.base = Path(project_dir) / "blueprints"
        self.root = Path(project_dir)

    def _dir(self, slug: str) -> Path:
        return self.base / slug

    def _ensure_base_ignore(self) -> None:
        """Keep task trees out of the repository they are written into.

        When a session has a working directory, `resolve_blueprint_base` puts the blueprint under
        `<work_dir>/.glyph` — inside the user's own checkout. That folder also holds what the
        REPOSITORY declares about itself (`dev-env.yaml`, `journeys/*.yaml`): hand-written facts
        about how it starts and how it is driven, which belong in git and travel to every machine
        that clones it — a recorded journey that exists only on one laptop is not a durable test.
        A task tree is the opposite: per session, per machine, rewritten constantly.

        So the state excludes itself rather than asking every repository for a rule, exactly as
        `_baseline_dir` does for its sidecar. A `.gitignore` of `*` also ignores itself, which is
        why this is written at creation on each machine rather than expected from a clone.

        Never overwrites: a rule someone put here by hand is theirs.

        Inside a repository's `.glyph/` the folder as a whole gets Glyph's rule too
        (`glyph_ignore.NESTED`): everything Glyph keeps there is ignored, and what the repository
        declares — `dev-env.yaml`, `seams/`, `journeys/` — stays committable.
        """
        try:
            self.base.mkdir(parents=True, exist_ok=True)
            ignore = self.base / ".gitignore"
            if not ignore.exists():
                ignore.write_text("*\n", encoding="utf-8")
            if self.base.parent.name == ".glyph":
                from glyph.glyph_ignore import write_nested_ignore
                write_nested_ignore(self.base.parent)
        except OSError:
            pass          # best-effort hygiene; never the reason a task cannot be written

    def _write_node_no_reindex(self, slug: str, node: TaskNode) -> None:
        """Write a single node file without updating the manifest (for bulk operations)."""
        _validate_id(node.id)
        status = node.status if node.status in _STATUSES else "todo"
        # Work on a local copy so we never mutate the caller's node
        from dataclasses import replace
        safe_node = replace(node, status=status)
        self._ensure_base_ignore()
        d = self._dir(slug)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{safe_node.id}.md").write_text(_node_md(safe_node), encoding="utf-8")

    def write_node(self, slug: str, node: TaskNode) -> None:
        self._write_node_no_reindex(slug, node)
        if node.parent and node.parent != node.id:
            parent = self.get_node(slug, node.parent)
            if parent is not None and node.id not in parent.children:
                parent.children.append(node.id)
                self._write_node_no_reindex(slug, parent)
        self._reindex(slug)

    #: A picture of what was uncommitted that is at most this many paths stays in the task file; a
    #: bigger one goes to a sidecar. Measured on a split run: every write reindexes, every reindex
    #: parses every task file, and a copied 0.7 MB map stalled the event loop for 388 ms at a time.
    _INLINE_DIRTY = 20

    def _baseline_dir(self, slug: str) -> Path:
        # A directory, never a `*.md`: `list_nodes` globs this folder for task files.
        return self._dir(slug) / ".baselines"

    def baseline_for(self, slug: str, heads, dirty: dict | None, at: str = "") -> dict:
        """The baseline to store on a task: its heads, its picture of what was already uncommitted,
        and when (`at`, a date git reads) — kept inline when small, in a content-addressed sidecar when
        not, so the children of a split share one copy instead of each carrying it in their
        frontmatter. The sidecar folder ignores itself: task files are committed, and a cache of
        paths is not the project's history."""
        out = {"heads": heads}
        if at:
            out["at"] = at
        if dirty is None or len(dirty) <= self._INLINE_DIRTY:
            return {**out, "dirty": dirty}
        data = json.dumps(dirty, sort_keys=True, ensure_ascii=False)
        ref = hashlib.sha1(data.encode("utf-8")).hexdigest()
        d = self._baseline_dir(slug)
        d.mkdir(parents=True, exist_ok=True)
        ignore = d / ".gitignore"
        if not ignore.is_file():
            ignore.write_text("*\n", encoding="utf-8")
        f = d / f"{ref}.json"
        if not f.is_file():
            f.write_text(data, encoding="utf-8")
        return {**out, "dirty_ref": ref}

    def dirty_of(self, slug: str, baseline: dict | None) -> dict | None:
        """The picture of what was uncommitted that a baseline holds. None when it holds none or the
        sidecar cannot be read: "unknown", which the caller must not mistake for a clean tree."""
        b = baseline or {}
        if "dirty_ref" in b:
            ref = str(b.get("dirty_ref") or "")
            if not re.fullmatch(r"[0-9a-f]{40}", ref):
                return None
            try:
                data = json.loads((self._baseline_dir(slug) / f"{ref}.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            return data if isinstance(data, dict) else None
        d = b.get("dirty")
        return d if isinstance(d, dict) else None

    def release_baseline(self, slug: str, baseline: dict | None) -> None:
        """A cleared baseline's sidecar goes with it — unless another task still points at it: a
        split's children share their parent's, and the parent keeps it for tasks written under it."""
        ref = str((baseline or {}).get("dirty_ref") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", ref):
            return
        if any((n.baseline or {}).get("dirty_ref") == ref for n in self.list_nodes(slug)):
            return
        try:
            (self._baseline_dir(slug) / f"{ref}.json").unlink()
        except OSError:
            pass

    def _plan_record_path(self, slug: str) -> Path:
        return self._dir(slug) / "plan-record.json"

    def get_plan_record(self, slug: str) -> dict:
        """What is known about the plan as a whole rather than any one task — today, a deliverable
        census that failed. {} when nothing is on record."""
        try:
            data = json.loads(self._plan_record_path(slug).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def set_plan_record(self, slug: str, key: str, value) -> None:
        """Set (or, with None, remove) one entry of the plan record."""
        record = self.get_plan_record(slug)
        if value is None:
            if key not in record:
                return
            record.pop(key, None)
        else:
            record[key] = value
        d = self._dir(slug)
        if not d.is_dir():
            return
        path = self._plan_record_path(slug)
        if record:
            path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        else:
            try:
                path.unlink()
            except OSError:
                pass

    def get_node(self, slug: str, node_id: str) -> TaskNode | None:
        f = self._dir(slug) / f"{node_id}.md"
        if not f.is_file():
            return None
        n = _parse_md(f.read_text(encoding="utf-8"))
        return n if n.id else self._recover_header(slug, node_id, n)

    def _recover_header(self, slug: str, node_id: str, parsed: TaskNode) -> TaskNode | None:
        """A task file whose frontmatter is gone, put back in its place from the manifest.

        A sub-agent on a real plan wrote its report over its own task file. It parsed to a task with
        no id; the executor's next write raised "node id must not be empty", the run ended in `error`,
        and every later Run plan read the same file. The manifest is rewritten on every write and
        still knows the task's id, title, status, parent and children — what it cannot know is the
        acceptance, checks and body, so those stay what the file now says. The next write restores
        the header. A markdown file the manifest has never heard of is not a task at all → None."""
        entry = next((e for e in self._manifest_entries(slug) if e.get("id") == node_id), None)
        if entry is None:
            return None
        parsed.id = node_id
        parsed.title = str(entry.get("title") or node_id)
        parsed.status = entry.get("status") if entry.get("status") in _STATUSES else "todo"
        parsed.parent = entry.get("parent") or None
        parsed.children = [str(c) for c in (entry.get("children") or []) if c]
        return parsed

    def _manifest_entries(self, slug: str) -> list[dict]:
        try:
            data = json.loads((self._dir(slug) / "manifest.json").read_text(encoding="utf-8"))
            return [e for e in (data.get("nodes") or []) if isinstance(e, dict)]
        except (OSError, ValueError, AttributeError):
            return []

    def has_nodes(self, slug: str) -> bool:
        """Is there a task tree at all? A directory glob, not a parse of every task file — asked
        once per run, before its first turn, to decide which tools the run is shown."""
        d = self._dir(slug)
        return d.is_dir() and any(d.glob("*.md"))

    def list_nodes(self, slug: str) -> list[TaskNode]:
        d = self._dir(slug)
        if not d.is_dir():
            return []
        nodes = []
        for f in sorted(d.glob("*.md")):
            n = _parse_md(f.read_text(encoding="utf-8"))
            if not n.id:
                n = self._recover_header(slug, f.stem, n)   # None: not a task file at all
            if n is not None:
                nodes.append(n)
        # Reconcile children from parent pointers so orphaned nodes are reachable.
        # In-memory only — non-destructive; preserves load order; guards against
        # self-parent, missing parent, and duplicates.
        by_id = {n.id: n for n in nodes}
        for n in nodes:
            p = n.parent
            if p and p != n.id and p in by_id:
                parent = by_id[p]
                if n.id not in parent.children:
                    parent.children.append(n.id)
        return nodes

    def list_nodes_by_change(self, slug: str) -> list["TaskNode"]:
        """Every node, oldest change first.

        `list_nodes` is filename order, which is node-id alphabetical. Slicing the finished ones to
        show "what happened recently" then shows the alphabetically-last ones instead: a task that
        blocked an hour ago is omitted because its id sorts early, and tasks finished overnight are
        reported as recent. Nothing on a node records when it changed, but the file is rewritten on
        every status change, so its mtime is exactly that.
        """
        d = self._dir(slug)
        if not d.is_dir():
            return []
        by_id = {n.id: n for n in self.list_nodes(slug)}
        stamped: list[tuple[float, "TaskNode"]] = []
        for f in d.glob("*.md"):
            try:
                node = by_id.get(_parse_md(f.read_text(encoding="utf-8")).id)
            except Exception:
                node = None
            if node is not None:
                try:
                    stamped.append((f.stat().st_mtime, node))
                except OSError:
                    stamped.append((0.0, node))
        stamped.sort(key=lambda t: t[0])
        return [n for _, n in stamped]

    def set_status(self, slug: str, node_id: str, status: str) -> list[str]:
        """Set one node's status and, when it becomes ``done`` or ``cancelled``, roll the settled
        state up the parent chain: an ancestor settles only once ALL of its children are settled
        (``done`` when any is done, ``cancelled`` when none is). Rolls toward settled only — never
        auto-un-dones an ancestor.

        Returns the list of ids whose status actually changed (the node itself plus any
        rolled-up ancestors). Empty list on no-op: unknown id, invalid status, or a status
        that is already set with no rollup to perform.
        """
        n = self.get_node(slug, node_id)
        if n is None or status not in _STATUSES:
            return []
        changed: list[str] = []
        if n.status != status:
            n.status = status
            if status in ("todo", "in_progress"):
                n.report = {}      # a task starting again: its old completion report is not its now
                n.cancel_reason = ""   # nor is a cancel's reason
            if status in SETTLED:
                # The coordinator's instruction served no attempt that is still to come: a task
                # marked done or cancelled, then Reset, starts over without it.
                n.retry_note = n.retry_failed = ""
            self.write_node(slug, n)
            changed.append(n.id)
        # Roll a settled state up the parent chain: a parent whose children are all done or
        # cancelled becomes done when at least one of them is done, and cancelled when none is.
        # Only ever toward settled — never auto-un-dones an ancestor.
        if status in SETTLED:
            by_id = {x.id: x for x in self.list_nodes(slug)}
            cur = by_id.get(n.id)
            while cur is not None and cur.parent and cur.parent != cur.id:
                parent = by_id.get(cur.parent)
                if parent is None or not parent.children:
                    break
                kids = [by_id.get(cid) for cid in parent.children]
                if any(k is None for k in kids):
                    break
                if not all(k.status in SETTLED for k in kids):
                    break  # stop at the first ancestor not fully settled
                target = "done" if any(k.status == "done" for k in kids) else "cancelled"
                if parent.status == target:
                    break  # already rolled up — nothing more to do
                parent.status = target
                self.write_node(slug, parent)
                changed.append(parent.id)
                cur = parent
        return changed

    def decompose(self, slug: str, parent_id: str, children: list[TaskNode]) -> list[str]:
        """Write `children` under `parent_id` and return the ids they were written under.

        An id can change on the way in — made usable, or namespaced when it is already taken — and
        the caller has to be told which: a tool that reported the id it ASKED for handed the model
        an id belonging to another task, whose next `task_status` marked a milestone nobody had
        worked on done. An empty list means nothing was written (no such parent)."""
        parent = self.get_node(slug, parent_id)
        if parent is None:
            return []
        from dataclasses import replace
        # Existing ids in the tree — a child id that collides with any of these (or with a
        # sibling earlier in this batch) is namespaced under its parent so models that reuse
        # generic ids ("step-1") under many parents never share one node/file.
        taken = {n.id for n in self.list_nodes(slug)}
        final_ids: list[str] = []
        prepared: list[TaskNode] = []
        for _i, c in enumerate(children):
            # Made usable BEFORE the collision pass below, which compares finished ids.
            cid = _normalise_id(c.id) or f"{parent_id}-{_i + 1}"
            if cid in taken:
                cid = f"{parent_id}-{cid}"
                # Guarantee final uniqueness even if the namespaced id also collides.
                suffix = 2
                base = cid
                while cid in taken:
                    cid = f"{base}-{suffix}"
                    suffix += 1
            taken.add(cid)
            final_ids.append(cid)
            # Attach parent + final id without mutating the caller's node. Children INHERIT the
            # parent's component boundary unless they state their own: a context-driven split must
            # not silently drop the scope its parent was running under.
            # …and its baseline: a split subtree is judged against the tree as it was when the
            # original leaf FIRST started, or the gate that leaf wrote before splitting would count
            # as independent evidence for every child.
            # …and THE PROMISE — see `inherited_promise`, which both doors into a container share.
            # …and its REPOSITORY: splitting a task does not move it; dropped, the pieces would
            # have no address.
            prepared.append(replace(
                c, id=cid, parent=parent_id,
                components=list(c.components or parent.components),
                part=c.part or parent.part,
                baseline=dict(c.baseline or parent.baseline or {}),
                fix_for=c.fix_for or parent.fix_for,
                **inherited_promise(c, parent)))
        for child in prepared:
            _validate_id(child.id)       # all of them, before any of them is written: no half split
        written: list[TaskNode] = []
        try:
            for child in prepared:
                self._write_node_no_reindex(slug, child)
                written.append(child)
        except Exception:
            for child in written:        # …and nothing left behind by one that failed anyway
                try:
                    (self._dir(slug) / f"{child.id}.md").unlink(missing_ok=True)
                except Exception:
                    pass
            raise
        updated_parent = replace(
            parent,
            children=list(dict.fromkeys(parent.children + final_ids)),
        )
        self._write_node_no_reindex(slug, updated_parent)
        self._reindex(slug)
        return final_ids

    def _roots(self, slug: str) -> list[TaskNode]:
        nodes = self.list_nodes(slug)
        by_id = {n.id: n for n in nodes}
        # A node is a root if it has no parent, its parent is itself (self-parent),
        # or its parent doesn't exist in the tree (missing/dangling parent).
        return [n for n in nodes if not n.parent or n.parent == n.id or n.parent not in by_id]

    def next_leaf(self, slug: str) -> TaskNode | None:
        by_id = {n.id: n for n in self.list_nodes(slug)}

        def dfs(node: TaskNode, seen: set[str]) -> TaskNode | None:
            if node.id in seen:
                return None
            seen = seen | {node.id}  # immutable update so sibling branches stay clean
            if not node.children:                       # a leaf
                return node if node.status == "todo" else None
            for cid in node.children:
                child = by_id.get(cid)
                if child:
                    hit = dfs(child, seen)
                    if hit:
                        return hit
            return None

        for root in self._roots(slug):
            hit = dfs(root, set())
            if hit:
                return hit
        # Fallback: the structured DFS found nothing, which means the planner produced a
        # pathological tree (e.g. a mutual-parent cycle A→B, B→A where both nodes point at
        # each other as parent so list_nodes reconcile adds each as child of the other,
        # leaving _roots empty and no plain leaf reachable by DFS). Read raw on-disk nodes
        # (no in-memory reconcile) and return the first that has no children recorded on
        # disk and whose status is "todo". This guarantees the executor always makes progress
        # while any actionable leaf exists — progress over deadlock.
        d = self._dir(slug)
        if d.is_dir():
            for f in sorted(d.glob("*.md")):
                raw = _parse_md(f.read_text(encoding="utf-8"))
                if not raw.children and raw.status == "todo":
                    return raw
        return None

    def _leaves_in_order(self, slug: str) -> list[TaskNode]:
        """All leaf nodes (children-less) in DFS/tree order — mirrors next_leaf's traversal so the
        orientation brief lists tasks in the same order the executor runs them. Pathological trees
        (cycles / unreachable leaves) append any unvisited leaves in load order so none are lost."""
        nodes = self.list_nodes(slug)
        by_id = {n.id: n for n in nodes}
        out: list[TaskNode] = []
        seen: set[str] = set()

        def dfs(node: TaskNode) -> None:
            if node.id in seen:
                return
            seen.add(node.id)
            if not node.children:
                out.append(node)
                return
            for cid in node.children:
                child = by_id.get(cid)
                if child is not None:
                    dfs(child)

        for root in self._roots(slug):
            dfs(root)
        for n in nodes:                       # sweep up any unreachable leaves
            if not n.children and n.id not in seen:
                out.append(n)
                seen.add(n.id)
        return out

    def orientation_block(self, slug: str, current_id: str, *, goal: str = "",
                          read_tool: str | None = None, running=(), unchecked=()) -> str:
        """Deterministic, LLM-free "where am I" brief for a leaf sub-agent, assembled purely from
        the on-disk tree. Returns "" for the first-leaf/nothing-done state so the caller leaves the
        task text unchanged. Size-bounded (result/file/done caps) so it can't re-bloat the context
        it exists to save. Never raises.

        Parallel C3 — for a leaf that runs beside its siblings, each on a branch of its own:
        `running` are node ids of siblings running at the same time (their work is NOT in this
        leaf's checkout); `unchecked` those that landed in its base but are not judged yet. "Done:"
        stays what is `done`. Both empty: exactly the brief a leaf run alone gets."""
        leaves = self._leaves_in_order(slug)
        if not leaves:
            return ""
        done = [n for n in leaves if n.status == "done"]
        running_ids, unchecked_ids = set(running or ()), set(unchecked or ()) - set(running or ())
        in_base = [n for n in leaves if n.id in unchecked_ids and n.status != "done"]
        if not done and not in_base:
            return ""                          # first leaf / nothing finished → no brief
        # A cancelled task is no work: it is in neither the position nor the total.
        counted = [n for n in leaves if n.status != "cancelled"]
        m = len(counted)
        cur_idx = next((i for i, n in enumerate(counted) if n.id == current_id), None)
        cur_title = counted[cur_idx].title if cur_idx is not None else ""
        n_pos = (cur_idx + 1) if cur_idx is not None else len(done) + 1

        lines: list[str] = []
        g = _first_line(goal)
        if g:
            lines.append(f"Project: {g}")
        if cur_title:
            lines.append(f'Progress: task {n_pos}/{m} — now: "{cur_title}"')
        else:
            lines.append(f"Progress: task {n_pos}/{m}")

        lines.append("Done:")
        shown = done
        if len(done) > _ORIENT_DONE_CAP:
            lines.append("  (earlier tasks omitted)")
            shown = done[-_ORIENT_DONE_CAP:]
        for n in shown:
            row = f"  ✓ {n.title}"
            summary = truncate_result(n.result, _ORIENT_RESULT_CAP) if n.result else ""
            if summary:
                row += f" — {summary}"
            if n.result_files:
                row += f"  [files: {_fmt_files(n.result_files)}]"
            if n.report:
                from glyph.agent.report import orientation_line
                _said = orientation_line(n.report)
                if _said:
                    row += f"  [{_said}]"
            lines.append(row)
            # Only when all three hold: the summary really was cut, the full answer has an address,
            # and this run actually has the tool. A pointer to a tool the run does not have is a
            # guaranteed failed call at exactly the moment context is short.
            if read_tool and n.delegation_id and _was_cut(n, summary):
                total = f"{n.result_chars:,} characters" if n.result_chars else "the full answer"
                lines.append(f'      ↳ you are seeing {len(summary):,} characters of {total}. '
                             f'The rest is stored: {read_tool}(id="{n.delegation_id}")')

        if in_base:
            lines.append("In your checkout, not yet checked: " + ", ".join(n.title for n in in_base))
        beside = [n for n in leaves if n.id in running_ids and n.id != current_id and n.status != "done"]
        if beside:
            lines.append("Running at the same time (their work is NOT in your checkout; it lands "
                         "after yours may): " + ", ".join(n.title for n in beside))

        after = counted[cur_idx + 1:] if cur_idx is not None else []
        upcoming = [n.title for n in after if n.status not in SETTLED and n.id not in running_ids
                    and n.id not in unchecked_ids][:_ORIENT_UPCOMING_CAP]
        if upcoming:
            lines.append("Upcoming: " + ", ".join(upcoming))

        return "\n".join(lines)

    def reset_for_rerun(self, slug: str) -> int:
        """Prepare non-terminal leaves for a re-run. Verdict-aware idempotency guard (Bucket 1a):

        - in_progress + PASSING check_results → promoted to ``done`` (it was interrupted AFTER it
          passed; re-delegating identical inputs only reproduces the same pass).
        - in_progress WITHOUT a passing verdict → reset to ``todo`` (truly interrupted mid-work).
        - blocked → reset to ``todo`` (unchanged behaviour).

        done/todo are left as-is. Returns how many leaves were touched."""
        count = 0
        for node in self.list_nodes(slug):
            if node.children:
                continue
            if node.status == "in_progress":
                if _has_passing_verdict(node):
                    self.set_status(slug, node.id, "done")   # interrupted after passing → promote
                else:
                    self.set_status(slug, node.id, "todo")    # interrupted mid-work → re-run
                count += 1
            elif node.status == "blocked":
                self.set_status(slug, node.id, "todo")        # unchanged behaviour
                count += 1
        return count

    def reconcile_done(self, slug: str) -> int:
        """Retroactively roll up parent status from children: mark any non-leaf 'done' when ALL its
        children are done. set_status rolls up live on each 'done' transition, but a tree whose leaves
        were already done before that logic existed (legacy) never fired it — so the parents sit at
        'todo' forever and the plan reads incomplete though all real work is finished. Run to a
        fixpoint so multi-level trees fully roll up. Returns how many parents were promoted."""
        total = 0
        while True:
            nodes = self.list_nodes(slug)
            by_id = {n.id: n for n in nodes}
            changed = 0
            for n in nodes:
                if n.children and n.status not in SETTLED:
                    kids = [by_id.get(c) for c in n.children]
                    if kids and all(k is not None and k.status in SETTLED for k in kids):
                        self.set_status(slug, n.id, "done" if any(k.status == "done" for k in kids)
                                        else "cancelled")
                        changed += 1
            total += changed
            if changed == 0:
                return total

    def is_complete(self, slug: str) -> bool:
        # Every node — leaf AND parent — must be settled (done or cancelled). Parent rollup keeps these in lock-step for a
        # healthy tree (all leaves done → parents roll up), and this matches the frontend's all-nodes
        # progress, so the executor and the UI never disagree on completeness.
        nodes = self.list_nodes(slug)
        return bool(nodes) and all(n.status in SETTLED for n in nodes)

    def _scope_path(self, slug: str) -> Path:
        return self.root / "scope" / f"{slug}.json"

    def get_scope(self, slug: str) -> dict:
        f = self._scope_path(slug)
        if not f.is_file():
            return {}
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (ValueError, OSError):
            return {}

    def set_scope(self, slug: str, dimension: str, value: str, *, skipped: bool = False,
                  guessed: bool = False) -> None:
        """`guessed` marks a value the model DRAFTED from the project description rather than one
        the user stated. It must persist, or a reload would present a guess as a confirmed answer —
        the UI shows it so you know which lines are worth a second look."""
        sc = self.get_scope(slug)
        sc[dimension] = {"value": value, "skipped": skipped, "guessed": guessed}
        d = self._scope_path(slug).parent
        d.mkdir(parents=True, exist_ok=True)
        self._scope_path(slug).write_text(json.dumps(sc, indent=2, ensure_ascii=False), encoding="utf-8")
        self._write_scope_md(slug, sc)

    def scope_status(self, slug: str) -> dict:
        from glyph.knowledge.scope import SCOPE_DIMENSIONS, resolve_scope_dimension
        sc = self.get_scope(slug)
        # Resolve stored keys: new canonical English keys are found directly;
        # old stored Danish keys (from legacy data) are resolved via alias map.
        # Build a set of canonical keys that are covered.
        canonical_sc: dict = {}
        for stored_key, entry in sc.items():
            canonical = resolve_scope_dimension(stored_key)
            if canonical is not None:
                canonical_sc[canonical] = entry if isinstance(entry, dict) else {}
        # `covered` carries the RECORDED value + skipped flag (not just the key) so a caller —
        # the agent, a resumed run — can read back WHAT was scoped, not only which keys are done.
        covered = [
            {
                "key": k,
                "label": lbl,
                "value": canonical_sc[k].get("value", ""),
                "skipped": bool(canonical_sc[k].get("skipped", False)),
                # absent in every scope file written before drafting existed → False (a stated answer)
                "guessed": bool(canonical_sc[k].get("guessed", False)),
            }
            for k, lbl in SCOPE_DIMENSIONS
            if k in canonical_sc
        ]
        missing = [{"key": k, "label": lbl} for k, lbl in SCOPE_DIMENSIONS
                   if k not in canonical_sc]
        return {"covered": covered, "missing": missing}

    def scope_complete(self, slug: str) -> bool:
        return not self.scope_status(slug)["missing"]

    def _write_scope_md(self, slug: str, sc: dict) -> None:
        from glyph.knowledge.scope import SCOPE_DIMENSIONS, resolve_scope_dimension
        # Build a lookup from canonical key → stored entry (handles old Danish-keyed data)
        canonical_sc: dict = {}
        for stored_key, entry in sc.items():
            canonical = resolve_scope_dimension(stored_key)
            if canonical is not None:
                canonical_sc[canonical] = entry
        lines = ["# Project scope\n"]
        for k, lbl in SCOPE_DIMENSIONS:
            e = canonical_sc.get(k)
            if not e:
                lines.append(f"- **{lbl}**: (missing)")
            elif e.get("skipped"):
                lines.append(f"- **{lbl}**: (not applicable) {e.get('value', '')}".rstrip())
            else:
                lines.append(f"- **{lbl}**: {e.get('value', '')}")
        (self.root / "scope" / f"{slug}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _reindex(self, slug: str) -> None:
        """Write a manifest.json ledger (ids + statuses) for quick inspection/resume."""
        nodes = self.list_nodes(slug)
        manifest = {"nodes": [{"id": n.id, "title": n.title, "status": n.status,
                               "parent": n.parent, "children": n.children} for n in nodes]}
        (self._dir(slug) / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
