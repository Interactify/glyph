"""Derive a project's Fennara servers from the project's own files.

Fennara binds one process to one project and offers no per-tool override, so "which project"
is a provisioning decision, not something the model can pick per call. That makes this the
same discipline `devenv/plan.py` already follows: a `project.godot` that is there produces a
server; nothing else does. Absent launcher, absent project file, absent root — all yield
nothing, never a half-configured server that would sit in the panel failing forever.

These configs are DERIVED on every startup and never written into `LLM_SETTINGS["mcp_servers"]`.
A project whose root moves therefore cannot leave a stale entry behind.
"""
from __future__ import annotations

import hashlib

import json
import os
import shutil
import sys
from pathlib import Path

from glyph.mcp.config import McpServerConfig

# The six a Godot build loop reaches for constantly, pinned as native tools so a small model
# does not have to go through mcp_search first. The other eight stay behind the gateway.
#: The tools a Godot run reaches for constantly, surfaced as first-class tools rather than through
#: the `mcp_search` -> `mcp_call` gateway. `runtime_session`/`runtime_script` were added after
#: measuring a real 33-task plan: 19 of its tasks are gated on running the game and observing it,
#: against 5 on `screenshot_scene`, so the single most common verification in the plan was the one
#: costing an extra hop. Everything unpinned is still reachable through the gateway; pinning is
#: about what the model should not have to go looking for.
DEFAULT_PINNED = [
    "script_diagnostics", "get_scene_tree", "screenshot_scene",
    "write_or_update_file", "validate_scene", "run_scene_edit_script",
    "runtime_session", "runtime_script",
]

# The provisioned tools that CHANGE the project on disk, as opposed to reading or rendering it.
# The agent loop needs this to see that work went through MCP at all: `world_version` only ever
# advanced for the `files` and `shell` tools, so in a Fennara project — where `files` is REFUSED for
# .gd/.tscn/project.godot precisely so writes go through the editor — a run could do a session of
# real work and still be halted as "no progress". `project_settings` both reads and writes and is
# counted as a write: over-counting a read costs a little of the guard's sensitivity, under-counting
# a write costs a halted run that was getting somewhere.
MUTATING_TOOLS = frozenset({
    "write_or_update_file", "run_scene_edit_script", "project_settings", "run_asset_import_script",
})


def writes_to_project(tool: str) -> bool:
    """Does this MCP tool change the project on disk? Answerable only for servers Glyph itself
    provisions — it knows Fennara's surface because it wrote the server's config. A user-added MCP
    server that writes files is invisible here and its progress will not decay a failure count.
    That is the honest limit of naming; the alternative — treating every successful MCP call as
    progress — would let a read-only poll defeat the no-progress guard entirely."""
    return tool in MUTATING_TOOLS


CALL_TIMEOUT = 300.0  # Fennara's own recommendation; runtime_session builds before it launches


def fennara_launcher() -> str | None:
    """The stable launcher shim, or None. Mirrors `glyph.plugins.godot.tool.default_binary`.

    Never returns a path under `versions/<v>/` — Fennara's docs are explicit that pointing at
    the versioned runtime breaks across updates; only `bin/` survives them.
    """
    env = os.environ.get("GLYPH_FENNARA")
    if env and Path(env).exists():
        return env
    if sys.platform == "darwin":
        mac = Path.home() / "Library" / "Application Support" / "Fennara" / "bin" / "fennara-mcp"
        if mac.exists():
            return str(mac)
    elif sys.platform == "win32":
        win = Path(os.environ.get("LOCALAPPDATA", "")) / "Fennara" / "bin" / "fennara-mcp.exe"
        if win.exists():
            return str(win)
    else:
        lin = Path.home() / ".local" / "share" / "fennara" / "bin" / "fennara-mcp"
        if lin.exists():
            return str(lin)
    return shutil.which("fennara-mcp")


def _fennara_app_dir() -> Path:
    """Where Fennara's own app-level files (`current.json`, its update log) live — derived with
    the SAME per-platform rule as `fennara_launcher()`'s default, so the two can never disagree
    about where Fennara lives. Deliberately ignores `GLYPH_FENNARA`: that override only ever
    names a launcher BINARY for testing, and says nothing about where the app's install state
    lives, so folding it in here would let a test launcher path get read as an app dir."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Fennara"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", "")) / "Fennara"
    return Path.home() / ".local" / "share" / "fennara"


def _normalize_fennara_version(raw: str | None) -> str | None:
    """The ONE place a Fennara version string is cleaned up before two of them are ever compared
    — whitespace and a leading "v" stripped, on every path, from both sides. `current.json`'s own
    `release_tag` uses the "v0.4.2" form, and nothing stops a project's `VERSION` file from using
    it too, so comparing without this shared step risked warning about drift between two files
    that actually agree on the version, over a formatting difference alone. None in, None out —
    callers pass whatever a bare read produced, never coerce "missing" into a string first."""
    if not raw:
        return None
    text = str(raw).strip()
    if text.startswith("v") or text.startswith("V"):
        text = text[1:]
    return text or None


def installed_fennara_version() -> str | None:
    """The version Fennara itself is running right now, read from `current.json` in its app dir
    — the same file `fennara doctor` reads. None on anything but a clean read (file missing,
    unreadable, not JSON, no version in it): a drift check that can't compare must say nothing,
    never guess or raise.
    """
    try:
        data = json.loads((_fennara_app_dir() / "current.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return _normalize_fennara_version(data.get("version") or data.get("release_tag"))


def project_fennara_version(root: str) -> str | None:
    """The Fennara addon version bundled in THIS project, from `addons/fennara/VERSION`. None if
    the file is missing, unreadable, empty, or not valid text (`read_text()` raises
    `UnicodeDecodeError` — a `ValueError`, not an `OSError` — for a file that isn't valid text in
    the platform encoding; a drift check must swallow that the same as a missing file, not let it
    escape `preflight_message` as an exception).

    Reads `VERSION` rather than the adjacent `release.json`: a bare version string has no schema
    to drift when a future Fennara release changes what it writes into the addon, so it stays the
    more stable of the two to parse from the outside.
    """
    try:
        text = (Path(root) / "addons" / "fennara" / "VERSION").read_text()
    except (OSError, ValueError):
        return None
    return _normalize_fennara_version(text)


def project_tag(project_id: str) -> str:
    """Eight characters that identify a project and do not collide.

    The first eight characters of the id were used here, which is a prefix, not an identity: every
    GitHub-repo project's id is `github__<slug>` (`github/dispatch.py`), so EVERY one of them
    collapsed to the same tag. Measured: `server_name('github__me__alpha')` and
    `server_name('github__me__beta')` were both `fennara:github__`. The consequence was silent and
    bad — whichever repo was provisioned first owned the name, `add_new_servers` skipped the second
    as already present, and `in_scope` then hid the first one's connection from the second's runs,
    so the second Godot repo simply had no Fennara at all.

    A digest of the WHOLE id keeps the eight characters (the tool-name budget is why the tag is
    short: a pinned tool is `<server>__<tool>` against a 64-char limit) while making the tag depend
    on every character of the id. Not a security boundary — sha1 is chosen for being short and
    stable, and a collision here costs one shared server name, exactly today's bug."""
    return hashlib.sha1(project_id.encode("utf-8")).hexdigest()[:8]


#: Every tool a Fennara server exposes (0.4.x). Any of them can be pinned from the panel, not only the
#: defaults, so the name budget is sized for the longest.
FENNARA_TOOLS = frozenset({
    "fennara_status", "write_or_update_file", "run_scene_edit_script", "run_asset_import_script",
    "get_scene_tree", "script_diagnostics", "screenshot_scene", "get_node_properties",
    "get_class_info", "validate_scene", "project_settings", "runtime_session", "runtime_script",
    "scrape_editor",
})
#: A pinned tool reaches the model as `<server>__<tool>` against a 64-character limit, so a server
#: name may be at most this long. Nothing truncated it before: a long part name plus a Godot subfolder
#: measured 72 characters, and a provider rejects the whole tool list for one invalid name.
_MAX_SERVER_NAME = 64 - 2 - max(len(t) for t in (*DEFAULT_PINNED, *FENNARA_TOOLS))
_SAFE_SUFFIX = __import__("re").compile(r"^[A-Za-z0-9_-]*$")


def server_name(project_id: str, part: str = "", sub: str = "") -> str:
    """The ONE place the provisioned server naming rule lives, where `tag` is `project_tag`:

    - `fennara:{tag}` — the project's own folder is the Godot project
    - `fennara:{tag}:{part}` — a named part is
    - `fennara:{tag}:{sub}` — the Godot project is the subfolder `sub` of the project's folder
    - `fennara:{tag}:{part}@{sub}` — ... of a named part

    A subfolder is ALWAYS named, even when it is the only one, so a second game appearing later
    renames nothing (trust and pin overrides are keyed by name). `@`, not another colon or a slash:
    the model sees the name with every non-word character turned into `_`, and two in a row would
    read as the `__` between server and tool. Over the tool-name budget, the name keeps its start
    and ends in a short digest of the whole, so it stays unique and stable.

    `godot_servers` builds names through this, and anything matching a project's own Fennara
    servers (e.g. `_fennara_status_for`) filters through the `fennara:{tag}` prefix it produces,
    so the rule cannot drift between them."""
    prefix = f"fennara:{project_tag(project_id)}"
    suffix = (f"{part}@{sub}" if part else sub) if sub else part
    if suffix and not _SAFE_SUFFIX.match(suffix):
        # The model sees every character outside [A-Za-z0-9_-] as `_`, so `client@game`, a part
        # named `client_game` and a folder `client game` would be ONE tool prefix — and the registry
        # keeps one server's tools for all of them. A digest of the raw suffix keeps them apart.
        suffix = f"{suffix}-{hashlib.sha1(suffix.encode('utf-8')).hexdigest()[:6]}"
    name = f"{prefix}:{suffix}" if suffix else prefix
    if len(name) > _MAX_SERVER_NAME:
        digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:6]
        name = f"{name[:_MAX_SERVER_NAME - 7]}-{digest}"
    return name


def godot_tool_names(reg, project_id: str | None) -> list[str]:
    """The Godot CLI tool plus THIS project's own Fennara adapters in `reg`.

    Matched through the one function that owns the provisioned naming rule
    (`server_name`, above), never a bare "fennara:" prefix — which would expose a tool of a
    different project's connected server (M9)."""
    own = server_name(project_id or "")
    out = ["godot"]
    for name in reg.names() if hasattr(reg, "names") else []:
        srv = getattr(reg.get(name), "_server", None)
        if isinstance(srv, str) and (srv == own or srv.startswith(own + ":")):
            out.append(name)
    return out


def godot_servers(project_id: str, parts: list[tuple[str, str]], *, launcher: str | None = None,
                  trusted: bool = True) -> list[McpServerConfig]:
    """One server per Godot project in the project's parts. `parts` is `(name, root_dir)` pairs —
    the exact shape `server._devenv_parts` returns, so both subsystems read one source.

    A part's Godot project is the part's own folder, or up to three direct subfolders that hold a
    project.godot (`project_dirs.godot_project_dirs`, the same rule the dev environment's editor
    uses, so `--project-path` here and the editor's `--path` are the same folder). `--project-path`
    and `cwd` are that folder: bound to a folder with no project.godot, Fennara answers with the
    same sentence as a dead daemon.

    Refuses: returns nothing if launcher is absent or no Godot project is found — never a
    half-configured server that would fail at runtime.
    """
    from glyph.project_dirs import godot_project_dirs
    launcher = launcher or fennara_launcher()
    if not launcher:
        return []
    usable = [(str(n or ""), str(r)) for n, r in (parts or []) if str(r or "").strip()]
    part_roots = {os.path.realpath(r) for _n, r in usable}
    seen_folders: set[str] = set()
    seen_names: set[str] = set()
    out: list[McpServerConfig] = []
    for name, root in usable:
        for sub, gdir in godot_project_dirs(root):
            gdir = os.path.realpath(gdir)
            # One Godot folder, one server — the same rule the dev environment's editor follows
            # (plan.resolve_project_plan): a folder registered as its own part is that part's.
            if (sub and gdir in part_roots) or gdir in seen_folders:
                continue
            seen_folders.add(gdir)
            cname = server_name(project_id, name, sub)
            if cname in seen_names:
                # Two different folders under one name (an unnamed part's subfolder beside a part of
                # that name): the second must not vanish behind the first.
                cname = server_name(project_id, name,
                                    f"{sub}-{hashlib.sha1(gdir.encode('utf-8')).hexdigest()[:6]}")
            seen_names.add(cname)
            out.append(McpServerConfig(
                name=cname, transport="stdio", command=launcher,
                args=["--project-path", gdir], cwd=gdir, project_id=project_id,
                trusted=trusted, call_timeout=CALL_TIMEOUT, pinned=list(DEFAULT_PINNED)))
    return out


def preflight_message(root: str, *, launcher: str | None, mode: str = "fennara") -> str:
    """Return "" when nothing needs saying; otherwise what to say about Fennara's readiness.

    Both checks are filesystem-only on purpose: they must answer before any daemon is reachable,
    because "Fennara is not installed" and "the daemon is down" need different words from us.

    `root` is the folder the run works in. The Godot project may be that folder or a subfolder of it
    (`project_dirs.godot_project_dirs`); each is checked where it actually is and named when it is not
    the root. Checking only the root told a run whose game lived in `game/` that the addon was
    missing — while the addon sat in `game/addons/fennara` — and sent it to install Fennara into a
    folder that is not a Godot project.

    `mode` distinguishes two situations the SAME check answers very differently (I5):
    - "fennara": the backend is Fennara-only — a missing launcher or addon means Godot work
      cannot proceed at all.
    - "both": Fennara is one of two ways to reach Godot — the same gap only takes away the
      Fennara loop; the CLI actions (`godot check`/`run`/`script`/`info`/`render`) still work.
      Handing back the SAME sentence for "both" would tell a run that has a working fallback
      that its Godot support is broken outright, which is not true.
    """
    from glyph.project_dirs import godot_project_dirs
    if not launcher:
        if mode == "both":
            return ("Fennara is not installed on this machine, so the Fennara MCP tools are "
                    "unavailable — use `godot check` / `run` / `script` / `info` / `render` "
                    "instead. (For the live-editor loop, install Fennara and run "
                    "`fennara install` in the project directory.)")
        return ("Fennara is not installed on this machine, so the Godot tools cannot run. "
                "Install it, then run `fennara install` in the project directory.")
    found = godot_project_dirs(root) if root else []
    targets = found or ([("", root)] if root else [])
    sentences: list[str] = []
    for sub, gdir in targets:
        where = f"`{sub}/`" if sub else "the project directory"
        addon = f"`{sub}/addons/fennara/`" if sub else "`addons/fennara/`"
        project = f"The Godot project in `{sub}/`" if sub else "This Godot project"
        if not os.path.isdir(os.path.join(gdir, "addons", "fennara")):
            if mode == "both":
                sentences.append(
                    f"{project} has no Fennara addon ({addon} is missing), so the Fennara MCP "
                    f"tools are unavailable for it — use `godot check` / `run` / `script` / `info` "
                    f"/ `render` instead. (For the live-editor loop, run `fennara install` in "
                    f"{where}, then open the project in Godot once so it imports.)")
            else:
                sentences.append(
                    f"{project} has no Fennara addon ({addon} is missing), so Fennara cannot "
                    f"reach it. Run `fennara install` in {where}, then open the project in Godot "
                    f"once so it imports.")
            continue
        # Version drift: a real failure mode (an old addon against a newer daemon) that `fennara
        # doctor` also reports — but a WARNING, not a blocker, so it never pre-empts the refusal
        # above, and a missing/unreadable file on either side means silence, never a false alarm.
        installed = installed_fennara_version()
        bundled = project_fennara_version(gdir)
        if installed and bundled and installed != bundled:
            sentences.append(
                f"{project}'s Fennara addon is v{bundled}, but v{installed} is installed on this "
                f"machine — run `fennara update` in {where}.")
    return " ".join(sentences)
