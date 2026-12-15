"""Every third-party package Glyph imports must be declared in pyproject.

WHAT THIS CATCHES: an undeclared dependency — one that works on this machine because
something else happened to pull it in, and is missing on a fresh install.

WHAT IT DOES NOT CATCH, and the reason `scripts/fresh-install-check` exists: whether the
declared CONSTRAINTS still resolve to something that works. `mcp>=1.0` was declared correctly
and still broke every fresh install once mcp 2.x shipped with `mcp.server.fastmcp` removed.
Only resolving against the real index can see that, so it cannot live in this suite.
"""
import ast
import sys
import tomllib
from importlib.metadata import packages_distributions
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "backend" / "glyph"

#: Imported behind a capability check and installed on demand, not at boot. `PIL` sits inside
#: `documents/extract.py`'s try/except beside `pytesseract` and raises a plain "no OCR available"
#: when absent — an optional feature, not a hidden requirement.
OPTIONAL = {"playwright", "PIL", "pytesseract"}


def _norm(name: str) -> str:
    return name.lower().replace("_", "-")


def _declared() -> set[str]:
    data = tomllib.loads((ROOT / "backend" / "pyproject.toml").read_text())
    out = set()
    for spec in data["project"]["dependencies"]:
        head = spec.split(";")[0].strip()
        for sep in (">=", "==", "<=", "~=", ">", "<", "["):
            head = head.split(sep)[0]
        out.add(_norm(head.strip()))
    return out


def _top_level_imports() -> set[str]:
    found = set()
    for path in PKG.rglob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.add(node.module.split(".")[0])
    return found


def test_every_imported_package_is_declared():
    mapping = packages_distributions()
    declared = _declared()
    undeclared = {}
    for mod in sorted(_top_level_imports()):
        if mod == "glyph" or mod in sys.stdlib_module_names or mod in OPTIONAL:
            continue
        dists = mapping.get(mod)
        if not dists:
            continue                    # not importable here (a local shim, or an optional extra)
        if not any(_norm(d) in declared for d in dists):
            undeclared[mod] = dists
    assert not undeclared, (
        "imported but not declared in backend/pyproject.toml — these work here only because "
        f"something else pulled them in, and are missing on a fresh install: {undeclared}")


def test_the_mcp_cap_is_still_there():
    """Not a style rule: mcp 2.x removed `mcp.server.fastmcp` (renamed to
    `mcp.server.mcpserver.MCPServer`) and renamed `streamablehttp_client`, so an uncapped `mcp>=1.0`
    resolved a fresh install straight into an ImportError. Verified against a real 2.2.0 install."""
    data = tomllib.loads((ROOT / "backend" / "pyproject.toml").read_text())
    mcp = next(s for s in data["project"]["dependencies"] if s.startswith("mcp"))
    assert "<2" in mcp, f"the upper bound is load-bearing, got {mcp!r}"
