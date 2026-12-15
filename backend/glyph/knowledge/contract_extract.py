"""Deterministic public-interface extraction for a component — the contract a neighbour is allowed
to rely on.

Why not the atlas frontmatter: atlas_summarize.py asks the model to emit `public_interface:` on every
node, and it is model-generated prose. A contract that drifts from the code is WORSE than no
contract, because the agent trusts it and stops reading. So the contract is derived from the source
itself; prose is only the fallback for languages we cannot parse, and then `derived=False` says so
out loud rather than passing a guess off as fact.

No LLM anywhere in this module."""
from __future__ import annotations

import ast
import fnmatch
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .components import Component, norm_path

#: Files that ARE the public surface by language convention. When a component has one that yields
#: symbols, we use only those — that is the whole point of an entry file.
_ENTRY_NAMES = {"__init__.py", "index.ts", "index.tsx", "index.js", "index.jsx", "mod.rs",
                "lib.rs", "main.go"}
_TEST_MARKERS = ("test_", "_test.", ".test.", ".spec.", "/tests/", "/test/", "__tests__")
_MAX_FILE_BYTES = 200_000
#: Beyond this a "contract" is no longer something a model can hold — the split evidence picks it up.
SURFACE_WARN_AT = 40

_TS_EXPORT_RE = re.compile(
    r"^\s*export\s+(?:default\s+)?"
    r"(?:async\s+)?(function\*?|class|const|let|var|interface|type|enum)\s+([A-Za-z_$][\w$]*)",
    re.MULTILINE)
_TS_EXPORT_LIST_RE = re.compile(r"^\s*export\s*\{([^}]*)\}", re.MULTILINE)
_GO_EXPORT_RE = re.compile(
    r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Z]\w*)|^\s*type\s+([A-Z]\w*)|^\s*(?:var|const)\s+([A-Z]\w*)",
    re.MULTILINE)
_RS_EXPORT_RE = re.compile(
    r"^\s*pub(?:\([^)]*\))?\s+(?:async\s+)?(?:fn|struct|enum|trait|type|const|static)\s+(\w+)",
    re.MULTILINE)

_PY_EXT = {".py"}
_TS_EXT = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
_SUPPORTED = _PY_EXT | _TS_EXT | {".go", ".rs"}
#: Sentinel for owned_files(extensions=…) meaning "every file, whatever the language".
ANY_EXT: set[str] = set()


@dataclass
class Contract:
    component_id: str
    symbols: list[str] = field(default_factory=list)
    #: False when the surface came from prose instead of code — the UI and the agent must be told.
    derived: bool = True
    notes: str = ""
    hash: str = ""

    def to_dict(self) -> dict:
        return {"component_id": self.component_id, "symbols": list(self.symbols),
                "derived": self.derived, "notes": self.notes, "hash": self.hash}


def symbol_name(symbol: str) -> str:
    """The bare importable name from a rendered symbol line: 'def save(j) -> bool' → 'save',
    'export const LIMIT' → 'LIMIT', 'def Router.add(self)' → 'Router'. Used to tell a legitimate
    contract use from a reach into a neighbour's internals."""
    s = (symbol or "").split("(")[0].split(" -> ")[0].strip()
    if not s:
        return ""
    return s.split()[-1].split(".")[0]


def symbol_names(contract: "Contract") -> set[str]:
    return {n for n in (symbol_name(s) for s in contract.symbols) if n}


def contract_hash(symbols: list[str]) -> str:
    """Stable over ordering and formatting, so reflowing a file does not read as a contract change."""
    return hashlib.sha1("\n".join(sorted(set(symbols))).encode("utf-8")).hexdigest()


# ---- per-language extraction ---------------------------------------------
def _py_signature(node: ast.FunctionDef | ast.AsyncFunctionDef, prefix: str = "") -> str:
    try:
        args = ast.unparse(node.args)
    except Exception:                      # pragma: no cover - ast.unparse is total in practice
        args = "…"
    ret = ""
    if node.returns is not None:
        try:
            ret = f" -> {ast.unparse(node.returns)}"
        except Exception:                  # pragma: no cover
            ret = ""
    kw = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    return f"{kw}{prefix}{node.name}({args}){ret}"


def _py_symbols(src: str) -> list[str]:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    exported: set[str] | None = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets):
            try:
                value = ast.literal_eval(node.value)
                exported = {str(v) for v in value}
            except (ValueError, SyntaxError):
                exported = None

    out: list[str] = []
    for node in tree.body:
        # Module-level constants are part of the surface — `from x import MAX_THING` is an ordinary,
        # legitimate use. Leaving them out made the graph report false "reaching into internals".
        # UPPER_CASE only: a lowercase module global is state, not an interface. TS gets the same
        # treatment via `export const`.
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            raw = node.targets if isinstance(node, ast.Assign) else [node.target]
            targets = []
            for t in raw:                      # `A, B = 1, 2` is one Assign with a Tuple target
                targets.extend(t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t])
            for t in targets:
                if not isinstance(t, ast.Name) or t.id.startswith("_"):
                    continue
                if exported is not None:
                    if t.id in exported:
                        out.append(t.id)
                elif t.id.isupper() or (t.id.replace("_", "").isupper() and any(c.isalpha() for c in t.id)):
                    out.append(t.id)
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("_") and exported is None:
                continue
            if exported is not None and node.name not in exported:
                continue
            out.append(_py_signature(node))
        elif isinstance(node, ast.ClassDef):
            if node.name.startswith("_") and exported is None:
                continue
            if exported is not None and node.name not in exported:
                continue
            methods = [_py_signature(m, prefix=f"{node.name}.")
                       for m in node.body
                       if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and (not m.name.startswith("_") or m.name == "__init__")]
            out.append(f"class {node.name}")
            out.extend(methods)
    return out


def _ts_symbols(src: str) -> list[str]:
    out = [f"export {kind} {name}" for kind, name in _TS_EXPORT_RE.findall(src)]
    for group in _TS_EXPORT_LIST_RE.findall(src):
        for part in group.split(","):
            name = part.strip().split(" as ")[-1].strip()
            if name and name != "default":
                out.append(f"export {name}")
    return out


def _go_symbols(src: str) -> list[str]:
    return [f"{n}" for match in _GO_EXPORT_RE.findall(src) for n in match if n]


def _rs_symbols(src: str) -> list[str]:
    return [f"pub {n}" for n in _RS_EXPORT_RE.findall(src)]


def symbols_for_file(path: Path) -> list[str] | None:
    """Public symbols in one file. None means: this language has no deterministic extractor here."""
    ext = path.suffix.lower()
    if ext not in _SUPPORTED:
        return None
    try:
        if path.stat().st_size > _MAX_FILE_BYTES:
            return []
        src = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if ext in _PY_EXT:
        return _py_symbols(src)
    if ext in _TS_EXT:
        return _ts_symbols(src)
    if ext == ".go":
        return _go_symbols(src)
    return _rs_symbols(src)


# ---- component surface ----------------------------------------------------
def _is_generated(rel: str, component: Component) -> bool:
    return any(fnmatch.fnmatch(rel, g) or rel.startswith(norm_path(g) + "/")
               for g in component.generated)


def _is_test(rel: str) -> bool:
    lowered = "/" + rel.lower()
    return any(m in lowered for m in _TEST_MARKERS)


def owned_files(root: str | Path, component: Component,
                extensions: set[str] | None = None) -> list[Path]:
    """Every non-test, non-generated source file the component owns, in stable order.

    `extensions` defaults to the languages we can extract contracts from; pass an explicit set (or
    None-as-all via ANY_EXT) when the caller needs to see files this module cannot parse — the
    boundary scanner does, so it can report honestly what it could NOT check."""
    base = Path(root)
    exts = _SUPPORTED if extensions is None else extensions
    found: list[Path] = []
    for pre in component.paths:
        target = base / norm_path(pre)
        if target.is_file():
            candidates = [target]
        elif target.is_dir():
            candidates = sorted(p for p in target.rglob("*") if p.is_file())
        else:
            continue
        for p in candidates:
            rel = p.relative_to(base).as_posix()
            if _is_test(rel) or _is_generated(rel, component):
                continue
            if exts is ANY_EXT or p.suffix.lower() in exts:
                found.append(p)
    return sorted(set(found))


def extract(root: str | Path, component: Component, fallback_notes: str = "") -> Contract:
    """Derive a component's contract from its code. Entry files win when they carry symbols —
    that is what an entry file IS. Falls back to prose (derived=False) only when nothing parses."""
    base = Path(root)
    files = owned_files(base, component)
    entries = [p for p in files if p.name in _ENTRY_NAMES]

    def collect(paths: list[Path]) -> list[str]:
        out: list[str] = []
        for p in paths:
            syms = symbols_for_file(p)
            if syms:
                out.extend(syms)
        return out

    symbols = collect(entries) or collect(files)
    if symbols:
        deduped = sorted(set(symbols))
        return Contract(component_id=component.id, symbols=deduped, derived=True,
                        notes=component.purpose or fallback_notes,
                        hash=contract_hash(deduped))
    # nothing we can parse: say so instead of letting the agent trust a guess
    return Contract(component_id=component.id, symbols=[], derived=False,
                    notes=(component.purpose or fallback_notes or "").strip(),
                    hash=contract_hash([]))
