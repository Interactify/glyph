"""The component frame injected above a leaf task: which component you own, what you may write, and
the PUBLIC CONTRACTS of the components you are allowed to depend on.

Deterministic and LLM-free, built purely from the on-disk manifest and the source — the same shape as
blueprint.orientation_block, including its hard caps. The caps matter more here than anywhere: a
ten-dependency component's contracts could blow the very context budget this whole layer exists to
protect, so the block truncates and tells the agent to read the file directly for the rest."""
from __future__ import annotations

from pathlib import Path

from .components import Component, effective_deps
from .contract_extract import Contract, extract

#: Caps, mirroring blueprint._ORIENT_*_CAP. Chosen so the block stays ~300-600 tokens. These — not
#: the project's component count — are what bounds a task's context: they hold whether the project
#: has five components or fifty.
_INDEX_CAP = 12          # components listed in the overview
_DEPS_CAP = 5            # dependency contracts rendered in full
_SYMBOLS_CAP = 18        # symbols per dependency contract
_PATHS_CAP = 6           # owned path prefixes echoed back
_PURPOSE_CAP = 100       # chars of a neighbour's purpose line


def _clip(text: str, cap: int) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= cap else t[: cap - 1].rstrip() + "…"


def neighbourhood(components: list[Component], focus_ids: list[str]) -> list[Component]:
    """The components that are actually relevant to a task in `focus_ids`, in a stable, meaningful
    order: itself, what it depends on, what depends on IT (so it can see who its changes reach),
    then the shared component. Everything else is a name it does not need.

    This is what makes the layer work on a large project: truncating the alphabetical list showed a
    task an arbitrary slice of the map, and at thirty components that slice was mostly noise."""
    if not focus_ids:
        return list(components)
    by_id = {c.id: c for c in components}
    mine = [i for i in focus_ids if i in by_id]
    picked: list[str] = list(mine)

    def add(cid: str) -> None:
        if cid in by_id and cid not in picked:
            picked.append(cid)

    for cid in mine:                                  # what I use
        for dep in by_id[cid].depends_on:
            add(dep)
    for c in components:                              # who uses me — my changes reach them
        if any(m in c.depends_on for m in mine):
            add(c.id)
    for c in components:                              # shared code is relevant to everyone
        if c.kind == "kernel":
            add(c.id)
    return [by_id[i] for i in picked]


def index_lines(components: list[Component], focus_ids: list[str] | None = None) -> list[str]:
    """The flat overview — one line per component. With `focus_ids`, only the task's neighbourhood
    is listed and the rest is summarised as a count, so this stays the same size whether the
    project has six components or sixty."""
    relevant = neighbourhood(components, focus_ids or [])
    out = []
    for c in relevant[:_INDEX_CAP]:
        tag = " (shared)" if c.kind == "kernel" else ""
        out.append(f"  - {c.id}{tag}: {_clip(c.purpose or c.name, _PURPOSE_CAP)}")
    hidden = len(components) - min(len(relevant), _INDEX_CAP)
    if hidden > 0:
        out.append(f"  … and {hidden} other component(s) this task does not touch")
    return out


def contract_lines(contract: Contract, name: str) -> list[str]:
    """Render one neighbour's contract, capped, and honest about a non-derived surface."""
    if not contract.derived and not contract.symbols:
        note = _clip(contract.notes, 160) or "no machine-readable interface found"
        return [f"  {name} — {note}",
                f"    (contract not derived from code — read '{name}' directly before relying on it)"]
    lines = [f"  {name} — {_clip(contract.notes, 160)}" if contract.notes else f"  {name}"]
    shown = contract.symbols[:_SYMBOLS_CAP]
    lines += [f"    {s}" for s in shown]
    if len(contract.symbols) > _SYMBOLS_CAP:
        lines.append(f"    … {len(contract.symbols) - _SYMBOLS_CAP} more — read '{name}' directly")
    return lines


def component_block(root: str | Path,
                    components: list[Component],
                    owned_ids: list[str]) -> str:
    """Build the frame for a leaf that owns `owned_ids` (a list, because a planner-authorized
    cross-cutting task may legitimately span more than one). Returns "" when the project has no
    component map or the task is unassigned — the no-op path that keeps every existing project
    behaving exactly as before."""
    if not components or not owned_ids:
        return ""
    by_id = {c.id: c for c in components}
    mine = [by_id[i] for i in owned_ids if i in by_id]
    if not mine:
        return ""

    lines: list[str] = ["Components around this task (one level — there are no sub-components):"]
    lines += index_lines(components, owned_ids)
    lines.append("")

    owned_paths: list[str] = []
    for c in mine:
        owned_paths.extend(c.paths)
    names = ", ".join(f"'{c.id}'" for c in mine)
    lines.append(f"You own {names}. You may create and edit files under:")
    for p in owned_paths[:_PATHS_CAP]:
        lines.append(f"  {p}/")
    if len(owned_paths) > _PATHS_CAP:
        lines.append(f"  … and {len(owned_paths) - _PATHS_CAP} more")
    lines.append("Files outside those paths that belong to another component are off limits: the "
                 "task fails its gate if the commit touches them. Paths no component owns are fine.")

    dep_ids: list[str] = []
    for c in mine:
        for d in effective_deps(c, components):
            if d not in dep_ids and d not in owned_ids:
                dep_ids.append(d)

    if dep_ids:
        lines.append("")
        lines.append("Interfaces you may use — this is all you need to know about them:")
        for did in dep_ids[:_DEPS_CAP]:
            dep = by_id.get(did)
            if dep is None:
                continue
            lines += contract_lines(extract(root, dep), did)
        if len(dep_ids) > _DEPS_CAP:
            lines.append(f"  … {len(dep_ids) - _DEPS_CAP} more — read their code directly for those.")
        lines.append("Do not read into a neighbour's internals. If its contract does not give you "
                     "what you need, say so in your final message — that is a missing contract, "
                     "not a reason to reach in.")
    return "\n".join(lines)
