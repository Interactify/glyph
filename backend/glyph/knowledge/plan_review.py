"""The plan acceptance gate — a deterministic review of a task tree BEFORE anything executes.

Why this exists: a project-build session once wrote a one-node tree ("write docs/architecture.md"),
executed it, and reported the whole project "done". Nothing between "one node" and "the project is
finished" ever looked at the tree as a whole — task_write validates single nodes, is_complete only
counts statuses. This module is that missing look, and it is pure code: no LLM opinion decides
whether a plan covers the project.

Severities: an ERROR blocks /run-plan (overridable by an explicit human choice) and is fed back to
the planning model as a corrective nudge. A WARNING is surfaced in the UI and never blocks —
heuristics (lifecycle names, docs-only detection) must not be able to stop an honest plan.

Every check degrades gracefully when its input is absent: no component manifest → component checks
are skipped; no scope → artifact checks are skipped. That is what keeps `plan-task` trees and
legacy sessions entirely outside this gate's blast radius.

Knowledge-layer pure: no glyph.agent imports (the precedent is components.validate)."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
import re
from typing import Literal

#: A plan with a single leaf is not "a small plan" — it is the degenerate shape the gate exists to
#: catch. This is degeneracy detection, not sizing: how MANY tasks a real plan has is the
#: analysis's answer (see components.py for the same principle).
MIN_LEAVES = 2

#: Required fields per check type, mirroring accept_runner.run_checks. A malformed check silently
#: never verifies anything, which is worse than no check — the leaf would pass on zero signal.
_CHECK_FIELDS = {
    "command": ("cmd", "command"),       # either key carries the command
    "file_exists": ("path",),
    "file_contains": ("path", "text"),
    "http_ok": ("url",),
}

#: Lifecycle stems: a project plan should contain something that designs, something that builds,
#: and something that verifies. Matched against top-level ids AND titles, case-insensitively —
#: name-based, hence warning-only.
_LIFECYCLE_STEMS = {
    "design": ("architect", "design", "solution", "scope"),
    "build": ("implement", "build", "feature", "develop", "create", "setup", "scaffold"),
    "verify": ("test", "verify", "review", "polish", "qa"),
}

_DOC_EXTS = (".md", ".markdown", ".rst", ".txt")


@dataclass(frozen=True)
class Problem:
    code: str                                   # stable slug, e.g. "component-uncovered"
    severity: Literal["error", "warning"]
    message: str
    task_id: str | None = None
    component_id: str | None = None
    # Set ONLY by the ledger rules that concern one requirement (requirement-uncovered,
    # quality-no-reference). This is what lets the tree-attempt cap tell "the SAME requirement is
    # still uncovered" apart from "a DIFFERENT requirement happens to carry the same code" — a
    # planner that covers one requirement per turn changes this even while `code` stays identical.
    requirement_id: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class PlanReview:
    ok: bool                                    # True when there are no ERRORS (warnings allowed)
    problems: list[Problem] = field(default_factory=list)

    @property
    def errors(self) -> list[Problem]:
        return [p for p in self.problems if p.severity == "error"]

    @property
    def warnings(self) -> list[Problem]:
        return [p for p in self.problems if p.severity == "warning"]

    def to_dict(self) -> dict:
        return {"ok": self.ok, "problems": [p.to_dict() for p in self.problems]}


def plan_review(nodes: list, scope: list[dict] | None = None,
                components: list | None = None, *, godot_fennara: bool = False,
                ledger=None) -> PlanReview:
    """Review a task tree as a whole. `nodes` are TaskNode-shaped (duck-typed: id, title, children,
    acceptance, checks, components). `scope` is scope_status()["covered"]. `components` is the
    Component list from the manifest (or None/[] when the project has none).

    `godot_fennara` says this project is driven through Fennara, where the `godot` tool is narrowed
    to `export`. It turns on one rule: an acceptance gated on the command line is an ERROR, not a
    warning, because only an error sends the run back to planning with the gaps in front of it.

    `ledger` is a requirements Ledger (Task 1) or None. Every ledger rule is gated on it being
    given — a session with no ledger file reviews exactly as before this parameter existed."""
    problems: list[Problem] = []
    nodes = list(nodes or [])
    leaves = [n for n in nodes if not getattr(n, "children", None)]

    # -- shape ------------------------------------------------------------
    if not nodes:
        problems.append(Problem("empty-tree", "error", "The plan has no tasks at all."))
        return PlanReview(ok=False, problems=problems)
    if len(leaves) < MIN_LEAVES:
        only = leaves[0] if leaves else nodes[0]
        problems.append(Problem(
            "degenerate-tree", "error",
            f"The plan has {len(leaves)} executable task(s) — that is not a plan for a project, "
            f"it is a single errand. Break the project into the tasks it actually consists of "
            f"(architecture, setup, each feature, verification).",
            task_id=getattr(only, "id", None)))

    # -- components -------------------------------------------------------
    comp_ids = {getattr(c, "id", None) for c in (components or [])}
    comp_ids.discard(None)
    if comp_ids:
        claimed: set[str] = set()
        for n in nodes:
            for cid in (getattr(n, "components", None) or []):
                claimed.add(cid)
                if cid not in comp_ids:
                    problems.append(Problem(
                        "unknown-component", "error",
                        f"Task '{n.id}' is assigned to component '{cid}', which is not in the "
                        f"component manifest. The task would execute with the wrong path scope.",
                        task_id=n.id, component_id=cid))
        for cid in sorted(comp_ids - claimed):
            problems.append(Problem(
                "component-uncovered", "error",
                f"Component '{cid}' has no tasks. Either the plan does not build this part of the "
                f"project, or its tasks forgot their `components` entry.",
                component_id=cid))
        problems.extend(check_path_scope_conflicts(leaves, components))

    # -- checks -----------------------------------------------------------
    for n in leaves:
        for c in (getattr(n, "checks", None) or []):
            if not isinstance(c, dict):
                problems.append(Problem(
                    "malformed-check", "error",
                    f"Task '{n.id}' has a check that is not an object.", task_id=n.id))
                continue
            t = c.get("type")
            if t not in _CHECK_FIELDS:
                problems.append(Problem(
                    "malformed-check", "error",
                    f"Task '{n.id}' has a check with unknown type {t!r} — it would silently "
                    f"never run.", task_id=n.id))
            elif not any((c.get(k) or "").strip() if isinstance(c.get(k), str) else c.get(k)
                         for k in _CHECK_FIELDS[t]):
                need = " or ".join(_CHECK_FIELDS[t])
                problems.append(Problem(
                    "malformed-check", "error",
                    f"Task '{n.id}' has a '{t}' check missing its {need} — it would verify "
                    f"nothing.", task_id=n.id))

    if godot_fennara:
        from glyph.agent.engine_detect import names_godot_cli_verification
        for n in nodes:
            acc = (getattr(n, "acceptance", "") or "").strip()
            if acc and names_godot_cli_verification(acc):
                problems.append(Problem(
                    "godot-cli-acceptance", "error",
                    f"Task '{n.id}' is gated on the Godot command line. Fennara drives this project "
                    f"and the `godot` tool is narrowed to export, so nothing in this run can satisfy "
                    f"that gate. State what must be TRUE and name the Fennara tool that shows it: "
                    f"`script_diagnostics` for a script parsing clean, `validate_scene` for a scene, "
                    f"`get_scene_tree` for a node existing, `runtime_session` + `runtime_script` for "
                    f"behaviour while the game runs. Producing a build is the one exception and "
                    f"belongs to the `godot` tool's `export`.", task_id=n.id))

    # -- warnings ---------------------------------------------------------
    top = [n for n in nodes if not getattr(n, "parent", None)]
    if top:
        haystack = " ".join(f"{n.id} {getattr(n, 'title', '')}" for n in top).lower()
        for stage, stems in _LIFECYCLE_STEMS.items():
            if not any(s in haystack for s in stems):
                problems.append(Problem(
                    "no-lifecycle-phase", "warning",
                    f"No top-level task looks like a '{stage}' phase. Fine if deliberate — but a "
                    f"project plan usually designs, builds, and verifies."))

    for n in leaves:
        if not (getattr(n, "acceptance", "") or "").strip() and not (getattr(n, "checks", None) or []):
            problems.append(Problem(
                "leaf-unverifiable", "warning",
                f"Task '{n.id}' has no acceptance criterion and no checks — nothing can say "
                f"whether it succeeded.", task_id=n.id))

    ordered = [n.id for n in top]
    if len(ordered) > 1 and not all(_id[0].isdigit() for _id in ordered if _id):
        problems.append(Problem(
            "unordered-ids", "warning",
            "Top-level tasks lack numeric id prefixes (01-…, 02-…) — execution order follows id "
            "sort, so it is currently ambiguous."))

    # docs-only: the scoped project implies runnable code, but no task targets a code component.
    scope_keys = {(s.get("key") or "") for s in (scope or []) if not s.get("skipped")}
    if "technology" in scope_keys and comp_ids:
        code_comp_ids = {getattr(c, "id") for c in (components or [])
                         if any(not str(p).lower().endswith(_DOC_EXTS) and
                                not str(p).startswith("docs") for p in getattr(c, "paths", []))}
        touched = {cid for n in nodes for cid in (getattr(n, "components", None) or [])}
        if code_comp_ids and not (touched & code_comp_ids):
            problems.append(Problem(
                "docs-only-plan", "warning",
                "The scope names a technology and the components own code paths, but no task is "
                "assigned to a code component — this plan may produce only documents."))

    # -- interface vs dependency edges ------------------------------------
    problems.extend(check_interface_dependencies(nodes))

    if ledger is not None:
        problems += ledger_problems(nodes, ledger)

    return PlanReview(ok=not any(p.severity == "error" for p in problems), problems=problems)


_CLAUSE_STOP = re.compile(r"\b(?:produces|consumed\s+by|consumes)\b|[.;]", re.IGNORECASE)
_CONSUMED_BY = re.compile(r"\bconsumed\s+by\b\s*:?", re.IGNORECASE)
_CONSUMES = re.compile(r"\bconsumes\b\s*:?", re.IGNORECASE)
_PARENS = re.compile(r"\([^)]*\)")
_NUM_PREFIX = re.compile(r"^(\d+)(?:[-_.]|$)")
_RANGE_REF = re.compile(r"\b(\d{1,3})\s*[–—-]\s*(\d{1,3})\b")
_UNIT_AFTER = re.compile(r"^\s*(?:px|hz|ms|s|kb|mb|gb|%|fps|levels?|tasks?|items?|steps?)\b", re.IGNORECASE)


def _extract_clause_refs(text: str, id_by_lower: dict[str, str],
                         num_to_id: dict[int, str]) -> list[str]:
    """Extract sibling task IDs referenced inside a single `Consumed by` or `Consumes` clause.

    Parenthetical explanations (e.g. `07 (bump contract)`) are stripped first so prose numbers
    inside descriptions are ignored. Matches exact task IDs (`06-blocks-items`), numeric ranges
    (`13–14`, `02-17`), and unique numeric task prefixes (`07`, `09`, `11/10`)."""
    cleaned = _PARENS.sub(" ", text)
    found: list[str] = []
    seen: set[str] = set()

    def add(tid: str) -> None:
        if tid not in seen:
            seen.add(tid)
            found.append(tid)

    # 1. Exact task IDs (case-insensitive)
    for low, real in id_by_lower.items():
        if re.search(rf"(?<![\w-]){re.escape(low)}(?![\w-])", cleaned, re.IGNORECASE):
            add(real)
            cleaned = re.sub(rf"(?<![\w-]){re.escape(low)}(?![\w-])", " ", cleaned, flags=re.IGNORECASE)

    # 2. Numeric ranges like `13–14` or `02-17`
    def _take_range(m: re.Match) -> str:
        lo, hi = int(m.group(1)), int(m.group(2))
        if 0 <= lo < hi and hi - lo <= 50:
            hits = [num_to_id[k] for k in range(lo, hi + 1) if k in num_to_id]
            if hits:
                for tid in hits:
                    add(tid)
                return " "
        return m.group(0)

    cleaned = _RANGE_REF.sub(_take_range, cleaned)

    # 3. Individual numeric prefixes like `07`, `09`, `11/10`
    for m in re.finditer(r"(?<![\w.-])(\d{1,3})(?![\w.-])", cleaned):
        tail = cleaned[m.end():]
        if _UNIT_AFTER.match(tail):
            continue
        tid = num_to_id.get(int(m.group(1)))
        if tid:
            add(tid)
    return found


def _clauses_after(pattern: re.Pattern, text: str) -> list[str]:
    out: list[str] = []
    for m in pattern.finditer(text):
        rest = text[m.end():]
        stop = _CLAUSE_STOP.search(rest)
        out.append(rest[:stop.start()] if stop else rest)
    return out


def check_interface_dependencies(nodes: list) -> list[Problem]:
    """Catch missing `after` edges when a task's `interfaces` explicitly declares a producer/consumer
    contract with another sibling task (e.g. `Consumed by 07` or `Consumes: 06`) but the consumer
    has no direct or transitive `after` path to the producer.

    Purely deterministic: only fires on explicit sibling task references inside `interfaces`."""
    nodes = list(nodes or [])
    if len(nodes) < 2:
        return []

    by_id = {n.id: n for n in nodes if getattr(n, "id", None)}
    id_by_lower = {nid.lower(): nid for nid in by_id}

    # Unique numeric prefix -> task id (only when unambiguous across the tree)
    prefix_hits: dict[int, list[str]] = {}
    for nid in by_id:
        m = _NUM_PREFIX.match(nid)
        if m:
            prefix_hits.setdefault(int(m.group(1)), []).append(nid)
    num_to_id = {num: ids[0] for num, ids in prefix_hits.items() if len(ids) == 1}

    # Ancestor/descendant check so container/child relations are never flagged as missing `after`
    def _is_ancestor(a: str, b: str) -> bool:
        cur = getattr(by_id.get(b), "parent", None)
        visited: set[str] = set()
        while cur and cur not in visited:
            if cur == a:
                return True
            visited.add(cur)
            cur = getattr(by_id.get(cur), "parent", None)
        return False

    # Transitive `after` closure (cycle-safe)
    direct_after: dict[str, set[str]] = {
        nid: {a for a in (getattr(n, "after", None) or []) if a in by_id}
        for nid, n in by_id.items()
    }

    def _reaches(consumer: str, producer: str) -> bool:
        seen: set[str] = set()
        stack = list(direct_after.get(consumer, ()))
        while stack:
            cur = stack.pop()
            if cur == producer:
                return True
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(direct_after.get(cur, ()))
        return False

    missing: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()

    def _check_pair(producer: str, consumer: str) -> None:
        if producer == consumer or producer not in by_id or consumer not in by_id:
            return
        if _is_ancestor(producer, consumer) or _is_ancestor(consumer, producer):
            return
        if (producer, consumer) in seen_pairs:
            return
        if not _reaches(consumer, producer):
            seen_pairs.add((producer, consumer))
            missing.append((producer, consumer))

    for nid, n in by_id.items():
        iface = (getattr(n, "interfaces", "") or "").strip()
        if not iface:
            continue
        for clause in _clauses_after(_CONSUMED_BY, iface):
            for consumer in _extract_clause_refs(clause, id_by_lower, num_to_id):
                _check_pair(nid, consumer)
        for clause in _clauses_after(_CONSUMES, iface):
            for producer in _extract_clause_refs(clause, id_by_lower, num_to_id):
                _check_pair(producer, nid)

    # Transitive reduction per producer: if consumer C already depends (directly or transitively)
    # on another flagged consumer B of the same producer A, adding A -> B fixes C automatically.
    by_producer: dict[str, list[str]] = {}
    for producer, consumer in missing:
        by_producer.setdefault(producer, []).append(consumer)

    minimal: list[tuple[str, str]] = []
    for producer, consumers in by_producer.items():
        cset = set(consumers)
        for consumer in consumers:
            if any(other != consumer and _reaches(consumer, other) for other in cset):
                continue
            minimal.append((producer, consumer))

    return [
        Problem(
            "missing-interface-dependency",
            "error",
            f"Task '{consumer}' consumes '{producer}' according to the plan's `interfaces`, "
            f"but '{consumer}' has no `after` dependency (direct or transitive) on '{producer}'. "
            f"Add '{producer}' to '{consumer}'.after (or fix the interface contract) so parallel "
            f"workers do not run them out of order.",
            task_id=consumer,
        )
        for producer, consumer in minimal
    ]


def _active(ledger):
    return [r for r in ledger.requirements if r.status == "active"]


def _leaves(nodes: list) -> list:
    """Only a LEAF delivers anything. A container is a heading over the work; it is never executed,
    never verified, and nothing it claims in `covers`/`reference`/`makes_reference` is done by
    anyone. Before this, a tree whose two phase nodes carried every requirement passed the whole
    gate over four empty leaves — the exact shape (a phase per requirement, no real tasks) the
    ledger exists to reject. `covered_by_done` is deliberately NOT read through this: it names work
    already finished, whatever shape that node has.

    A cancelled leaf delivers nothing either: nothing will ever run it, so what it `covers` is not
    covered."""
    return [n for n in nodes if not getattr(n, "children", None)
            and getattr(n, "status", "") != "cancelled"]


def uncovered_requirements(nodes: list, ledger) -> list:
    """Active feature/quality requirements no LEAF claims via `covers`, and not already delivered
    by a done task (`covered_by_done`). Constraints need no task — they travel with every task in
    the brief, not as a line item in the tree."""
    covered = {c for n in _leaves(nodes) for c in (getattr(n, "covers", None) or [])}
    return [r for r in _active(ledger) if r.kind in ("feature", "quality")
            and r.id not in covered and not r.covered_by_done]


def _said(r) -> str:
    """The requirement named in the person's own words when we have them — never a bare id,
    because these messages re-enter the tree phase in front of the planning model."""
    return f"{r.id} “{r.quote}”" if r.quote else f"{r.id} ({r.text})"


def ledger_problems(nodes: list, ledger) -> list[Problem]:
    """Requirement-coverage rules, gated entirely on a ledger existing. `nodes` are TaskNode-shaped
    (duck-typed: id, parent, children, covers, reference, makes_reference)."""
    out: list[Problem] = []
    ids = {r.id for r in _active(ledger)}
    for r in uncovered_requirements(nodes, ledger):
        if r.kind == "feature":
            out.append(Problem("requirement-uncovered", "error",
                               f"Requirement {_said(r)} — {r.text} — has no task. Add a task that "
                               f"delivers it and list {r.id} in its `covers`.",
                               requirement_id=r.id))
    for r in _active(ledger):
        if r.kind != "quality" or r.covered_by_done:
            continue
        mine = [n for n in _leaves(nodes) if r.id in (getattr(n, "covers", None) or [])]
        makes = any(getattr(n, "makes_reference", False) for n in mine)
        compares = any((getattr(n, "reference", "") or "").strip() for n in mine)
        if not (makes and compares):
            out.append(Problem("quality-no-reference", "error",
                               f"Quality goal {_said(r)} — {r.text} — needs a task that MAKES its "
                               f"reference (makes_reference=true) and tasks that improve toward it "
                               f"with `reference` naming that file and how to compare; both list "
                               f"{r.id} in `covers`.",
                               requirement_id=r.id))
    for n in nodes:
        if getattr(n, "status", "") == "cancelled":
            continue                    # taken out of the plan: nothing about it is the plan's shape
        if not getattr(n, "parent", None) and not getattr(n, "children", None):
            out.append(Problem("phase-single-leaf", "error",
                               f"Phase '{n.id}' is a single task. Break it into the tasks it "
                               f"consists of (task_write with parent='{n.id}').", task_id=n.id))
        for c in getattr(n, "covers", None) or []:
            if c not in ids:
                out.append(Problem("unknown-requirement", "error",
                                   f"Task '{n.id}' covers {c}, which is not an active requirement.",
                                   task_id=n.id))
        if not getattr(n, "children", None) and getattr(n, "parent", None) \
                and not (getattr(n, "covers", None) or []):
            out.append(Problem("task-covers-nothing", "warning",
                               f"Task '{n.id}' covers no requirement (fine for setup/scaffolding).",
                               task_id=n.id))
    return out


def plan_summary(nodes: list, ledger) -> str:
    """The plan-ready notice for a ledger-backed session: no LLM opinion, pure counting."""
    phases = [n for n in nodes if not getattr(n, "parent", None)]
    leaves = _leaves(nodes)
    need = [r for r in _active(ledger) if r.kind in ("feature", "quality")]
    missing = {r.id for r in uncovered_requirements(nodes, ledger)}
    lines = [f"The plan: {len(phases)} phases, {len(leaves)} tasks. "
             f"Requirements covered: {len(need) - len(missing)} of {len(need)}."]
    # Leaves only, for the same reason the rules are: the summary must say what the review said.
    refs = [n for n in leaves if getattr(n, "makes_reference", False)]
    if refs:
        lines.append("Reference tasks: " + ", ".join(f"{n.id} ({n.title})" for n in refs))
    skipped = [d for d in ledger.decisions if d.by == "skip"]
    if skipped:
        lines.append("Defaults taken when you skipped the questions:")
        lines += [f"- {d.question} → {d.answer}" for d in skipped]
    return "\n".join(lines)


def error_fingerprint(review: PlanReview) -> list[str]:
    """The IDENTITY of every unresolved ERROR in a review, not its category. Two reviews with the
    same fingerprint have made no progress; a fingerprint that differs in ANY entry — one problem
    resolved, a different one appeared — means what is unresolved changed.

    A bare `{p.code for p in review.errors}` cannot tell these apart: a planner that clears one
    `requirement-uncovered` per turn still has SOME `requirement-uncovered` in the set until the
    very last one, so the set alone reads as "the same error" every turn even while it converges.
    Including `requirement_id`/`task_id` in the fingerprint is what fixes that — those fields name
    WHICH requirement or task the problem is about, not just what kind of problem it is."""
    return sorted(f"{p.code}|{p.requirement_id or ''}|{p.task_id or ''}" for p in review.errors)


def advance_tree_attempts(ledger, review: PlanReview) -> bool:
    """Update `ledger.tree_attempts`/`ledger.tree_error_codes` from this review's fingerprint
    (mutates `ledger` in place; the caller saves it). `tree_error_codes` holds FINGERPRINTS, not
    bare codes, despite the field's name (kept for storage compatibility with the field already on
    Ledger). Returns True once three CONSECUTIVE reviews have found the identical set of unresolved
    problems — the caller should treat the phase as "stuck"; any change at all (progress, or a new
    problem replacing an old one) resets the count to 1."""
    fp = error_fingerprint(review)
    if fp == ledger.tree_error_codes:
        ledger.tree_attempts += 1
    else:
        ledger.tree_attempts, ledger.tree_error_codes = 1, fp
    return ledger.tree_attempts > 3


def check_path_scope_conflicts(leaves: list, components: list | None) -> list[Problem]:
    """Catch a Catch-22 at plan time: a task assigned to component A whose own `file_exists` /
    `file_contains` checks require writing files owned by component B. At execution time, the
    component boundary guard rejects writes into B while the task's checks fail without them."""
    if not components:
        return []
    comps_with_paths = [c for c in components if getattr(c, "paths", None)]
    if not comps_with_paths:
        return []
    from glyph.knowledge.components import scope_violations
    out: list[Problem] = []
    for n in leaves:
        if getattr(n, "status", "") == "cancelled":
            continue
        owned = [str(cid) for cid in (getattr(n, "components", None) or []) if cid]
        if not owned:
            continue
        paths = list(dict.fromkeys(
            str(ch.get("path") or "").strip()
            for ch in (getattr(n, "checks", None) or [])
            if isinstance(ch, dict)
            and ch.get("type") in ("file_exists", "file_contains")
            and str(ch.get("path") or "").strip()
        ))
        if not paths:
            continue
        viols = scope_violations(paths, comps_with_paths, owned)
        if not viols:
            continue
        owners = sorted({ow for _, ow in viols})
        sample = ", ".join(f"{p} (owned by '{ow}')" for p, ow in viols[:5])
        if len(viols) > 5:
            sample += f" +{len(viols) - 5} more"
        add_list = ", ".join(f"'{ow}'" for ow in owners)
        out.append(Problem(
            "component-check-conflict", "error",
            f"Task '{n.id}' is assigned to components {owned}, but its checks require files owned "
            f"by another component: {sample}. The sub-agent cannot legally write there. Either add "
            f"{add_list} to this task's `components`, assign the task to {add_list}, or adjust "
            f"component paths so the task owns the files it must create.",
            task_id=n.id,
            component_id=owners[0],
        ))
    return out


def render_problems(review: PlanReview) -> str:
    """Deterministic corrective text for the planning model — the errors it must fix, the warnings
    it should consider. Stable ordering so a retry sees the same message for the same tree."""
    if not review.problems:
        return ""
    lines: list[str] = []
    if review.errors:
        lines.append("The plan was REJECTED by the plan review. Fix these before stopping:")
        lines += [f"- {p.message}" for p in review.errors]
    if review.warnings:
        lines.append("Also consider:" if review.errors else
                     "The plan review raised these concerns:")
        lines += [f"- {p.message}" for p in review.warnings]
    lines.append("Use task_write/task_decompose to complete the tree, then stop.")
    return "\n".join(lines)
