"""A plugin package works against the server that is RUNNING, never a second copy of it.

Electron and the README's dev command start Glyph with `python -m glyph.server`: the running module
is then `__main__`, not `glyph.server`, and a package that did `from glyph import server` imported a
second server.py — its own LLM_SETTINGS, mcp_manager and app, whose lifespan never
ran (the engine-settings-double-load lesson). So a package uses only the host it is handed
(`glyph.plugins.packages.host()`, bound by server.py itself), and never imports `glyph.server`.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import glyph

GLYPH_DIR = Path(glyph.__file__).parent


def _imports_the_server(path: Path) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import) and any(a.name == "glyph.server" or
                                                a.name.startswith("glyph.server.") for a in node.names):
            found.append(f"{path.name}:{node.lineno} import glyph.server")
        elif isinstance(node, ast.ImportFrom) and not node.level:
            if node.module == "glyph.server" or (node.module or "").startswith("glyph.server."):
                found.append(f"{path.name}:{node.lineno} from glyph.server import …")
            if node.module == "glyph" and any(a.name == "server" for a in node.names):
                found.append(f"{path.name}:{node.lineno} from glyph import server")
        elif isinstance(node, ast.Constant) and node.value == "glyph.server":
            found.append(f"{path.name}:{node.lineno} 'glyph.server' (importlib / sys.modules)")
    return found


def test_no_plugin_code_imports_the_server():
    offenders = {str(p.relative_to(GLYPH_DIR)): hits
                 for p in sorted((GLYPH_DIR / "plugins").rglob("*.py"))
                 if (hits := _imports_the_server(p))}
    assert not offenders, offenders


def _env(tmp: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GLYPH_")}
    env.update(GLYPH_HOME=str(tmp / "home"), GLYPH_DB=str(tmp / "home" / "glyph.db"),
               GLYPH_SEARXNG_AUTOSTART="0", GLYPH_SEARCH_BROWSER_AUTOSTART="0",
               GLYPH_AGENT_BROWSER_AUTOSTART="0", GLYPH_AGENT_BROWSER="local")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(GLYPH_DIR.parent), env.get("PYTHONPATH")]))
    return env


PROBE = textwrap.dedent('''
    import asyncio, importlib.util, sys
    from fastapi.testclient import TestClient

    # server.py loaded under a name that is not `glyph.server` — what `python -m glyph.server` does.
    spec = importlib.util.spec_from_file_location("glyph_server_run_as_main", sys.argv[1])
    main = importlib.util.module_from_spec(spec)
    sys.modules["glyph_server_run_as_main"] = main
    spec.loader.exec_module(main)

    from glyph import model_servers
    from glyph.plugins.godot import provisioning

    class Cfg:
        def __init__(self, name, cwd):
            self.name, self.cwd = name, cwd

    class Manager:
        def __init__(self):
            self.added = []
        def status(self):
            return []
        async def remove_named(self, names):
            return [], []
        async def add_new_servers(self, configs):
            self.added += [c.name for c in configs]
            return [c.name for c in configs]

    with TestClient(main.app) as c:
        r = c.get("/api/images/status")
        assert r.status_code == 200, (r.status_code, r.text[-300:])
        assert "enabled" in r.json(), r.json()
        assert model_servers._settings_source() is main.LLM_SETTINGS
        # Fennara provisioning acts on the LIVE manager and settings.
        live = Manager()
        main.mcp_manager = live
        async def configs(pid):
            return [Cfg("fennara:p1", "/tmp")]
        provisioning._provisioned_mcp_configs_for = configs
        asyncio.run(provisioning._ensure_provisioned("p1"))
        assert live.added == ["fennara:p1"], live.added
    assert "glyph.server" not in sys.modules, "a second server.py was imported"
    print("PROBE-OK")
''')


def test_a_server_run_under_another_module_name_is_the_one_its_packages_use(tmp_path):
    (tmp_path / "home").mkdir()
    out = subprocess.run([sys.executable, "-c", PROBE, str(GLYPH_DIR / "server.py")], env=_env(tmp_path),
                         capture_output=True, text=True, timeout=180)
    assert "PROBE-OK" in out.stdout, (out.stdout[-2000:], out.stderr[-3000:])
    assert "MCP provisioning skipped" not in out.stdout, out.stdout[-2000:]


def test_server_py_aliases_itself_when_run_as_main():
    """Defence in depth: under `-m`, anything that still imports `glyph.server` gets the running one."""
    src = (GLYPH_DIR / "server.py").read_text(encoding="utf-8")
    alias = 'if __name__ == "__main__":\n    sys.modules.setdefault("glyph.server", sys.modules[__name__])'
    assert alias in src
    assert src.index(alias) < src.index("from glyph.plugins import packages")
