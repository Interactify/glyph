"""Component boundaries — a project's FLAT list of bounded modules, each with one purpose, the paths
it owns, and the components it may depend on. This is the layer that says what the project MAY be.

Deliberately ONE LEVEL: there are no sub-components. A component that grows too big splits into two
SIBLINGS, so the list grows by one and never gains a level. All depth lives in the code itself, read
on demand and never has to be scrolled by a human.

HOW MANY is decided by the analysis, not by a configured number. An existing repo gets its count
declared by hand, a new project gets it from the planning phase. A project with twenty genuinely
distinct functions has twenty components, and forcing that into eight would produce worse
boundaries, not better.

What protects the context window is NOT the total — it is what a single task is shown:
`component_block` renders the task's own component plus its declared neighbours' contracts, capped
independently (see _DEPS_CAP / _SYMBOLS_CAP there). Measured: the flat index costs ~180 tokens at
thirty components. So the total is a legibility question, not a budget one, and it is left to the
analysis. RUNAWAY_CAP below is only a backstop against a model generating in a loop.

STORAGE, ON PURPOSE, IN THE USER'S REPO: a boundary is an architectural commitment that must be
reviewed in a PR alongside the code it constrains, so the manifest lives in the user's repo and
changing it SHOULD show up in `git status`, where every clean-tree guard reads it. (It used to be
kept out of `docs/atlas/` for that reason too, back when the guards exempted that path; the atlas
and the exemption are both gone, and nothing in a repository is hidden from them now.)
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return re.sub(r"-{2,}", "-", s) or "component"


#: Backstop ONLY — not a design rule and not a target. No real project reaches it; it exists so a
#: model looping during inference cannot write an unbounded manifest. Do not turn this back into a
#: "recommended maximum": how many components a project has is the analysis's answer, not a setting.
RUNAWAY_CAP = 60

_MANIFEST_SUBDIR = os.path.join("docs", "components")
#: Forward-slash git path prefix for the boundary manifest — the one place other modules key on.
COMPONENTS_PATH_PREFIX = _MANIFEST_SUBDIR.replace(os.sep, "/") + "/"     # "docs/components/"


def norm_path(p: str) -> str:
    """Normalize a repo-relative path/prefix to forward slashes with no leading './' or trailing '/'."""
    # both separators explicitly: os.sep is "/" on posix, so it alone would let a manifest written
    # on Windows keep its backslashes and silently never match anything
    s = (p or "").strip().replace("\\", "/").replace(os.sep, "/").strip()
    while s.startswith("./"):
        s = s[2:]
    return s.strip("/")


def path_matches(path: str, prefix: str) -> bool:
    """True if repo-relative `path` sits at or under `prefix`. Both are normalized first."""
    p, pre = norm_path(path), norm_path(prefix)
    if not pre:                       # an empty prefix would silently own the whole repo
        return False
    return p == pre or p.startswith(pre + "/")


@dataclass
class Component:
    id: str
    name: str
    purpose: str = ""
    paths: list[str] = field(default_factory=list)
    #: Generated/vendored globs inside `paths`: exempt from the post-leaf diff gate, invisible to
    #: contract extraction, excluded from split metrics. Every real project has some.
    generated: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)
    #: "normal" | "kernel". A kernel is an implicit dependency of EVERY component: readable
    #: everywhere, writable only from its own tasks. Without it the design dies on day one on any
    #: real project, because shared code has no home.
    kind: str = "normal"
    contract_hash: str = ""
    #: False when the language has no deterministic symbol extractor and the contract fell back to
    #: the component's own purpose text — the UI says so rather than letting the agent trust a guess.
    derived: bool = True
    source: str = "declared"          # "declared" (human/planner) | "inferred" (automated inference)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Component":
        return cls(id=d["id"], name=d.get("name", ""), purpose=d.get("purpose", ""),
                   paths=[norm_path(p) for p in (d.get("paths") or []) if norm_path(p)],
                   generated=[norm_path(p) for p in (d.get("generated") or []) if norm_path(p)],
                   depends_on=list(d.get("depends_on") or []),
                   kind=d.get("kind", "normal"),
                   contract_hash=d.get("contract_hash", ""),
                   derived=bool(d.get("derived", True)),
                   source=d.get("source", "declared"))


def kernel_ids(components: list[Component]) -> list[str]:
    return [c.id for c in components if c.kind == "kernel"]


def effective_deps(component: Component, components: list[Component]) -> list[str]:
    """Declared dependencies plus every kernel (implicit for all), minus self. Order is stable."""
    seen, out = {component.id}, []
    for cid in list(component.depends_on) + kernel_ids(components):
        if cid not in seen:
            seen.add(cid)
            out.append(cid)
    return out


class ComponentStore:
    """JSON ledger at <root>/docs/components/manifest.json — inside the user's repo, on purpose."""

    def __init__(self, root_dir: str):
        self.root = Path(root_dir)
        self.path = self.root / _MANIFEST_SUBDIR / "manifest.json"

    def load(self) -> list[Component]:
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        out = []
        for d in data.get("components", []):
            try:
                out.append(Component.from_dict(d))
            except KeyError:
                continue          # a hand-edited entry missing an id shouldn't blank the whole map
        return out

    def save(self, components: list[Component]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "components": [c.to_dict() for c in components]}
        self.path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    def upsert(self, comp: Component) -> list[Component]:
        comps = [c for c in self.load() if c.id != comp.id] + [comp]
        self.save(comps)
        return comps

    def delete(self, comp_id: str) -> list[Component]:
        comps = [c for c in self.load() if c.id != comp_id]
        self.save(comps)
        return comps

    def get(self, comp_id: str) -> Component | None:
        return next((c for c in self.load() if c.id == comp_id), None)

    # ---- ownership -------------------------------------------------------
    def owner_of(self, path: str, components: list[Component] | None = None) -> str | None:
        """Longest matching prefix wins, so nesting (src/api and src/api/auth) is unambiguous.
        Returns None for a path nobody claims — and unowned paths are free for everyone, which is
        what makes rolling this out on an existing repo safe."""
        return _owner_of(norm_path(path), self.load() if components is None else components)

    def foreign_paths(self, comp_id: str,
                      components: list[Component] | None = None) -> dict[str, list[str]]:
        """{other_component_id: [prefixes]} — everything owned by somebody else. Kernels are
        included: they are readable everywhere but writable only from their own tasks."""
        comps = self.load() if components is None else components
        return {c.id: list(c.paths) for c in comps if c.id != comp_id and c.paths}


def _cycles(components: list[Component]) -> list[list[str]]:
    """Every simple cycle in the DECLARED dependency edges, as id paths. DFS with a colour map."""
    by_id = {c.id: c for c in components}
    colour: dict[str, int] = {}          # 0=unvisited 1=on stack 2=done
    found: list[list[str]] = []

    def walk(cid: str, stack: list[str]) -> None:
        colour[cid] = 1
        stack.append(cid)
        for dep in by_id[cid].depends_on if cid in by_id else []:
            if dep not in by_id:
                continue
            if colour.get(dep, 0) == 1:
                found.append(stack[stack.index(dep):] + [dep])
            elif colour.get(dep, 0) == 0:
                walk(dep, stack)
        stack.pop()
        colour[cid] = 2

    for c in components:
        if colour.get(c.id, 0) == 0:
            walk(c.id, [])
    return found


def validate(components: list[Component]) -> dict:
    """Deterministic boundary check. Errors block a save; warnings are informational. `unassigned` is
    kept in the return shape for API/frontend compatibility but is always empty: it used to name code
    areas no component claimed, sourced from the Codebase Atlas's area breakdown (deleted) — there is
    no other source for "what are this repo's areas" wired in here now.

    An ambiguous boundary is worse than no boundary, so anything that would make enforcement
    nondeterministic (duplicate ids, two components claiming the same path) is a hard error."""
    errors: list[str] = []
    warnings: list[str] = []

    if len(components) > RUNAWAY_CAP:
        errors.append(
            f"{len(components)} components — past the {RUNAWAY_CAP} backstop. This is not a design "
            f"limit; a list this long almost always means inference ran away. Re-infer, or remove "
            f"the ones that are not real boundaries.")

    seen_ids: set[str] = set()
    for c in components:
        if not c.id:
            errors.append("a component has no id")
            continue
        if c.id in seen_ids:
            errors.append(f"duplicate component id '{c.id}'")
        seen_ids.add(c.id)
        if not c.paths:
            warnings.append(f"'{c.id}' owns no paths — it cannot scope anything yet")
        if c.kind not in ("normal", "kernel"):
            errors.append(f"'{c.id}' has unknown kind '{c.kind}'")

    # two components claiming the exact same prefix makes ownership nondeterministic
    claimed: dict[str, str] = {}
    for c in components:
        for pre in c.paths:
            p = norm_path(pre)
            if not p:
                errors.append(f"'{c.id}' declares an empty path, which would own the whole repo")
                continue
            if p in claimed and claimed[p] != c.id:
                errors.append(f"'{c.id}' and '{claimed[p]}' both claim '{p}' — ownership must be "
                              f"unambiguous (nesting is fine, an exact tie is not)")
            claimed.setdefault(p, c.id)

    for c in components:
        for dep in c.depends_on:
            if dep == c.id:
                errors.append(f"'{c.id}' depends on itself")
            elif dep not in seen_ids:
                errors.append(f"'{c.id}' depends on unknown component '{dep}'")
        if c.kind == "kernel" and c.depends_on:
            warnings.append(f"kernel '{c.id}' declares dependencies — a kernel is an implicit "
                            f"dependency of everything, so this is a cycle waiting to happen")

    for cyc in _cycles(components):
        warnings.append("dependency cycle: " + " → ".join(cyc))

    return {"errors": errors, "warnings": warnings, "unassigned": []}


def is_generated(path: str, components: list[Component]) -> bool:
    """Generated/vendored output is exempt from the boundary: nobody hand-writes it, so calling a
    machine's output a boundary violation reports a person for something they did not do. What is
    generated is declared per component (`Component.generated`) — never guessed from a path, which
    is how the deleted atlas's own blanket `docs/atlas/` exemption came to hide the person's
    files."""
    p = norm_path(path)
    for c in components:
        for g in getattr(c, "generated", None) or ():
            gg = norm_path(g)
            if fnmatch.fnmatch(p, gg) or p == gg or p.startswith(gg + "/"):
                return True
    return False


def scope_violations(paths: list[str], components: list[Component],
                     owned_ids: list[str]) -> list[tuple[str, str]]:
    """[(path, owning_component_id)] for changes that crossed a boundary.

    Allowed: paths inside the task's own component(s), paths NO component owns, and generated
    output. Only a path owned by SOMEONE ELSE is a violation.

    Note there is deliberately no separate exemption for tests: a component's tests either live
    inside its own paths (allowed) or in a shared tests/ tree that no component owns (also
    allowed). Adding a test-name exemption would only create a way to write into a neighbour by
    naming the file test_*.py.

    Returns [] when the project has no component map or the task is unassigned — the no-op path."""
    if not components or not owned_ids:
        return []
    mine = set(owned_ids)
    out: list[tuple[str, str]] = []
    for raw in paths:
        p = norm_path(raw)
        if not p or is_generated(p, components):
            continue
        owner = _owner_of(p, components)
        if owner is not None and owner not in mine:
            out.append((p, owner))
    return out


def _owner_of(path: str, components: list[Component]) -> str | None:
    """Longest matching prefix wins. The free function ComponentStore.owner_of delegates to."""
    best_id, best_len = None, -1
    for c in components:
        for pre in c.paths:
            if path_matches(path, pre) and len(norm_path(pre)) > best_len:
                best_id, best_len = c.id, len(norm_path(pre))
    return best_id


def make_component(name: str, **kw) -> Component:
    """Build a Component with a slugged id, reusing the capability map's slug rules."""
    return Component(id=kw.pop("id", None) or slug(name), name=name, **kw)
