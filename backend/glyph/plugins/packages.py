"""What a plugin PACKAGE is, and the one place the server finds a package's parts.

A package is `glyph/plugins/<name>/`, where `<name>` is a declared `Plugin.name`. It holds the
declaration (`PLUGIN`, which `builtin.PLUGINS` imports at its index), the capability's own code,
and optionally:

- `routes.py`     — `router: fastapi.APIRouter`
- `settings.py`   — `SECTION: SettingsSection` (the keys it owns in `LLM_SETTINGS`)
- `lifecycle.py`  — `startup(host)` (sync, inside the lifespan where the capability's code ran
                    before) and `async shutdown(host)`; `host` is the `glyph.server` module
- `skills/<skill>/SKILL.md` — built-in skills that belong to this capability

The engine does not use this module: it finds plugins through `builtin.PLUGINS` (contract.declared())
and nothing else. Tool REGISTRATION is not discovered either — `build_registry`/`builtin_tools()`
keep their explicit lists, because `find_tool`'s description lists hidden tools in registry order.

Live instances stay host state: the server owns what it starts. Package code reads it late-bound,
through `host()` — the server module that bound itself here (`bind_host`, at server.py's import) —
so a test's patch of a server global reaches it. A package NEVER imports `glyph.server`: under
`python -m glyph.server` (the desktop app, the README's dev command) the running module is
`__main__`, and that import would load a second server.py whose lifespan never ran — its own
settings, MCP manager and image manager (tests/backend/test_plugin_host_is_injected.py).
"""
from __future__ import annotations

import importlib
import importlib.util
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Awaitable, Callable, Mapping

_HERE = Path(__file__).parent
_HOST: ModuleType | None = None


def bind_host(module: ModuleType) -> None:
    """The server hands itself here as it is imported — the module that is RUNNING, whatever name
    it was loaded under."""
    global _HOST
    _HOST = module


def host() -> ModuleType:
    """The running server, as it bound itself. Never an import of it (see the module docstring)."""
    if _HOST is None:
        raise RuntimeError("no host is bound: glyph.server binds itself with packages.bind_host "
                           "when it is imported")
    return _HOST


def _no_apply(body, settings) -> Any:
    return None


def _no_expose(safe, settings) -> None:
    return None


@dataclass(frozen=True)
class SettingsSection:
    """The `LLM_SETTINGS` keys one package owns. The request body (`server.SettingsBody`) does not
    move: it is the frontend's contract; a section only reads its own fields from it."""
    defaults: Mapping[str, Any]                                  # merged into LLM_SETTINGS' defaults
    load: Callable[[Mapping[str, Any], dict], None]              # (saved rows, LLM_SETTINGS)
    apply: Callable[[Any, dict], Any] = _no_apply                # sync; returns a memo for persist
    persist: Callable[[Any, Any, dict, Any], Awaitable[None]] | None = None   # (db, body, settings, memo)
    expose: Callable[[dict, dict], None] = _no_expose            # GET /api/settings: mask/flag secrets
    #: A side effect that must follow the save — run after every setting of the request is written,
    #: so a failure in it (an MCP reload that raises) can never cost the settings saved after it.
    after_save: Callable[[Any, Any, dict, Any], Awaitable[None]] | None = None   # (db, body, settings, memo)


def discover() -> list[ModuleType]:
    """The packages of the LIVE declarations, in declaration order: each declared plugin whose name
    has a subpackage under glyph/plugins. Imports `glyph.plugins.<name>` only."""
    from glyph.plugins.contract import declared
    out: list[ModuleType] = []
    for p in declared():
        if (_HERE / p.name / "__init__.py").is_file():
            out.append(importlib.import_module(f"glyph.plugins.{p.name}"))
    return out


def _part(pkg: ModuleType, part: str) -> ModuleType | None:
    """The package's `part` submodule, or None when it declares none. One already imported (or
    set on a stand-in package) is used as it is."""
    held = getattr(pkg, part, None)
    if isinstance(held, ModuleType):
        return held
    if getattr(pkg, "__path__", None) is None:
        return None
    name = f"{pkg.__name__}.{part}"
    if importlib.util.find_spec(name) is None:
        return None
    return importlib.import_module(name)


def routers() -> list:
    """Each package's `routes.router`, in discover() order."""
    out = []
    for pkg in discover():
        mod = _part(pkg, "routes")
        if mod is not None:
            out.append(mod.router)
    return out


def sections() -> list[tuple[str, SettingsSection]]:
    """(package name, its SECTION), in discover() order."""
    out: list[tuple[str, SettingsSection]] = []
    for pkg in discover():
        mod = _part(pkg, "settings")
        if mod is not None:
            out.append((pkg.__name__.rsplit(".", 1)[-1], mod.SECTION))
    return out


def setting_defaults(base: Mapping[str, Any] | None = None) -> dict:
    """Every section's defaults, merged. A key two sections declare — or one the host's own
    defaults (`base`) already hold — is an error: two owners of one setting would each load, apply
    and persist it, and the later one would win silently."""
    merged: dict[str, Any] = {}
    owner: dict[str, str] = {k: "the host's own settings" for k in (base or {})}
    for name, section in sections():
        for key, value in section.defaults.items():
            if key in owner:
                raise ValueError(f"setting {key!r} is declared by {owner[key]} and by the "
                                 f"{name!r} plugin package")
            owner[key] = f"the {name!r} plugin package"
            merged[key] = value
    return merged


def lifecycles() -> list[ModuleType]:
    """Each package's `lifecycle` module, in discover() order."""
    out = []
    for pkg in discover():
        mod = _part(pkg, "lifecycle")
        if mod is not None:
            out.append(mod)
    return out


def skill_dirs() -> list[Path]:
    """glyph/plugins/*/skills — a static glob, like the built-in skills' own."""
    return sorted(p for p in _HERE.glob("*/skills") if p.is_dir())
