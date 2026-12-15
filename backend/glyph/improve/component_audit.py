"""Boundary proposals for the Improve board — split, merge, assign, and fix a broken dependency.

Every proposal carries its evidence as numbers, so a human can judge without reading code. All of it
is deterministic: no LLM decides that a boundary is wrong.

`tier="advisory"` is the whole integration. An advisory finding is too large for one pull request
(`improve/dispatch.py::path_for`): Fix refuses it with a pointer to Plan, autopilot never takes it,
and the board offers Plan — a task tree the person approves and runs. That is the "Glyph proposes,
you approve" rule, with no autopilot changes."""
from __future__ import annotations

import hashlib

from glyph.improve.component_graph import analyse, scan_imports
from glyph.knowledge.component_metrics import MetricsStore
from glyph.knowledge.components import Component
from glyph.knowledge.contract_extract import extract, owned_files
from glyph.knowledge.improve import Proposal

CATEGORY = "boundary"
TIER = "advisory"          # code-enforced: path_for sends this tier to Plan, so nothing auto-runs

#: A component whose sources no longer fit comfortably in one focused context is the exact failure
#: this layer exists to prevent. Expressed against the real window so it follows the model choice.
SIZE_RATIO = 0.60
#: Beyond this many exported symbols a component is doing more than one thing.
SURFACE_CAP = 40
#: God-component / does-too-much thresholds on the real import graph.
FAN_IN_CAP, FAN_OUT_CAP = 6, 8


def _pid(kind: str, *parts: str) -> str:
    return kind + "-" + hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:10]


def _proposal(pid: str, area: str, title: str, rationale: str, change: str,
              risk: str = "med", source: dict | None = None) -> Proposal:
    return Proposal(id=pid, found_by="scanner", category=CATEGORY, area=area, title=title, rationale=rationale,
                    planned_change=change, tier=TIER, source=source or {}, est_risk=risk)


def _bytes_of(root, component: Component) -> int:
    total = 0
    for p in owned_files(root, component):
        try:
            total += p.stat().st_size
        except OSError:
            continue
    return total


def audit(root: str, components: list[Component], *,
          context_limit: int = 32768, project_dir: str | None = None) -> list[Proposal]:
    """Boundary findings as proposals. [] when the project has no component map — the no-op path."""
    if not components:
        return []
    by_id = {c.id: c for c in components}
    out: list[Proposal] = []

    # 1. violations the import graph can prove
    for f in analyse(root, components):
        out.append(_proposal(
            _pid(f.rule_id, f.file, f.message[:60]),
            area=(f.file.rsplit("/", 1)[0] if "/" in f.file else f.file),
            title={"undeclared-dependency": "Declare (or remove) an undeclared dependency",
                   "internal-access": "A component is reaching into a neighbour's internals",
                   "cycle": "Break a dependency cycle between components"}.get(
                       f.rule_id, "Boundary violation"),
            rationale=f.message + f"  [{f.file}" + (f":{f.line}" if f.line else "") + "]",
            change=("Either widen the neighbour's public interface deliberately, or move the code "
                    "so the boundary holds."),
            risk="high" if f.severity == "high" else "med",
            source={"rule_id": f.rule_id, "file": f.file, "line": f.line}))

    # 2. measured context failures — the strongest split evidence there is
    if project_dir:
        for cid, splits, sessions in MetricsStore(project_dir).over_threshold():
            comp = by_id.get(cid)
            if comp is None:
                continue
            out.append(_proposal(
                _pid("split-context", cid, str(splits)),
                area=(comp.paths or [""])[0],
                title=f"Split '{comp.name}' into two components",
                rationale=(f"{splits} task(s) inside '{cid}' ran out of context and had to be split, "
                           f"across {sessions} separate sessions. That is this component failing the "
                           f"one thing the boundary is for: fitting in a single focused context."),
                change=f"Divide '{cid}' into two sibling components along its clearest seam.",
                risk="med", source={"component": cid, "splits": splits, "sessions": sessions}))

    # 3. size against the real context window
    budget = int(context_limit * 4 * SIZE_RATIO)          # ~4 chars per token
    for c in components:
        size = _bytes_of(root, c)
        if size > budget:
            out.append(_proposal(
                _pid("split-size", c.id, str(size // 1024)),
                area=(c.paths or [""])[0],
                title=f"Split '{c.name}' — it no longer fits in one context",
                rationale=(f"'{c.id}' holds ~{size // 1024} KB of source (~{size // 4} tokens), over "
                           f"{int(SIZE_RATIO * 100)}% of the {context_limit}-token window. A task in "
                           f"here cannot hold its own component."),
                change=f"Divide '{c.id}' into two sibling components.",
                risk="med", source={"component": c.id, "bytes": size, "context_limit": context_limit}))

    # 4. contract surface
    for c in components:
        contract = extract(root, c)
        if contract.derived and len(contract.symbols) > SURFACE_CAP:
            out.append(_proposal(
                _pid("split-surface", c.id, str(len(contract.symbols))),
                area=(c.paths or [""])[0],
                title=f"'{c.name}' exposes {len(contract.symbols)} symbols — probably more than one job",
                rationale=(f"A public surface that wide is hard for a neighbour to use and usually "
                           f"means the component has more than one purpose (cap is {SURFACE_CAP})."),
                change=f"Split '{c.id}', or narrow its public interface.",
                risk="low", source={"component": c.id, "symbols": len(contract.symbols)}))

    # 5. fan-in / fan-out on the real graph, plus the merge signal that keeps the list from only growing
    edges = scan_imports(root, components)
    pairs = {(e.src, e.dst) for e in edges}
    fan_in: dict[str, set[str]] = {}
    fan_out: dict[str, set[str]] = {}
    for src, dst in pairs:
        fan_out.setdefault(src, set()).add(dst)
        fan_in.setdefault(dst, set()).add(src)

    for cid, users in sorted(fan_in.items()):
        if len(users) >= FAN_IN_CAP and by_id.get(cid) and by_id[cid].kind != "kernel":
            out.append(_proposal(
                _pid("kernel", cid, str(len(users))),
                area=(by_id[cid].paths or [""])[0],
                title=f"'{by_id[cid].name}' is shared by {len(users)} components — make it the kernel",
                rationale=(f"{len(users)} components import from '{cid}'. That is not a peer, it is "
                           f"the project's shared foundation wearing a component's name."),
                change=f"Mark '{cid}' as the shared (kernel) component, or extract the shared part.",
                risk="low", source={"component": cid, "fan_in": sorted(users)}))

    for cid, used in sorted(fan_out.items()):
        if len(used) >= FAN_OUT_CAP:
            out.append(_proposal(
                _pid("split-fanout", cid, str(len(used))),
                area=(by_id[cid].paths or [""])[0] if cid in by_id else "",
                title=f"'{cid}' depends on {len(used)} other components",
                rationale=(f"Reaching into {len(used)} neighbours usually means this component is "
                           f"orchestrating rather than doing one thing."),
                change=f"Split '{cid}', or move the coordination up a level.",
                risk="low", source={"component": cid, "fan_out": sorted(used)}))

    # merge: mutual dependence means the two were never really separable
    for a, b in sorted({tuple(sorted(p)) for p in pairs if (p[1], p[0]) in pairs}):
        if by_id.get(a, Component(id=a, name=a)).kind == "kernel" or \
           by_id.get(b, Component(id=b, name=b)).kind == "kernel":
            continue
        out.append(_proposal(
            _pid("merge", a, b),
            area=(by_id[a].paths or [""])[0] if a in by_id else "",
            title=f"Merge '{a}' and '{b}' — they depend on each other",
            rationale=(f"'{a}' and '{b}' import from each other, so neither can be understood or "
                       f"changed on its own. Merging them makes the list shorter AND more honest."),
            change=f"Fold '{b}' into '{a}' (or the other way round) and keep one boundary.",
            risk="med", source={"components": [a, b]}))

    return out
