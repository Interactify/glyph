"""The REAL dependency graph — recovered from imports in the source, not from anything a model wrote.

Three findings, in ascending order of value:
  cycle                  — the actual import graph loops
  undeclared-dependency  — X imports from Y, but Y is not in X's declared depends_on
  internal-access        — X imports a name from Y that is NOT in Y's public contract. Y may be
                           perfectly well declared; this is the reach-into-internals that the whole
                           boundary layer exists to prevent, and nothing else detects it.

Deterministic per language. Python (absolute + relative) and TS/JS (relative specifiers) are scanned;
anything else is reported as UNCHECKED rather than guessed at — see `scan_report`."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from glyph.knowledge.components import Component, effective_deps, norm_path
from glyph.knowledge.contract_extract import ANY_EXT, extract, owned_files, symbol_names
from glyph.knowledge.improve import Finding

_PY_EXT = {".py"}
_TS_EXT = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
_TS_RESOLVE_SUFFIXES = [".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
                        "/index.ts", "/index.tsx", "/index.js", "/index.jsx"]
_UNCHECKED_EXT = {".go", ".rs", ".java", ".kt", ".swift", ".cs", ".rb", ".php", ".c", ".cpp",
                  ".h", ".hpp", ".vue", ".svelte", ".gd"}

_TS_IMPORT_RE = re.compile(
    r"""^\s*import\s+(?:(?P<names>[^'"]+?)\s+from\s+)?['"](?P<spec>[^'"]+)['"]"""
    r"""|^\s*(?:const|let|var)\s+(?P<rnames>[^=]+?)\s*=\s*require\(\s*['"](?P<rspec>[^'"]+)['"]""",
    re.MULTILINE)


@dataclass
class Edge:
    src: str                       # component id
    dst: str                       # component id
    file: str                      # repo-relative path of the importing file
    line: int | None
    names: list[str] = field(default_factory=list)   # imported symbol names, when knowable


# ---- resolution ----------------------------------------------------------
def _py_index(root: Path) -> dict[str, list[Path]]:
    """Map a dotted-module SUFFIX to the files that could satisfy it, so imports resolve without
    knowing where the source root is (backend/glyph/x.py satisfies `import glyph.x`)."""
    index: dict[str, list[Path]] = {}
    for p in root.rglob("*.py"):
        if any(part in {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}
               for part in p.parts):
            continue
        rel = p.relative_to(root)
        parts = list(rel.parts)
        if parts[-1] == "__init__.py":
            parts = parts[:-1]
        else:
            parts[-1] = parts[-1][:-3]
        if not parts:
            continue
        for i in range(len(parts)):
            index.setdefault(".".join(parts[i:]), []).append(p)
    return index


def _resolve_py(module: str, index: dict[str, list[Path]]) -> Path | None:
    """Exactly one candidate resolves; ambiguity is skipped rather than guessed."""
    hits = index.get(module) or []
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        return None
    # `from a.b import thing` where `thing` is a module, not a symbol
    head = module.rsplit(".", 1)[0] if "." in module else ""
    hits = index.get(head) or [] if head else []
    return hits[0] if len(hits) == 1 else None


def _resolve_ts(spec: str, source: Path, root: Path) -> Path | None:
    if not spec.startswith("."):
        return None                              # bare specifier = npm package, not our code
    base = (source.parent / spec).resolve()
    for suffix in [""] + _TS_RESOLVE_SUFFIXES:
        cand = Path(str(base) + suffix)
        if cand.is_file():
            try:
                cand.relative_to(root.resolve())
            except ValueError:
                return None
            return cand
    return None


# ---- per-file import extraction ------------------------------------------
def _py_imports(src: str, source: Path, root: Path,
                index: dict[str, list[Path]]) -> list[tuple[Path, int, list[str]]]:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    out: list[tuple[Path, int, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = _resolve_py(alias.name, index)
                if target:
                    out.append((target, node.lineno, []))
        elif isinstance(node, ast.ImportFrom):
            names = [a.name for a in node.names]
            if node.level:                        # relative: walk up from this file's package
                pkg = source.parent
                for _ in range(node.level - 1):
                    pkg = pkg.parent
                target_base = pkg / Path(*(node.module or "").split(".")) if node.module else pkg
                for cand in (Path(str(target_base) + ".py"), target_base / "__init__.py"):
                    if cand.is_file():
                        out.append((cand, node.lineno, names))
                        break
                else:
                    for nm in names:              # `from . import sibling`
                        for cand in (target_base / f"{nm}.py", target_base / nm / "__init__.py"):
                            if cand.is_file():
                                out.append((cand, node.lineno, []))
                                break
            elif node.module:
                target = _resolve_py(node.module, index)
                if target:
                    out.append((target, node.lineno, names))
    return out


def _ts_imports(src: str, source: Path, root: Path) -> list[tuple[Path, int, list[str]]]:
    out: list[tuple[Path, int, list[str]]] = []
    for m in _TS_IMPORT_RE.finditer(src):
        spec = m.group("spec") or m.group("rspec")
        raw = m.group("names") or m.group("rnames") or ""
        if not spec:
            continue
        target = _resolve_ts(spec, source, root)
        if not target:
            continue
        names = [n.strip().split(" as ")[0].strip()
                 for n in re.sub(r"[{}]", "", raw).split(",") if n.strip()]
        # TypeScript inline type imports: `import { CombatSystem, type AttackResult }`. Without
        # stripping the modifier the name reads as "type AttackResult" and never matches the
        # contract, which reported a false "reaching into internals" on perfectly ordinary code.
        names = [n[5:].strip() if n.startswith("type ") else n for n in names]
        names = [n for n in names if n and n != "*" and not n.startswith("*")]
        line = src.count("\n", 0, m.start()) + 1
        out.append((target, line, names))
    return out


# ---- graph ---------------------------------------------------------------
def scan_imports(root: str | Path, components: list[Component]) -> list[Edge]:
    """Every import that crosses a component boundary."""
    base = Path(root)
    index = _py_index(base)
    owners: list[tuple[str, str]] = [(norm_path(pre), c.id) for c in components for pre in c.paths]
    owners.sort(key=lambda t: len(t[0]), reverse=True)      # longest prefix first

    def owner_of(p: Path) -> str | None:
        try:
            rel = p.resolve().relative_to(base.resolve()).as_posix()
        except (ValueError, OSError):
            return None
        for pre, cid in owners:
            if rel == pre or rel.startswith(pre + "/"):
                return cid
        return None

    edges: list[Edge] = []
    for comp in components:
        for src_file in owned_files(base, comp):
            ext = src_file.suffix.lower()
            try:
                text = src_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if ext in _PY_EXT:
                found = _py_imports(text, src_file, base, index)
            elif ext in _TS_EXT:
                found = _ts_imports(text, src_file, base)
            else:
                continue
            rel_src = src_file.relative_to(base).as_posix()
            for target, line, names in found:
                dst = owner_of(target)
                if dst and dst != comp.id:
                    edges.append(Edge(src=comp.id, dst=dst, file=rel_src, line=line, names=names))
    return edges


def scan_report(root: str | Path, components: list[Component]) -> dict:
    """What we could and could not check — so 'no findings' is never mistaken for 'no violations'."""
    base = Path(root)
    checked, unchecked = 0, 0
    langs: set[str] = set()
    for comp in components:
        for p in owned_files(base, comp, extensions=ANY_EXT):
            ext = p.suffix.lower()
            if ext in _PY_EXT or ext in _TS_EXT:
                checked += 1
            elif ext in _UNCHECKED_EXT:
                unchecked += 1
                langs.add(ext)
    return {"checked_files": checked, "unchecked_files": unchecked,
            "unchecked_languages": sorted(langs)}


def _import_cycles(edges: list[Edge]) -> list[list[str]]:
    adj: dict[str, set[str]] = {}
    for e in edges:
        adj.setdefault(e.src, set()).add(e.dst)
    colour: dict[str, int] = {}
    found: list[list[str]] = []

    def walk(cid: str, stack: list[str]) -> None:
        colour[cid] = 1
        stack.append(cid)
        for dep in sorted(adj.get(cid, ())):
            if colour.get(dep, 0) == 1:
                found.append(stack[stack.index(dep):] + [dep])
            elif colour.get(dep, 0) == 0:
                walk(dep, stack)
        stack.pop()
        colour[cid] = 2

    for cid in sorted(adj):
        if colour.get(cid, 0) == 0:
            walk(cid, [])
    return found


def analyse(root: str | Path, components: list[Component]) -> list[Finding]:
    """Deterministic boundary findings. Returns [] when the project has no component map, which is
    what keeps this a no-op for every existing project."""
    if not components:
        return []
    base = Path(root)
    by_id = {c.id: c for c in components}
    edges = scan_imports(base, components)
    contracts = {c.id: extract(base, c) for c in components}
    allowed = {c.id: set(effective_deps(c, components)) for c in components}

    out: list[Finding] = []
    seen: set[tuple] = set()
    for e in edges:
        key = ("undeclared", e.src, e.dst, e.file)
        if e.dst not in allowed.get(e.src, set()):
            if key not in seen:
                seen.add(key)
                out.append(Finding(
                    category="architecture", tool="component-graph",
                    rule_id="undeclared-dependency", file=e.file, line=e.line,
                    message=(f"'{e.src}' imports from '{e.dst}', which is not in its declared "
                             f"depends_on. Declare the dependency, or move the code."),
                    severity="med"))
            continue
        contract = contracts.get(e.dst)
        if contract is None or not contract.derived:
            continue                    # no machine-readable surface → we cannot judge; stay silent
        public = symbol_names(contract)
        private = [n for n in e.names if n and n not in public]
        if private:
            ikey = ("internal", e.src, e.dst, e.file, tuple(sorted(private)))
            if ikey not in seen:
                seen.add(ikey)
                out.append(Finding(
                    category="architecture", tool="component-graph",
                    rule_id="internal-access", file=e.file, line=e.line,
                    message=(f"'{e.src}' uses {', '.join(sorted(private))} from '{e.dst}', which is "
                             f"not part of '{e.dst}'s public contract. Either export it deliberately "
                             f"or stop depending on it."),
                    severity="med"))

    for cycle in _import_cycles(edges):
        first = next((e for e in edges if e.src == cycle[0] and e.dst == cycle[1]), None)
        out.append(Finding(
            category="architecture", tool="component-graph", rule_id="cycle",
            file=first.file if first else (by_id[cycle[0]].paths or [""])[0],
            line=first.line if first else None,
            message="import cycle between components: " + " → ".join(cycle),
            severity="high"))
    return out
