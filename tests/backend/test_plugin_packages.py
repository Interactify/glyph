"""What a plugin package is, how the server finds its parts, and the pins that prove moving a
capability's code into one changed nothing.

A package is `glyph/plugins/<name>/` for a declared plugin `<name>` (glyph/plugins/packages.py).
The pins in tests/backend/plugin_pins/ were captured from the branch's base BEFORE any code moved:
the registry order (find_tool's description lists hidden tools in it), every route in order, the
settings defaults, and the built-in skills in order. A move that reorders or drops any of them fails
here, whatever else still passes.
"""
from __future__ import annotations

import ast
import hashlib
import importlib
import json
import os
import pkgutil
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import glyph
import glyph.plugins
from glyph.plugins import builtin, packages
from glyph.plugins.packages import SettingsSection

PINS = Path(__file__).parent / "plugin_pins"
GLYPH_DIR = Path(glyph.__file__).parent
PLUGINS_DIR = GLYPH_DIR / "plugins"
REPO = GLYPH_DIR.parent.parent

#: Every import of a plugin package from outside it, (file relative to backend/glyph, the module
#: imported) -> why the kernel reaches into the package there. EQUAL, not a subset: a seam that
#: disappears fails too, so this list cannot go stale. `glyph/plugins/builtin.py` importing a
#: package's `PLUGIN` is allowed by rule (the declaration's index), not listed.
SEAMS: dict[tuple[str, str], str] = {
    # -- godot (Task 2) --
    ("builtin/__init__.py", "glyph.plugins.godot.tool"):
        "builtin_tools() registers GodotTool second, at its old index (registry order is pinned)",
    ("devenv/plan.py", "glyph.plugins.godot.tool"):
        "a Godot project's dev environment IS its editor: the plan needs the Godot binary",
    ("devenv/ready.py", "glyph.plugins.godot.fennara"):
        "readiness of a Godot dev environment is Fennara's daemon being bound and connected",
    ("mcp/adapter.py", "glyph.plugins.godot.fennara"):
        "the MCP adapter reads a Fennara server's binding problem and daemon-down text inline",
    ("mcp/adapter.py", "glyph.plugins.godot.fennara_journal"):
        "the MCP adapter journals each Fennara call",
    ("agent/loop.py", "glyph.plugins.godot.provision"):
        "the loop's change/verify accounting asks which MCP calls write to or verify the project",
    ("plugins/facts.py", "glyph.plugins.godot.provision"):
        "RunFacts.fennara_installed: whether the Fennara launcher exists",
    # -- godot host glue (Task 3) --
    ("server.py", "glyph.plugins.godot.editor"):
        "the host opens/restarts the Godot editor for build_registry, the MCP adapter, the preview "
        "and the dev-env start — called through the module attribute",
    ("server.py", "glyph.plugins.godot.provisioning"):
        "the host provisions Fennara servers at boot, on reload, per run (the engine's hook) and "
        "releases them on project delete — called through the module attribute",
    # -- images (Task 4) --
    ("server.py", "glyph.plugins.images.tool"):
        "build_registry registers ImageTool when images are on and a model server may offer an image model",
    # -- video --
    ("server.py", "glyph.plugins.video.tool"):
        "build_registry registers VideoTool next to the image tool when video is switched on",
    # -- computer use --
    ("mcp/adapter.py", "glyph.plugins.computer.driver"):
        "the generic MCP gateway refuses a Cua Driver server, however it was configured (D1)",
    ("plugins/facts.py", "glyph.plugins.computer.driver"):
        "RunFacts.computer_ready: whether the Cua Driver binary is installed",
    ("plugins/facts.py", "glyph.plugins.computer.evidence"):
        "RunFacts.native_mac_app / asks_computer: the computer plugin's evidence",
    ("server.py", "glyph.plugins.computer.driver"):
        "build_registry registers the computer tool only when Cua Driver is installed",
    ("server.py", "glyph.plugins.computer.tool"):
        "build_registry registers ComputerTool with the host's controller",
}


# ---- the live values the pins hold ---------------------------------------------------------------

def live_registry(mp, *, image: bool = False) -> list[str]:
    """`build_registry(None, None).names()` with no MCP manager; `image` switches image generation
    on (registered while no server is known to lack an image model), so its place is pinned too."""
    from glyph import server
    mp.setattr(server, "mcp_manager", None)
    if image:
        mp.setitem(server.LLM_SETTINGS, "image_gen_enabled", True)
    return server.build_registry(None, None).names()


def live_routes() -> list:
    from glyph import server
    return [[r.path, sorted(r.methods or ()), r.endpoint.__name__]
            for r in server.app.routes if isinstance(r, APIRoute)]


def live_skills() -> list:
    from glyph.builtin import builtin_skills
    return [[s.name, hashlib.sha256(s.body.encode("utf-8")).hexdigest()] for s in builtin_skills()]


def _clean_env(tmp: Path) -> dict:
    """A subprocess environment that can never reach ~/.glyph, and whose settings defaults do not
    depend on where the test happens to run (the workspace default is GLYPH_HOME-relative)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GLYPH_")}
    env.update(GLYPH_HOME=str(tmp / "home"), GLYPH_DB=str(tmp / "home" / "glyph.db"),
               GLYPH_WORKSPACE="<workspace>")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(GLYPH_DIR.parent), env.get("PYTHONPATH")]))
    return env


def live_settings(tmp: Path) -> dict:
    code = ("import json, glyph.server as s; "
            "print(json.dumps(s.LLM_SETTINGS, sort_keys=True, default=str))")
    out = subprocess.run([sys.executable, "-c", code], env=_clean_env(tmp), capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def _pin(name: str):
    return json.loads((PINS / name).read_text(encoding="utf-8"))


# ---- the pins ------------------------------------------------------------------------------------

def test_the_registry_order_is_pinned(monkeypatch):
    assert live_registry(monkeypatch) == _pin("registry_order.json")["plain"]


def test_the_image_tools_place_in_the_registry_is_pinned(monkeypatch):
    names = live_registry(monkeypatch, image=True)
    assert "image" in names
    assert names == _pin("registry_order.json")["image_on"]


def test_the_routes_are_pinned():
    assert live_routes() == _pin("routes.json")


def test_the_settings_defaults_are_pinned(tmp_path):
    assert live_settings(tmp_path) == _pin("settings_defaults.json")


def test_the_builtin_skills_are_pinned():
    assert live_skills() == _pin("builtin_skills.json")


# ---- what a package is ---------------------------------------------------------------------------

def _package_dirs() -> list[Path]:
    return sorted(p for p in PLUGINS_DIR.iterdir() if (p / "__init__.py").is_file())


def test_every_package_is_a_declared_plugin():
    by_name = {p.name: p for p in builtin.PLUGINS}
    for d in _package_dirs():
        assert d.name in by_name, f"glyph/plugins/{d.name}/ is not a declared plugin"
        pkg = importlib.import_module(f"glyph.plugins.{d.name}")
        assert by_name[d.name] is pkg.PLUGIN, f"builtin.PLUGINS does not hold {d.name}'s own PLUGIN"


def test_discover_finds_the_packages_in_declaration_order():
    names = [m.__name__.rsplit(".", 1)[-1] for m in packages.discover()]
    order = [p.name for p in builtin.PLUGINS]
    assert names == [n for n in order if (PLUGINS_DIR / n / "__init__.py").is_file()]


def test_every_plugins_module_imports_on_its_own(tmp_path):
    """In-process, every module is already loaded, so a circular import cannot show; a fresh
    interpreter per module can."""
    mods = [m.name for m in pkgutil.walk_packages(glyph.plugins.__path__, "glyph.plugins.")]
    assert "glyph.plugins.packages" in mods
    env = _clean_env(tmp_path)
    procs = {m: subprocess.Popen([sys.executable, "-c", f"import {m}"], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for m in mods}
    failed = {}
    for m, p in procs.items():
        _out, err = p.communicate(timeout=120)
        if p.returncode != 0:
            failed[m] = err.strip().splitlines()[-1:] or [f"exit {p.returncode}"]
    assert not failed, failed


def _module_of(path: Path) -> str:
    rel = path.relative_to(GLYPH_DIR.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _is_module(dotted: str) -> bool:
    base = GLYPH_DIR.parent.joinpath(*dotted.split("."))
    return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()


def _imports(path: Path):
    """(module imported, names imported from it) for every import in `path`, function-level too.
    `from glyph.plugins.godot import editor` counts as importing the MODULE
    `glyph.plugins.godot.editor`; `from glyph.plugins.godot import PLUGIN` as importing
    `glyph.plugins.godot`, with the names it took."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    here = _module_of(path)
    pkg = here if path.name == "__init__.py" else here.rpartition(".")[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield a.name, ()
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg.split(".")
                base = base[: len(base) - (node.level - 1)]
                mod = ".".join(base + ([node.module] if node.module else []))
            else:
                mod = node.module or ""
            names = tuple(a.name for a in node.names)
            plain = tuple(n for n in names if not _is_module(f"{mod}.{n}"))
            for n in names:
                if n not in plain:
                    yield f"{mod}.{n}", ()
            if plain:
                yield mod, plain


def kernel_seams() -> set[tuple[str, str]]:
    pkgs = {d.name for d in _package_dirs()}
    found: set[tuple[str, str]] = set()
    for path in sorted(GLYPH_DIR.rglob("*.py")):
        rel = path.relative_to(GLYPH_DIR)
        if rel.parts[0] == "plugins" and len(rel.parts) > 2 and rel.parts[1] in pkgs:
            continue                                   # inside a package: its own code
        for mod, names in _imports(path):
            parts = mod.split(".")
            if parts[:2] != ["glyph", "plugins"] or len(parts) < 3 or parts[2] not in pkgs:
                continue
            if rel.as_posix() == "plugins/builtin.py" and len(parts) == 3 and names == ("PLUGIN",):
                continue                               # the declaration, at its index: by rule
            found.add((rel.as_posix(), mod))
    return found


def test_kernel_imports_of_plugin_packages_are_the_listed_seams():
    assert kernel_seams() == set(SEAMS)


def _ruff() -> str | None:
    beside = Path(sys.executable).parent / "ruff"
    return str(beside) if beside.is_file() else shutil.which("ruff")


def test_moved_host_code_has_no_unbound_names():
    """Code moved out of server.py that still names a server global unqualified raises NameError
    only on the rare production path that reaches it (an editor restart). ruff sees it statically.
    Never skipped: a guard that skips when its tool is missing is a false green."""
    ruff = _ruff()
    assert ruff, "ruff is not installed (backend/pyproject.toml dev extras declare it)"
    targets = [str(d) for d in _package_dirs()]
    if not targets:
        out = subprocess.run([ruff, "--version"], capture_output=True, text=True)
        assert out.returncode == 0, out.stderr
        return
    out = subprocess.run([ruff, "check", "--no-cache", "--select", "F821", "--output-format",
                          "concise", *targets], capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr


# ---- a package's parts reach the server ----------------------------------------------------------

def _stand_in(**parts) -> types.ModuleType:
    mod = types.ModuleType("glyph.plugins.probe")
    for name, part in parts.items():
        setattr(mod, name, part)
    return mod


def _probe_section(calls: list, writes: list) -> SettingsSection:
    def load(saved, s):
        if "llm_probe_x" in saved:
            s["probe_x"] = saved["llm_probe_x"]

    def apply(body, s):
        calls.append(("apply", list(writes)))
        before = s.get("probe_x")
        s["probe_x"] = f"secret-{body.max_steps}"
        return before

    async def persist(db, body, s, memo):
        calls.append(("persist", memo))
        await db.set_setting("llm_probe_x", s["probe_x"])

    def expose(safe, s):
        safe["probe_x_set"] = bool(s.get("probe_x"))
        safe["probe_x"] = "••••" if s.get("probe_x") else ""

    return SettingsSection(defaults={"probe_x": ""}, load=load, apply=apply, persist=persist,
                           expose=expose)


def test_a_package_section_loads_applies_persists_and_exposes(monkeypatch, tmp_path):
    from glyph import server
    from glyph.persistence.db import Database

    calls: list = []
    writes: list = []                  # every setting key written to the database, in order
    section = _probe_section(calls, writes)
    settings_mod = types.ModuleType("glyph.plugins.probe.settings")
    settings_mod.SECTION = section
    monkeypatch.setattr(packages, "discover", lambda: [_stand_in(settings=settings_mod)])
    # What server.py does to its settings literal at import, for the stand-in's keys.
    for k, v in packages.setting_defaults(server.LLM_SETTINGS).items():
        monkeypatch.setitem(server.LLM_SETTINGS, k, v)
    monkeypatch.setitem(server.LLM_SETTINGS, "max_steps", server.LLM_SETTINGS["max_steps"])
    real_set = Database.set_setting

    async def set_setting(self, key, value):
        writes.append(key)
        return await real_set(self, key, value)
    monkeypatch.setattr(Database, "set_setting", set_setting)
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))

    with TestClient(server.app) as c:
        got = c.get("/api/settings").json()
        assert (got["probe_x"], got["probe_x_set"]) == ("", False)       # the default, shown
        body = dict(got, max_steps=3)
        writes.clear()                               # what boot itself wrote is not the PUT's
        assert c.put("/api/settings", json=body).json()["ok"] is True
        assert calls[0] == ("apply", [])            # applied before the first setting was written
        assert calls[1] == ("persist", "")           # the memo apply returned
        assert server.LLM_SETTINGS["probe_x"] == "secret-3"
        got = c.get("/api/settings").json()
        assert (got["probe_x"], got["probe_x_set"]) == ("••••", True)    # exposed masked
    server.LLM_SETTINGS["probe_x"] = ""                                   # as a restart would
    with TestClient(server.app) as c:                                    # same database: load runs
        assert server.LLM_SETTINGS["probe_x"] == "secret-3"
        assert c.get("/api/settings").json()["probe_x"] == "••••"


def test_every_package_default_is_in_the_hosts_settings():
    from glyph import server
    for k, v in packages.setting_defaults().items():
        assert k in server.LLM_SETTINGS


def test_a_setting_declared_twice_is_an_error(monkeypatch):
    def sec(**defaults):
        return SettingsSection(defaults=defaults, load=lambda saved, s: None)

    monkeypatch.setattr(packages, "sections",
                        lambda: [("a", sec(godot_backend="both")), ("b", sec(godot_backend="cli"))])
    with pytest.raises(ValueError, match="godot_backend"):
        packages.setting_defaults()
    monkeypatch.setattr(packages, "sections", lambda: [("a", sec(model="x"))])
    with pytest.raises(ValueError, match="model"):
        packages.setting_defaults({"model": "qwen"})


def test_a_package_lifecycle_runs_once_each_way(monkeypatch):
    from glyph import server
    seen: list = []
    life = types.ModuleType("glyph.plugins.probe.lifecycle")

    def startup(host):
        seen.append(("startup", host))

    async def shutdown(host):
        seen.append(("shutdown", host))
    life.startup, life.shutdown = startup, shutdown
    monkeypatch.setattr(packages, "discover", lambda: [_stand_in(lifecycle=life)])
    with TestClient(server.app) as c:
        assert len(seen) == 1 and seen[0][0] == "startup"
        host = seen[0][1]
        # The host the server INJECTED (packages.bind_host) — the module whose app is running — not
        # whatever `glyph.server` resolves to: under `python -m glyph.server` those differ.
        assert host is packages.host()
        assert host.app is c.app
    assert seen == [("startup", host), ("shutdown", host)]


def test_a_package_router_is_included(monkeypatch):
    from fastapi import APIRouter
    r = APIRouter()
    routes = types.ModuleType("glyph.plugins.probe.routes")
    routes.router = r
    monkeypatch.setattr(packages, "discover", lambda: [_stand_in(routes=routes)])
    assert packages.routers() == [r]


def test_package_skills_sort_with_the_builtin_ones(monkeypatch, tmp_path):
    from glyph.builtin import _SKILLS_DIR, builtin_skills
    folders = sorted(p.parent.name for d in (_SKILLS_DIR, *packages.skill_dirs())
                     for p in d.glob("*/SKILL.md"))
    before = [s.name for s in builtin_skills()]
    legal, media = (before[folders.index(f)] for f in ("legal-guidance", "media"))
    (tmp_path / "m-probe").mkdir()
    (tmp_path / "m-probe" / "SKILL.md").write_text("---\nname: m-probe\ndescription: d\n---\nbody\n")
    monkeypatch.setattr(packages, "skill_dirs", lambda: [tmp_path])
    names = [s.name for s in builtin_skills()]
    i = names.index("m-probe")
    assert names[i - 1: i + 2] == [legal, "m-probe", media]
