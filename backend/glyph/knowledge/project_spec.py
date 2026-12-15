"""The Project Spec: one living source of truth for a project being planned.

Replaces the overlapping 8-dimension scope + quote-checked requirements ledger + separate components
detour with one clean, durable document on disk (`<project_dir>/specs/<session>.json` + `.md`).

Knowledge-layer pure: no glyph.agent imports."""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from glyph.knowledge.plan_review import (
    MIN_LEAVES,
    PlanReview,
    Problem,
    _CHECK_FIELDS,
    _LIFECYCLE_STEMS,
    check_path_scope_conflicts,
    error_fingerprint,
)

SPEC_KINDS = ("feature", "quality", "constraint", "non_goal")
_WS = re.compile(r"\s+")
_FAKE_PARENTS = frozenset({"null", "none", "nil", "undefined"})


def normalise_text(s: str) -> str:
    return _WS.sub(" ", (s or "").strip()).casefold()


def clean_parent(parent: str | None) -> str | None:
    """Turn model artefacts like 'null', 'none', or '' into a real None."""
    if parent is None:
        return None
    p = str(parent).strip()
    if not p or p.casefold() in _FAKE_PARENTS:
        return None
    return p


@dataclass
class SpecItem:
    id: str
    area: str
    text: str
    kind: str = "feature"              # feature | quality | constraint | non_goal
    status: str = "active"             # active | dropped
    covered_by_done: list[str] = field(default_factory=list)
    dropped_reason: str = ""


@dataclass
class SpecDecision:
    topic: str
    question: str
    answer: str
    by: str = "user"                   # user | default


@dataclass
class ProjectSpec:
    goal: str = ""
    audience: str = ""
    tech_stack: str = ""
    quality_bar: str = ""
    reference: str = ""
    out_of_scope: list[str] = field(default_factory=list)
    open_topics: list[str] = field(default_factory=list)
    items: list[SpecItem] = field(default_factory=list)
    decisions: list[SpecDecision] = field(default_factory=list)
    confirmed: bool = False
    skipped_rest: bool = False
    mode: str = "new"                  # new | rest
    phase_stops: bool = False
    approved_nodes: list[str] = field(default_factory=list)
    plan_attempts: int = 0
    plan_error_fp: list[str] = field(default_factory=list)
    next_id: int = 1


def active_items(spec: ProjectSpec) -> list[SpecItem]:
    return [it for it in spec.items if it.status == "active"]


def spec_summary(spec: ProjectSpec) -> dict:
    active = active_items(spec)
    by_area: dict[str, int] = {}
    for it in active:
        a = it.area or "General"
        by_area[a] = by_area.get(a, 0) + 1
    return {
        "goal": spec.goal,
        "confirmed": spec.confirmed,
        "skipped_rest": spec.skipped_rest,
        "mode": spec.mode,
        "items": len(active),
        "open_topics": list(spec.open_topics),
        "by_area": by_area,
        "by_kind": {k: sum(1 for it in active if it.kind == k) for k in SPEC_KINDS},
    }


def _from_dict(d: dict) -> ProjectSpec:
    spec = ProjectSpec()
    for k in (
        "goal", "audience", "tech_stack", "quality_bar", "reference",
        "out_of_scope", "open_topics", "confirmed", "skipped_rest",
        "mode", "phase_stops", "approved_nodes", "plan_attempts",
        "plan_error_fp", "next_id",
    ):
        if k in d:
            setattr(spec, k, d[k])
    spec.out_of_scope = [str(x).strip() for x in (spec.out_of_scope or []) if str(x).strip()]
    spec.open_topics = [str(x).strip() for x in (spec.open_topics or []) if str(x).strip()]
    spec.approved_nodes = [str(x) for x in (spec.approved_nodes or []) if x]
    spec.plan_error_fp = [str(x) for x in (spec.plan_error_fp or []) if x]
    spec.items = [
        SpecItem(**{k: v for k, v in it.items() if k in SpecItem.__dataclass_fields__})
        for it in (d.get("items") or []) if isinstance(it, dict)
    ]
    spec.decisions = [
        SpecDecision(**{k: v for k, v in dec.items() if k in SpecDecision.__dataclass_fields__})
        for dec in (d.get("decisions") or []) if isinstance(dec, dict)
    ]
    return spec


class SpecStore:
    def __init__(self, project_dir: str):
        self.root = Path(project_dir) / "specs"

    def path(self, slug: str) -> Path:
        return self.root / f"{slug}.json"

    def exists(self, slug: str) -> bool:
        return self.path(slug).is_file()

    def load(self, slug: str) -> ProjectSpec:
        p = self.path(slug)
        if not p.is_file():
            return ProjectSpec()
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            self._quarantine(p)
            return ProjectSpec()
        except OSError:
            return ProjectSpec()
        if not isinstance(data, dict):
            self._quarantine(p)
            return ProjectSpec()
        return _from_dict(data)

    def _quarantine(self, path: Path) -> None:
        if not path.is_file():
            return
        try:
            ts = int(time.time())
            target = path.with_suffix(f".json.corrupt-{ts}")
            if target.is_file():
                for i in range(1, 101):
                    target = path.with_suffix(f".json.corrupt-{ts}-{i}")
                    if not target.is_file():
                        break
                else:
                    return
            path.rename(target)
        except OSError:
            pass

    def save(self, slug: str, spec: ProjectSpec) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.path(slug).with_suffix(".json.tmp")
        tmp.write_text(json.dumps(asdict(spec), indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path(slug))
        self.path(slug).with_suffix(".md").write_text(render_md(spec), encoding="utf-8")

    def add_items(self, slug: str, items: list[dict]) -> tuple[list[SpecItem], list[SpecItem]]:
        """Add items with GLOBAL deduplication across all areas (normalised text match).
        Returns (added, duplicates)."""
        spec = self.load(slug)
        added, dupes = add_items_in_memory(spec, items)
        self.save(slug, spec)
        return added, dupes


def add_items_in_memory(spec: ProjectSpec, items: list[dict]) -> tuple[list[SpecItem], list[SpecItem]]:
    """Mutates `spec` in place, globally deduplicating active items by normalised text."""
    added: list[SpecItem] = []
    dupes: list[SpecItem] = []
    for raw in items:
        text = str(raw.get("text") or "").strip()
        if not text:
            continue
        norm = normalise_text(text)
        hit = next((it for it in spec.items if it.status == "active" and normalise_text(it.text) == norm), None)
        if hit is not None:
            dupes.append(hit)
            continue
        area = str(raw.get("area") or "General").strip() or "General"
        kind = raw.get("kind") if raw.get("kind") in SPEC_KINDS else "feature"
        covered = [str(x) for x in (raw.get("covered_by_done") or []) if x]
        item = SpecItem(
            id=f"S{spec.next_id}",
            area=area,
            text=text,
            kind=kind,
            status="active",
            covered_by_done=covered,
        )
        spec.next_id += 1
        spec.items.append(item)
        added.append(item)
    return added, dupes


def _clip(text: str, cap: int) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= cap else t[: cap - 1].rstrip() + "…"


def render_md(spec: ProjectSpec) -> str:
    lines = ["# Project Spec\n"]
    if spec.goal:
        lines.append(f"## Goal\n{spec.goal}\n")
    if spec.audience:
        lines.append(f"## Audience\n{spec.audience}\n")
    if spec.tech_stack:
        lines.append(f"## Tech & Platform\n{spec.tech_stack}\n")
    if spec.quality_bar:
        lines.append(f"## Quality Bar\n{spec.quality_bar}\n")
    if spec.reference:
        lines.append(f"## Reference Target\n{spec.reference}\n")
    if spec.out_of_scope:
        lines.append("## Out of Scope")
        lines.extend(f"- {x}" for x in spec.out_of_scope)
        lines.append("")
    if spec.items:
        lines.append("## Agreed Scope")
        by_area: dict[str, list[SpecItem]] = {}
        for it in spec.items:
            by_area.setdefault(it.area or "General", []).append(it)
        for area, group in by_area.items():
            lines.append(f"### {area}")
            for it in group:
                mark = "~~" if it.status == "dropped" else ""
                done = f" *(done: {', '.join(it.covered_by_done)})*" if it.covered_by_done else ""
                lines.append(f"- {mark}**{it.id}** [{it.kind}] {it.text}{mark}{done}")
            lines.append("")
    if spec.open_topics and not spec.confirmed:
        lines.append("## Open Topics")
        lines.extend(f"- {t}" for t in spec.open_topics)
        lines.append("")
    defaults = [d for d in spec.decisions if d.by == "default"]
    if defaults:
        lines.append("## Defaults Taken")
        lines.extend(f"- {d.topic}: {d.question} → {d.answer}" for d in defaults)
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def spec_to_brief(spec: ProjectSpec) -> str:
    """Compact authoritative brief written to `session.brief` once the spec is confirmed, so every
    executing leaf sub-agent, verifier, and coordinator sees the real agreed project facts."""
    parts: list[str] = []
    if spec.goal:
        parts.append(f"Goal: {_clip(spec.goal, 400)}")
    if spec.audience:
        parts.append(f"Audience: {_clip(spec.audience, 200)}")
    if spec.tech_stack:
        parts.append(f"Tech & Platform: {_clip(spec.tech_stack, 300)}")
    if spec.quality_bar:
        parts.append(f"Quality Bar: {_clip(spec.quality_bar, 300)}")
    if spec.reference:
        parts.append(f"Reference: {_clip(spec.reference, 250)}")
    if spec.out_of_scope:
        parts.append("Out of scope: " + "; ".join(_clip(x, 120) for x in spec.out_of_scope[:12]))
    constraints = [it for it in active_items(spec) if it.kind == "constraint"]
    if constraints:
        parts.append("Constraints: " + "; ".join(_clip(c.text, 140) for c in constraints[:15]))
    return "\n".join(parts)


def spec_context_block(spec: ProjectSpec, *, existing_nodes: list | None = None) -> str:
    """Deterministic context block injected into the `plan` phase so the planner sees every agreed
    fact and item ID without burning a turn calling status tools."""
    lines: list[str] = ["THE CONFIRMED PROJECT SPEC (already agreed with the person):"]
    if spec.goal:
        lines.append(f"  Goal: {_clip(spec.goal, 400)}")
    if spec.audience:
        lines.append(f"  Audience: {_clip(spec.audience, 200)}")
    if spec.tech_stack:
        lines.append(f"  Tech & Platform: {_clip(spec.tech_stack, 300)}")
    if spec.quality_bar:
        lines.append(f"  Quality Bar: {_clip(spec.quality_bar, 300)}")
    if spec.reference:
        lines.append(f"  Reference Target: {_clip(spec.reference, 250)}")
    if spec.out_of_scope:
        lines.append("  Out of scope: " + "; ".join(_clip(x, 120) for x in spec.out_of_scope[:15]))

    active = active_items(spec)
    if active:
        lines.append("")
        lines.append("SPEC ITEMS (every active feature/quality id must appear in `covers` of at least one task):")
        for it in active[:200]:
            done = f"  [already done by {', '.join(it.covered_by_done)}]" if it.covered_by_done else ""
            lines.append(f"  {it.id} [{it.area}/{it.kind}] {_clip(it.text, 180)}{done}")

    if existing_nodes:
        settled = [n for n in existing_nodes if getattr(n, "status", "") in ("done", "in_progress")]
        if settled:
            lines.append("")
            lines.append("EXISTING FINISHED/ACTIVE TASKS (keep intact; do not recreate these ids):")
            for n in settled[:80]:
                lines.append(f"  - {n.id} [{n.status}] {_clip(getattr(n, 'title', ''), 120)}")

    return "\n".join(lines)


def _active_leaves(nodes: list) -> list:
    return [
        n for n in nodes
        if not getattr(n, "children", None) and getattr(n, "status", "") != "cancelled"
    ]


def uncovered_spec_items(nodes: list, spec: ProjectSpec) -> list[SpecItem]:
    """Active feature/quality items not covered by any non-cancelled leaf and not already done."""
    covered = {c for n in _active_leaves(nodes) for c in (getattr(n, "covers", None) or [])}
    return [
        it for it in active_items(spec)
        if it.kind in ("feature", "quality")
        and it.id not in covered
        and not it.covered_by_done
    ]


def _find_after_cycle(nodes: list) -> list[str] | None:
    """Return a cycle path if `after` edges form a cycle, else None."""
    graph: dict[str, list[str]] = {}
    ids = {n.id for n in nodes}
    for n in nodes:
        graph[n.id] = [a for a in (getattr(n, "after", None) or []) if a in ids]
    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done

    def dfs(u: str, path: list[str]) -> list[str] | None:
        state[u] = 1
        for v in graph.get(u, []):
            if state.get(v) == 1:
                idx = path.index(v) if v in path else 0
                return path[idx:] + [v]
            if state.get(v, 0) == 0:
                cyc = dfs(v, path + [v])
                if cyc:
                    return cyc
        state[u] = 2
        return None

    for nid in sorted(graph):
        if state.get(nid, 0) == 0:
            cyc = dfs(nid, [nid])
            if cyc:
                return cyc
    return None


def validate_spec_plan(
    nodes: list,
    spec: ProjectSpec,
    components: list | None = None,
    *,
    godot_fennara: bool = False,
) -> PlanReview:
    """Deterministic review of a task tree against a ProjectSpec.
    Pure code — fast, exact, actionable error messages."""
    problems: list[Problem] = []
    nodes = list(nodes or [])
    if not nodes:
        problems.append(Problem("empty-tree", "error", "The plan has no tasks at all."))
        return PlanReview(ok=False, problems=problems)

    by_id = {n.id: n for n in nodes}
    leaves = _active_leaves(nodes)

    if len(leaves) < MIN_LEAVES:
        only = leaves[0] if leaves else nodes[0]
        problems.append(Problem(
            "degenerate-tree", "error",
            f"The plan has only {len(leaves)} executable task(s). Break the project into concrete "
            f"phases and small, verifiable tasks.",
            task_id=getattr(only, "id", None),
        ))

    # -- hierarchy & parent sanity ---------------------------------------
    for n in nodes:
        if getattr(n, "status", "") == "cancelled":
            continue
        p = getattr(n, "parent", None)
        if p is not None and str(p).strip().casefold() in _FAKE_PARENTS:
            problems.append(Problem(
                "invalid-parent", "error",
                f"Task '{n.id}' has literal parent {p!r} instead of omitting parent (null).",
                task_id=n.id,
            ))
        elif p and p not in by_id:
            problems.append(Problem(
                "missing-parent", "error",
                f"Task '{n.id}' references parent '{p}', which does not exist in the plan.",
                task_id=n.id,
            ))
        elif not p and not getattr(n, "children", None):
            problems.append(Problem(
                "phase-single-leaf", "error",
                f"Top-level phase '{n.id}' has no subtasks — put concrete tasks inside it.",
                task_id=n.id,
            ))

    # -- dependency sanity ------------------------------------------------
    for n in nodes:
        if getattr(n, "status", "") == "cancelled":
            continue
        for dep in (getattr(n, "after", None) or []):
            if dep == n.id:
                problems.append(Problem(
                    "self-dependency", "error",
                    f"Task '{n.id}' lists itself in `after`.",
                    task_id=n.id,
                ))
            elif dep not in by_id:
                problems.append(Problem(
                    "unknown-dependency", "error",
                    f"Task '{n.id}' waits for '{dep}' in `after`, which is not a task id in the plan.",
                    task_id=n.id,
                ))
    cycle = _find_after_cycle(nodes)
    if cycle:
        problems.append(Problem(
            "dependency-cycle", "error",
            f"Circular `after` dependency: {' -> '.join(cycle)}. Remove one edge so tasks can run.",
            task_id=cycle[0],
        ))

    # -- components (only when declared) ----------------------------------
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
                        f"Task '{n.id}' uses component '{cid}', which is not declared.",
                        task_id=n.id, component_id=cid,
                    ))
        for cid in sorted(comp_ids - claimed):
            problems.append(Problem(
                "component-uncovered", "error",
                f"Component '{cid}' has no tasks assigned to it.",
                component_id=cid,
            ))
        problems.extend(check_path_scope_conflicts(leaves, components))

    # -- checks -----------------------------------------------------------
    for n in leaves:
        for c in (getattr(n, "checks", None) or []):
            if not isinstance(c, dict):
                problems.append(Problem(
                    "malformed-check", "error",
                    f"Task '{n.id}' has a check that is not an object.",
                    task_id=n.id,
                ))
                continue
            t = c.get("type")
            if t not in _CHECK_FIELDS:
                problems.append(Problem(
                    "malformed-check", "error",
                    f"Task '{n.id}' has a check with unknown type {t!r} (valid: {', '.join(_CHECK_FIELDS)}).",
                    task_id=n.id,
                ))
            elif not any(
                (c.get(k) or "").strip() if isinstance(c.get(k), str) else c.get(k)
                for k in _CHECK_FIELDS[t]
            ):
                need = " or ".join(_CHECK_FIELDS[t])
                problems.append(Problem(
                    "malformed-check", "error",
                    f"Task '{n.id}' has a '{t}' check missing its {need}.",
                    task_id=n.id,
                ))

    if godot_fennara:
        from glyph.agent.engine_detect import names_godot_cli_verification
        for n in nodes:
            acc = (getattr(n, "acceptance", "") or "").strip()
            if acc and names_godot_cli_verification(acc):
                problems.append(Problem(
                    "godot-cli-acceptance", "error",
                    f"Task '{n.id}' is gated on the Godot CLI instead of Fennara MCP tools.",
                    task_id=n.id,
                ))

    # -- spec coverage ----------------------------------------------------
    valid_ids = {it.id for it in active_items(spec)}
    for it in uncovered_spec_items(nodes, spec):
        problems.append(Problem(
            "spec-item-uncovered", "error",
            f"Spec item {it.id} ({it.area}): \"{it.text}\" has no task. Add or update a task and "
            f"include \"{it.id}\" in its `covers` list.",
            requirement_id=it.id,
        ))
    for n in nodes:
        if getattr(n, "status", "") == "cancelled":
            continue
        for cid in (getattr(n, "covers", None) or []):
            if valid_ids and cid not in valid_ids:
                problems.append(Problem(
                    "unknown-spec-item", "error",
                    f"Task '{n.id}' covers '{cid}', which is not an active spec item id "
                    f"({', '.join(sorted(valid_ids))}).",
                    task_id=n.id,
                ))

    # Concrete reference target (at most ONE shared reference setup needed for the project)
    if (spec.reference or "").strip():
        has_maker = any(getattr(n, "makes_reference", False) for n in leaves)
        has_comparer = any((getattr(n, "reference", "") or "").strip() for n in leaves)
        if not (has_maker and has_comparer):
            problems.append(Problem(
                "reference-missing", "error",
                f"The spec defines a Reference Target (\"{_clip(spec.reference, 120)}\"): include "
                f"one early task with `makes_reference: true` that creates/records the reference, "
                f"and at least one task that compares against it via `reference`.",
            ))

    # -- non-blocking warnings --------------------------------------------
    top = [n for n in nodes if not clean_parent(getattr(n, "parent", None))]
    if top:
        haystack = " ".join(f"{n.id} {getattr(n, 'title', '')}" for n in top).lower()
        for stage, stems in _LIFECYCLE_STEMS.items():
            if not any(s in haystack for s in stems):
                problems.append(Problem(
                    "no-lifecycle-phase", "warning",
                    f"No top-level phase looks like a '{stage}' phase (fine if deliberate).",
                ))
    for n in leaves:
        if not (getattr(n, "acceptance", "") or "").strip() and not (getattr(n, "checks", None) or []):
            problems.append(Problem(
                "leaf-unverifiable", "warning",
                f"Task '{n.id}' has no `acceptance` and no `checks`.",
                task_id=n.id,
            ))

    return PlanReview(ok=not any(p.severity == "error" for p in problems), problems=problems)


def advance_spec_plan_attempts(spec: ProjectSpec, review: PlanReview) -> bool:
    """Progress-aware stuck detector: True only after 3 consecutive identical error fingerprints."""
    fp = error_fingerprint(review)
    if fp == spec.plan_error_fp:
        spec.plan_attempts += 1
    else:
        spec.plan_attempts, spec.plan_error_fp = 1, fp
    return spec.plan_attempts > 3


def spec_plan_summary(nodes: list, spec: ProjectSpec) -> str:
    """Deterministic human-readable summary of a ready plan."""
    phases = [n for n in nodes if not clean_parent(getattr(n, "parent", None)) and getattr(n, "status", "") != "cancelled"]
    leaves = _active_leaves(nodes)
    need = [it for it in active_items(spec) if it.kind in ("feature", "quality")]
    missing = {it.id for it in uncovered_spec_items(nodes, spec)}
    lines = [
        f"Plan ready: {len(phases)} phase(s), {len(leaves)} task(s). "
        f"Spec coverage: {len(need) - len(missing)}/{len(need)}."
    ]
    for p in phases:
        kids = [n for n in leaves if n.parent == p.id]
        lines.append(f"- **{p.title}** ({len(kids)} task(s))")
    defaults = [d for d in spec.decisions if d.by == "default"]
    if defaults:
        lines.append("")
        lines.append("Defaults taken when you skipped remaining questions:")
        lines.extend(f"- {d.topic}: {d.question} → {d.answer}" for d in defaults)
    return "\n".join(lines)
