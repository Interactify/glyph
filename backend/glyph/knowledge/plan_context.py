"""The facts a planning run needs, injected instead of hoped for.

Before this module the tree-writing run had to CALL scope_status and component_status to learn what
was scoped and which components exist — and a small model that skips those calls plans from
nothing. The recorded scope values and the component manifest are just files; put them in front of
the model. Same shape as component_block/orientation_block: pure, deterministic, hard caps so the
block can never blow the very context budget planning exists to protect."""
from __future__ import annotations

_VALUE_CAP = 200          # chars per scope value
_PURPOSE_CAP = 100        # chars per component purpose
_COMPONENTS_CAP = 20      # component lines before the tail summarises


def _clip(text: str, cap: int) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= cap else t[: cap - 1].rstrip() + "…"


def plan_context_block(scope_covered: list[dict] | None,
                       components: list | None,
                       *, include_components: bool = True, ledger=None) -> str:
    """The deterministic context block for a planning-phase run.

    `scope_covered` is scope_status()["covered"] (each row: key, label, value, skipped).
    `components` is the Component list from the manifest. Empty inputs simply omit their section —
    a run before scoping has nothing to inject, and that is fine.

    `ledger` is a requirements Ledger (Task 1) or None. When given, its active requirements are
    listed so the tree-writing model can walk them without calling a status tool first."""
    lines: list[str] = []

    covered = [s for s in (scope_covered or []) if not s.get("skipped")]
    if covered:
        lines.append("THE RECORDED SCOPE (already answered — do not re-ask):")
        for s in covered:
            label = s.get("label") or s.get("key") or "?"
            lines.append(f"  {label}: {_clip(s.get('value', ''), _VALUE_CAP)}")

    comps = list(components or [])
    if comps and include_components:
        if lines:
            lines.append("")
        lines.append("THE COMPONENT MANIFEST (every component needs at least one task):")
        for c in comps[:_COMPONENTS_CAP]:
            deps = ", ".join(getattr(c, "depends_on", []) or [])
            tag = " (shared)" if getattr(c, "kind", "") == "kernel" else ""
            row = f"  - {c.id}{tag}: {_clip(getattr(c, 'purpose', '') or c.name, _PURPOSE_CAP)}"
            paths = ", ".join(getattr(c, "paths", []) or [])
            if paths:
                row += f"  [paths: {_clip(paths, 120)}]"
            if deps:
                row += f"  [uses: {deps}]"
            lines.append(row)
        if len(comps) > _COMPONENTS_CAP:
            lines.append(f"  … and {len(comps) - _COMPONENTS_CAP} more (component_status lists all)")

    if ledger is not None:
        active = [r for r in ledger.requirements if r.status == "active"]
        if active:
            if lines:
                lines.append("")
            lines.append("THE REQUIREMENTS LEDGER (every feature/quality id needs a task in `covers`):")
            for r in active[:300]:
                done = f"  [already done by {', '.join(r.covered_by_done)}]" if r.covered_by_done else ""
                lines.append(f"  {r.id} [{r.area}/{r.kind}] {_clip(r.text, 160)}{done}")

    return "\n".join(lines)
