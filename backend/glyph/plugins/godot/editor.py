"""The Godot editor, as the host opens, restarts and asks it: moved verbatim from server.py.

Every server global this code used is read late-bound, `_host().<name>` at call time — the host
server.py hands `glyph.plugins.packages.bind_host`, never an import of `glyph.server` (under
`python -m glyph.server` that import would load a second, never-started server). A test's
`monkeypatch.setattr(server, …)` still reaches it, and nothing binds `mcp_manager` at import. The
server calls these through the module attribute (`_godot_editor._editor_opener(...)`).
"""
from __future__ import annotations

import asyncio
import os
import shutil
import time

from glyph.plugins.godot import provisioning


from glyph.plugins.packages import host as _host   # the server that is RUNNING — never import it


def _editor_services(parts) -> list:
    """The Godot editor services a project's dev environment would open."""
    from glyph.devenv.plan import resolve_project_plan
    return [s for s in resolve_project_plan(parts)
            if s.godot_root or s.name == "godot-editor" or s.name.endswith("/godot-editor")]


def _editor_root(svc) -> str:
    """The Godot folder an editor service opens (a declared override may lack `godot_root`)."""
    return svc.godot_root or str((svc.ready or {}).get("fennara") or "") or svc.root


def _server_folder(name: str, project_id: str = "", parts=None) -> str:
    """The folder a Fennara server is bound to: the live connection's own config, else the config
    this project's parts derive under that name (`godot_servers`, the rule that named it) — never a
    part parsed out of the name. "" when neither knows it."""
    for row in (_host().mcp_manager.status() if _host().mcp_manager else []):
        if row.get("name") == name and row.get("cwd"):
            return str(row["cwd"])
    if project_id and parts:
        from glyph.plugins.godot.provision import godot_servers
        for cfg in godot_servers(project_id, parts, launcher="fennara-mcp"):
            if cfg.name == name:
                return str(cfg.cwd or "")
    return ""


def _editor_for(editors: list, folder: str, *, allow_only: bool):
    """The editor service whose Godot folder IS `folder` (resolved paths, equal as wholes)."""
    if folder:
        want = os.path.realpath(folder)
        hit = next((s for s in editors if os.path.realpath(_editor_root(s)) == want), None)
        if hit is not None:
            return hit
    return editors[0] if allow_only and len(editors) == 1 else None


def _editor_starter(project_id: str | None):
    """An `async (server_name) -> bool` that opens the Godot editor for `project_id` through the
    ordinary dev-env machinery, so the editor is the same supervised, adoptable, visible process
    the Dev-env tab starts. None when there is no project or no tmux — the caller then simply
    reports the missing editor instead of pretending it can fix it."""
    if not project_id:
        return None

    async def start(server_name: str) -> bool:
        # I4: start ONLY the failing server's own editor, never every dev-env service just
        # because one Fennara tool call failed — and do it whether or not the tmux session
        # already exists (`start_environment` only ever adds to a session it just created,
        # which is exactly the most likely real case: the editor was started earlier and the
        # user closed the window).
        from glyph.devenv.runner import start_service
        from glyph.improve.smoke import http_boot_smoke
        parts = await _host()._devenv_parts(project_id)
        if not parts:
            return False
        editors = _editor_services(parts)
        # The failing server's editor, found by the FOLDER it is bound to — not by parsing a part
        # out of its name, which stopped identifying one editor once a project could hold its Godot
        # game one folder down, or two of them. Starting is not destructive, so a project with
        # exactly one editor may still use it when the server's folder is unknown.
        svc = _editor_for(editors, _server_folder(server_name, project_id, parts), allow_only=True)
        if svc is None:
            return False
        if svc.where != "app" and shutil.which("tmux") is None:
            return False                 # this editor would run in a tmux window, and there is none
        res = await start_service(_host().app.state.db, project_id, parts, svc.name,
                                  run_command=_host()._tmux_optional_run_command, smoke=http_boot_smoke,
                                  fennara_status=_fennara_status_for(project_id, _editor_root(svc)))
        return (res.get("service") or {}).get("state") == "ready"

    return start


def _editor_opener(project_id: str | None):
    """An `async (godot_folder) -> dict` for the `godot` tool's `open_editor`: open the editor on that
    Godot folder through the dev environment and wait for Fennara to connect — or None without a
    project. The result says in words what happened, because "opened", "already open" and "Fennara
    can use it" are three different things, and the difference is what the model needs to act on.

    Never a second editor: an editor already open on the folder is reported, not reopened, and
    "could not tell" opens nothing. The whole call stays inside the tool's own time limit, waiting on
    a start already in progress included."""
    if not project_id:
        return None

    async def open_(folder: str) -> dict:
        from glyph.config import TOOL_TIMEOUT
        from glyph.devenv.plan import default_binary
        from glyph.devenv.runner import godot_editor_running, start_service
        from glyph.improve.smoke import http_boot_smoke
        from glyph.plugins.godot.fennara import is_connected
        deadline = time.monotonic() + max(20.0, TOOL_TIMEOUT - 10)
        from glyph.plugins.godot.provision import fennara_launcher
        # "No Fennara here" — the CLI backend, or the default backend on a machine without it — is
        # answered in plain editor terms, not with Fennara steps that cannot apply.
        cli_only = _host().LLM_SETTINGS.get("godot_backend") == "cli" or not fennara_launcher()
        parts = await _host()._devenv_parts(project_id)
        editors = _editor_services(parts) if parts else []
        svc = _editor_for(editors, folder, allow_only=False)
        if svc is None:
            why = ("Godot is not installed on this machine (Glyph found no Godot binary)"
                   if not default_binary() else
                   "Glyph's dev environment opens a Godot project only at the project's folder or "
                   "one folder below it, and this folder is neither")
            return {"ok": False, "error": f"{why}. Ask the person to open the project in Godot."}
        if svc.where != "app" and shutil.which("tmux") is None:
            return {"ok": False, "error": ("the editor would run in a tmux window and tmux is not "
                                           "installed — ask the person to install tmux or open "
                                           "the project in Godot")}
        gdir = _editor_root(svc)
        owner = next((r for n, r in parts if n and n == svc.part), parts[0][1])
        rel = os.path.relpath(gdir, os.path.realpath(owner))
        if rel == ".." or rel.startswith(".." + os.sep):
            rel = gdir
        running = await godot_editor_running(_host()._run_command, gdir)
        if running is None:
            return {"ok": False, "error": (f"could not tell whether a Godot editor is already open on "
                                           f"{rel} — not opening another one")}
        has_addon = os.path.isdir(os.path.join(gdir, "addons", "fennara"))
        status = None
        if not cli_only:
            await provisioning._ensure_provisioned(project_id)
            status = _fennara_status_for(project_id, gdir)

        async def connected() -> bool:
            if status is None:
                return False
            try:
                async with asyncio.timeout(max(1.0, deadline - time.monotonic())):
                    text = await status()
            except Exception:
                return False
            return is_connected(text, gdir)

        if running:
            if cli_only:
                return {"ok": True, "editor": "already open", "project": rel,
                        "message": f"A Godot editor is already open on {rel}."}
            if await connected():
                return {"ok": True, "editor": "already open", "project": rel,
                        "message": f"The Godot editor is already open on {rel} and Fennara has it connected."}
            return {"ok": False, "editor": "already open", "project": rel, "error": (
                f"A Godot editor is already open on {rel}, but Fennara does not have it connected. "
                f"Glyph did not reopen it — ask the person to close and reopen the project in Godot"
                + ("." if has_addon else f", after running `fennara install` in {rel}."))}

        wait = 10.0 if (status is None or not has_addon) else max(5.0, deadline - time.monotonic() - 5)
        from glyph.devenv.runner import _start_lock
        queued = _start_lock(project_id).locked()     # another start holds this project's lock
        try:
            async with asyncio.timeout(max(5.0, deadline - time.monotonic())):
                res = await start_service(_host().app.state.db, project_id, parts, svc.name,
                                          run_command=_host()._tmux_optional_run_command,
                                          smoke=http_boot_smoke, timeout_override=wait,
                                          fennara_status=status)
        except asyncio.TimeoutError:
            if queued and not await godot_editor_running(_host()._run_command, gdir):
                return {"ok": False, "editor": "not open", "project": rel, "error": (
                    f"Glyph is busy starting something else for this project, so the editor on {rel} "
                    f"was not opened yet. Call open_editor again in a minute.")}
            return {"ok": False, "editor": "starting", "project": rel, "error": (
                f"The editor on {rel} is still being started (a first open imports the whole project). "
                f"Call a Fennara tool or open_editor again in a minute.")}
        if not res.get("ok") and (res.get("service") or {}).get("state") == "unknown":
            return {"ok": False, "project": rel, "error": res.get("error") or "could not open the editor"}
        opened = await godot_editor_running(_host()._run_command, gdir)
        if opened is False:
            return {"ok": False, "editor": "not open", "project": rel, "error": (
                f"Glyph asked the system to open the editor on {rel}, but no editor is running on it. "
                f"Ask the person to open the project in Godot.")}
        if cli_only:
            return {"ok": True, "editor": "opened", "project": rel,
                    "message": f"The Godot editor was opened on {rel}."}
        if not has_addon:
            return {"ok": True, "editor": "opened", "project": rel, "message": (
                f"The Godot editor was opened on {rel}, but the Fennara addon is not installed there "
                f"(`{rel}/addons/fennara/` is missing), so Fennara cannot connect. Run `fennara "
                f"install` in {rel}, then call open_editor again.")}
        if status is None:
            return {"ok": True, "editor": "opened", "project": rel, "message": (
                f"The Godot editor was opened on {rel}, but Fennara is not connected to Glyph, so its "
                f"tools cannot use it yet. The person should press Set Up Fennara in the editor's "
                f"Fennara dock.")}
        if (res.get("service") or {}).get("state") == "ready" or await connected():
            return {"ok": True, "editor": "open", "project": rel,
                    "message": f"The Godot editor is open on {rel} and Fennara has it connected."}
        return {"ok": False, "editor": "opened", "project": rel, "error": (
            f"The editor was opened on {rel}, but Fennara did not report it connected in time "
            f"({(res.get('service') or {}).get('reason') or 'still importing, or not set up'}). If the "
            f"import has finished, the person should check the editor's Fennara dock (Set Up Fennara).")}

    return open_


def _editor_restarter(project_id: str | None):
    """An `async (server_name) -> bool` that brings this project's Godot editor back — opening one
    when none is running, closing and reopening one that is — or None when the user has turned
    `godot_editor_autorestart` off.

    It has to cover BOTH because Fennara cannot tell them apart for us: measured against a real
    fennara-mcp, a tool call with no editor open and a tool call with a dead daemon under a live
    editor return the identical sentence, so `binding_problem` answers `daemon_down` for both and
    the `not_connected` path that was written to open an editor never fires in practice.

    Returning None is the whole safety story: with no restarter, `_call_with_editor_recovery` keeps
    its report-and-stop behaviour for a dead daemon, which is what ships. When the setting IS on,
    the adapter still refuses to act on another call's error text — it asks `fennara_status`
    directly first (`_daemon_really_down`) — and holds a process-wide cooldown so a fleet of
    sub-agents cannot restart one editor repeatedly.

    Only a service Glyph can actually stop is restartable, which is a mechanical requirement, not a
    safety claim: `stop_service` needs a tmux window this project opened. An editor the user
    launched by hand has no window here, `stop_service` answers "no such service", and this returns
    False — the model then gets the same honest sentence it gets today."""
    starter = _editor_starter(project_id)
    if starter is None:
        return None

    async def restart(server_name_arg: str) -> bool:
        # Read the setting HERE, not when the registry was built. `_registry_for` runs once per run
        # and once per sub-agent, so a decision frozen there outlives the switch: a person who sees
        # an editor restart, opens Settings and unticks the box would still be watching it happen
        # for the rest of an autopilot shift that can run for hours. Off must mean off now.
        if not _host().LLM_SETTINGS.get("godot_editor_autorestart"):
            return False
        from glyph.devenv.runner import godot_editor_running, stop_service
        from glyph.plugins.godot.provision import server_name as _fennara_server_name
        parts = await _host()._devenv_parts(project_id)
        if not parts:
            return False
        own = _fennara_server_name(project_id)
        if server_name_arg != own and not server_name_arg.startswith(own + ":"):
            # REFUSE a name this project could not have produced. `_editor_starter` treats an
            # unrecognised name as "part = ''" and falls back to the only editor, which is harmless
            # when the action is starting one. Here it is not: the restarter is attached to every
            # IN-SCOPE server's calls, and `McpManager.in_scope` admits every server the user
            # configured without a project — including the hand-written Fennara that Fennara's own
            # setup doc hands out as copy-pasteable mcp.json, bound to some other project. A fault
            # on that server would otherwise stop and relaunch THIS project's editor, which had
            # nothing to do with the failure and may hold unsaved scene edits.
            print(f"Glyph: not restarting an editor for {project_id} — '{server_name_arg}' is not "
                  f"one of its Fennara servers")
            return False
        # By folder, and only an exact match. The old label match fell back to "the only editor" and,
        # in a part with two Godot folders, to the first one: a dead daemon on one game would stop
        # and relaunch the OTHER game's editor, with whatever unsaved scene work it held.
        svc = _editor_for(_editor_services(parts), _server_folder(server_name_arg, project_id, parts),
                          allow_only=False)
        if svc is None:
            print(f"Glyph: not restarting an editor for {project_id} — no editor service is bound "
                  f"to the folder of '{server_name_arg}'")
            return False
        # Is an editor open at all? Fennara answers "Open a Godot project with Fennara enabled" for
        # BOTH "no editor" and "the daemon died under a live editor" — measured, the two are
        # indistinguishable by message — so the tool result cannot decide this and the process table
        # must. Whoever started it counts: an editor the user opened by hand has no row here, and
        # reading that as "nothing is running" would open a second one beside theirs.
        running = await godot_editor_running(_host()._run_command, _editor_root(svc))
        if running is None:
            print(f"Glyph: could not tell whether a Godot editor is open for {project_id} — "
                  f"neither starting nor restarting one")
            return False
        if running is False:
            # Nothing to stop. Starting is the non-destructive half of this and needs no witness:
            # there is no unsaved work in an editor that is not open.
            return await starter(server_name_arg)
        stopped = await stop_service(_host().app.state.db, project_id, parts, svc.name,
                                     run_command=_host()._tmux_optional_run_command)
        if not stopped.get("ok"):
            # An editor IS open and we could not stop it — say so by failing, rather than starting a
            # SECOND one beside it, which is the `ambiguous_project_binding` state only a person can
            # untangle. This is the case for an editor Glyph did not start: it has no tmux window,
            # so there is nothing here to kill.
            print(f"Glyph: not restarting the Godot editor for {project_id}: {stopped.get('error')}")
            return False
        return await starter(server_name_arg)

    return restart


def _fennara_status_for(project_id: str, root: str | None = None):
    """An `async () -> str` asking THIS project's Fennara server how it is doing — or None when no
    such server is connected right now (M8). `ready.py`'s "fennara" readiness kind has an honest
    branch for exactly that ("no way to ask Fennara about the editor"), gated on `fennara_status
    is None` — but this used to always hand back a callable that just yielded "" unmatched, so
    that branch was unreachable and a machine with no Fennara session (not installed, or C1 kept
    it unprovisioned) instead sat out the full readiness timeout on the misleading "waiting for
    the Godot editor to connect to Fennara".

    Matches by `glyph.plugins.godot.provision.server_name(project_id)` — the exact server, or one of its
    named parts — not `in_scope` (that also matches globally-configured, unbound servers, which
    are not this project's Godot connection) and not a bare `"fennara:"` prefix (that would let
    a SECOND project's connected server answer for this one).

    The "is there a session at all" check runs once, here, to decide None vs a callable — that
    fact is structural (did the MCP client attach to the daemon subprocess) and does not change
    mid-poll. Once matched, the returned callable re-checks on every call (never cached) because
    the fact IT asks about — has the EDITOR bound to this project — is exactly what the poll is
    waiting to change."""
    from glyph.plugins.godot.provision import server_name
    own = server_name(project_id)
    want = os.path.realpath(root) if root else ""

    def _matching_connected_name() -> str | None:
        if _host().mcp_manager is None:
            return None
        mine = [s for s in _host().mcp_manager.status()
                if (s["name"] == own or s["name"].startswith(own + ":")) and s.get("state") == "connected"]
        if want:
            # With `root`, the server bound to that Godot folder or none — a project may hold two
            # games, and asking one game's server whether the other's editor is up is asking the
            # wrong process (and hides the honest "Fennara is not connected" answer).
            hit = next((s for s in mine if s.get("cwd") and os.path.realpath(s["cwd"]) == want), None)
            return hit["name"] if hit is not None else None
        return mine[0]["name"] if mine else None

    if _matching_connected_name() is None:
        return None

    async def status() -> str:
        name = _matching_connected_name()
        if name is None:
            return ""
        res = await _host().mcp_manager.call_tool(name, "fennara_status", {})
        return str(res.get("content") or "")
    return status



def fennara_writer_for(project_id: str):
    """`async (godot_root, args) -> result | None`: Fennara's `write_or_update_file` on THIS
    project's server bound to that Godot folder, or None when none is connected right now. The
    files tool calls it for a file the editor tracks, instead of refusing the write and sending the
    model to make the same call itself (26/9 review: 29 such round trips, 0 retries).

    Matches servers the way `_fennara_status_for` does — this project's own name, the folder's
    server when there are several — and asks the manager on every call, never cached: the
    connection is exactly what can come and go while a run works."""
    from glyph.plugins.godot.provision import server_name
    own = server_name(project_id)

    async def write(godot_root: str, args: dict):
        mgr = _host().mcp_manager
        if mgr is None:
            return None
        want = os.path.realpath(godot_root)
        mine = [s for s in mgr.status()
                if (s["name"] == own or s["name"].startswith(own + ":")) and s.get("state") == "connected"]
        hit = next((s for s in mine if s.get("cwd") and os.path.realpath(s["cwd"]) == want), None)
        if hit is None and len(mine) == 1 and not mine[0].get("cwd"):
            hit = mine[0]
        if hit is None:
            return None
        return await mgr.call_tool(hit["name"], "write_or_update_file", args)
    return write
