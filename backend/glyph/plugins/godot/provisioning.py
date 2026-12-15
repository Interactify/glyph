"""Fennara's MCP servers for this machine's projects, as the host derives, adds and releases them:
moved verbatim from server.py.

Every server global this code used is read late-bound, `_host().<name>` at call time — the host
server.py hands `glyph.plugins.packages.bind_host`, never an import of `glyph.server`; the manager
`_ensure_provisioned` and `_release_provisioned` act on is still captured up front, exactly where
the server read its global before. The server calls these through the module attribute
(`_godot_prov._ensure_provisioned(...)`).
"""
from __future__ import annotations

import os


from glyph.plugins.packages import host as _host   # the server that is RUNNING — never import it


async def _provisioned_mcp_configs_for(project_id: str) -> list:
    """The Fennara servers ONE project's parts imply RIGHT NOW, trust/pin overrides applied —
    the per-project slice `_provisioned_mcp_configs` folds into its all-projects sweep below, and
    the one `_ensure_provisioned` calls for just the project a run is in. The ONE place that
    derivation (the `godot_backend == "cli"` short-circuit, `godot_servers`'s own
    `project.godot`-on-disk check, then the C2 trust/pin overrides) lives, so the two callers can
    never disagree about what "this project's provisioned servers" means.

    The two things about a provisioned server that ARE persisted are trust and pin (C2): a
    provisioned server is never itself in `LLM_SETTINGS["mcp_servers"]`, so `mcp_trust_overrides`
    / `mcp_pin_overrides` — the only place the panel's trust pill and pin buttons can write for a
    row like this — are applied here, after derivation, every time."""
    if _host().LLM_SETTINGS.get("godot_backend") == "cli":
        return []
    from glyph.plugins.godot.provision import fennara_launcher, godot_servers
    launcher = fennara_launcher()
    if not launcher:
        return []
    try:
        parts = await _host()._devenv_parts(project_id)
    except Exception:
        return []
    configs = godot_servers(project_id, parts, launcher=launcher)
    trust_overrides = _host().LLM_SETTINGS.get("mcp_trust_overrides") or {}
    pin_overrides = _host().LLM_SETTINGS.get("mcp_pin_overrides") or {}
    from glyph.plugins.godot.provision import project_tag
    root_part = {os.path.realpath(str(r)): str(n or "") for n, r in parts if str(r or "").strip()}
    for cfg in configs:
        # A server for a Godot SUBFOLDER never had an older name — subfolders were never
        # provisioned — so there is nothing to adopt, and parsing its `:game` suffix as a part would
        # borrow an override from whichever project once shared that truncated prefix.
        part = root_part.get(os.path.realpath(cfg.cwd or ""))
        if part is None:
            continue
        # A part's server could have been saved under its full name before names got a length
        # budget; that name is now cut short with a digest, and a choice keyed by the old spelling
        # (an UNTRUSTED server, above all) would silently stop applying.
        spellings = [f"fennara:{project_tag(project_id)}", f"fennara:{project_id[:8]}"]
        spellings = [f"{p}:{part}" if part else p for p in spellings]
        for overrides in (trust_overrides, pin_overrides):
            # Every earlier spelling of THIS part's server, built from the part name itself — never
            # parsed back out of a name that has since been cut short or given a digest.
            for old in spellings:
                if cfg.name not in overrides and old != cfg.name and old in overrides:
                    overrides[cfg.name] = overrides[old]
    for cfg in configs:
        if cfg.name in trust_overrides:
            cfg.trusted = bool(trust_overrides[cfg.name])
        if cfg.name in pin_overrides:
            cfg.pinned = list(pin_overrides[cfg.name])
    return configs


def _adopt_legacy_override(overrides: dict, project_id: str, name: str) -> None:
    """Carry an override written under the OLD server name onto the new one, in place.

    Both override dicts are keyed by server NAME, and `provision.project_tag` changed every
    provisioned name from `project_id[:8]` to a digest. Without this the keys simply stop matching
    and the derived config silently reverts to its default — which for `mcp_trust_overrides` means a
    server the user deliberately marked UNTRUSTED comes back trusted, and `make_mcp_approver` stops
    prompting for calls that run arbitrary GDScript inside their editor. A settings key going quiet
    must never be how a safety choice is undone.

    Only ever fills a key that is absent, so a choice made after the rename always wins; the legacy
    key is left in place rather than deleted, because nothing here knows whether some other project
    once shared that truncated prefix — which was the whole bug."""
    if name in overrides:
        return
    legacy_prefix = f"fennara:{project_id[:8]}"
    suffix = name.split(":", 2)[2] if name.count(":") >= 2 else ""
    legacy = f"{legacy_prefix}:{suffix}" if suffix else legacy_prefix
    if legacy in overrides:
        overrides[name] = overrides[legacy]


async def _provisioned_mcp_configs() -> list:
    """The Fennara servers this machine's projects imply. Derived every time — never persisted,
    so a moved project root cannot leave a stale entry behind. Sweeps every project through
    `_provisioned_mcp_configs_for` (see its docstring for the actual derivation + override rule)
    so this and `_ensure_provisioned` cannot drift apart on what a project's provisioned servers
    are."""
    if _host().LLM_SETTINGS.get("godot_backend") == "cli":
        return []
    try:
        projects = (await _host()._list_projects_for_mcp()) or []
    except Exception as exc:
        # M7: this used to swallow silently, which is exactly what let C1 (provisioning never
        # running at startup) go unnoticed — matches the adoption block's style just above.
        print(f"Glyph: MCP provisioning skipped: {exc}")
        return []
    out: list = []
    for project in projects:
        pid = str((project or {}).get("id") or "")
        if not pid:
            continue
        try:
            out.extend(await _provisioned_mcp_configs_for(pid))
        except Exception as exc:
            # One malformed project (a bad McpServerConfig field, an unreadable root, ...) must
            # never sink every other project's Godot connection, and must never escape this
            # function — `lifespan()` calls it unguarded at startup (see the call site), so an
            # uncaught exception here would fail the whole app boot. This is the same blast-radius
            # rule `provision.provisioned_configs()` used to enforce with ITS per-project guard,
            # before this sweep was rewritten to loop through `_provisioned_mcp_configs_for`
            # directly (that guard covered only `_devenv_parts`, not `godot_servers` or the
            # trust/pin override loop — both un-guarded here without this).
            print(f"Glyph: MCP provisioning skipped for project {pid}: {exc}")
            continue
    return out


async def _release_provisioned(project_id: str) -> None:
    """Close and forget `project_id`'s provisioned Fennara server(s) — the counterpart to
    `_ensure_provisioned`, for a project that has just been deleted.

    Why this is needed at all: the manager stops DERIVING a deleted project's config, but the stdio
    subprocess it already spawned keeps running with nobody referencing it. Observed live — two
    `fennara-mcp-runtime` processes bound to one project directory while `GET /api/mcp/servers`
    listed exactly one server, the second being a leftover from a project deleted hours earlier.

    Sourced from the LIVE manager's own connections, never from re-derivation: the orphan is by
    definition a connection whose config Glyph no longer derives, so asking
    `_provisioned_mcp_configs_for` what to close would return nothing and close nothing.

    Three conditions, all required, so a user's own server is never touched:
      1. the name is one `server_name` would build for THIS project (the same predicate
         `_fennara_status_for` and `build_registry` already match on — not `in_scope`, which also
         matches globally-configured unbound servers, and not a bare "fennara:" prefix, which would
         match another project's server);
      2. `project_id` on the connection agrees — belt and braces now that the name tag is a digest
         of the whole id rather than its first eight characters;
      3. the name is not in the user's own `mcp_servers` list. `parse_mcp_json` supports the
         Claude-Desktop and VS Code shapes precisely because Fennara's setup doc offers a
         copy-pasteable mcp.json, so a hand-configured server under a Fennara-shaped name is a real
         thing to protect.

    A connection with a call in flight is reported and left alone — see `McpManager.remove_named`.
    """
    from glyph.plugins.godot.provision import server_name          # local, like every other mcp import here
    manager = _host().mcp_manager
    if manager is None:
        return
    own = server_name(project_id)
    mine = {s.get("name") for s in (_host().LLM_SETTINGS.get("mcp_servers") or []) if s.get("name")}
    targets = [
        row["name"] for row in manager.status()
        if (row["name"] == own or str(row["name"]).startswith(own + ":"))
        and row.get("project_id") == project_id
        and row["name"] not in mine
    ]
    if not targets:
        return
    try:
        removed, busy = await manager.remove_named(targets)
    except Exception as exc:
        print(f"Glyph: failed to release provisioned MCP server(s) for {project_id}: {exc}")
        return
    if busy:
        print(f"Glyph: left {', '.join(busy)} running for now — a call is still in flight on it")
    if removed and manager is not _host().mcp_manager:
        # Same guard `_ensure_provisioned` carries: a reload can swap the global mid-await, and the
        # server we just reaped may have been re-created on the NEW manager by `connect_all` if the
        # reload's own derivation ran before the project row was committed. Nothing else will ever
        # remove it there — `list_projects` no longer returns this project — so reap it again.
        print(f"Glyph: MCP manager was reloaded mid-release for project {project_id}; "
              f"re-releasing on the live manager")
        try:
            await _host().mcp_manager.remove_named(targets)
        except Exception as exc:
            print(f"Glyph: failed to re-release MCP server(s) for {project_id}: {exc}")


async def _ensure_provisioned(project_id: str) -> None:
    """Add `project_id`'s Godot server(s) to the LIVE manager if they are not already there.

    Startup (and `/api/mcp/reload`) provisioning is a SNAPSHOT: it derives every project's
    Fennara servers once, from the files on disk at that moment. A project that only BECOMES a
    Godot project while Glyph keeps running — the normal case, since the whole point of the
    feature is that Glyph itself creates `project.godot` mid-build — never got a server until the
    next restart. This is the fix: called from `Engine._run` (via the `ensure_provisioned` hook)
    at the start of every run, so the very run that writes `project.godot` gets provisioned
    before its own next turn, not just some later run.

    Cheap and safe to call on every run: `McpManager.add_new_servers` ignores any name it already
    has, so the common case (nothing new) touches no existing connection.

    Guards against one more thing: `add_new_servers` can take a while (each new connection is
    bounded by `connect_timeout`), and `mcp_manager` is a module global that `_reload_mcp` can
    swap out from under a concurrent caller. The manager acted on is captured up front; if the
    LIVE `mcp_manager` is a different object by the time the add finishes, whatever was just
    added lives only on the now-orphaned captured manager — nothing else will ever close it, so
    this closes it itself rather than leaking a subprocess nobody references any more.
    """
    manager = _host().mcp_manager  # capture: see the docstring note above
    if manager is None:
        return
    try:
        configs = await _provisioned_mcp_configs_for(project_id)
    except Exception as exc:
        print(f"Glyph: per-project MCP provisioning skipped for {project_id}: {exc}")
        return
    if not configs:
        # Nothing derived can mean "a lookup failed" as easily as "no Godot project any more", so
        # only a server whose folder has no project.godot on disk is retired here — a filesystem
        # fact, not an inference from an empty answer.
        from glyph.plugins.godot.provision import server_name as _own_name
        own = _own_name(project_id)
        configured = {str(s.get("name")) for s in (_host().LLM_SETTINGS.get("mcp_servers") or []) if isinstance(s, dict)}
        gone = [row["name"] for row in manager.status()
                if (row["name"] == own or row["name"].startswith(own + ":"))
                and row.get("project_id") == project_id and row["name"] not in configured
                and row.get("cwd") and not os.path.isfile(os.path.join(row["cwd"], "project.godot"))]
        if gone:
            try:
                await manager.remove_named(gone)
            except Exception as exc:
                print(f"Glyph: could not retire Fennara server(s) {gone}: {exc}")
        return
    # A known name bound to a different folder is stale: the game moved into a subfolder, or a
    # project.godot appeared at the root and took precedence. `add_new_servers` keys on the name
    # alone and would keep the old binding, where every call answers like a dead daemon.
    from glyph.plugins.godot.provision import server_name as _own_name
    live = {row["name"]: row for row in manager.status()}
    derived = {c.name for c in configs}
    moved = [c.name for c in configs if c.name in live and live[c.name].get("cwd")
             and os.path.realpath(live[c.name]["cwd"]) != os.path.realpath(c.cwd or "")]
    # And this project's provisioned servers the folders no longer produce: the game moved into a
    # subfolder (the root's server stays bound to a folder without a project.godot), or a
    # project.godot appeared at the root and took precedence. Left connected, their tools stay in
    # front of the model and the dev environment can ask them first. Only this project's own
    # provisioned names — never a server the user configured.
    own = _own_name(project_id)
    configured = {str(s.get("name")) for s in (_host().LLM_SETTINGS.get("mcp_servers") or []) if isinstance(s, dict)}
    retired = [n for n, row in live.items()
               if (n == own or n.startswith(own + ":")) and row.get("project_id") == project_id
               and n not in derived and n not in configured]
    if moved or retired:
        try:
            _removed, busy = await manager.remove_named(moved + retired)
            if busy:
                print(f"Glyph: Fennara server(s) {busy} are mid-call; they will be rebound next run")
        except Exception as exc:
            print(f"Glyph: could not rebind Fennara server(s) {moved + retired}: {exc}")
    try:
        added = await manager.add_new_servers(configs)
    except Exception as exc:
        print(f"Glyph: failed to add provisioned MCP server(s) for {project_id}: {exc}")
        return
    if not added:
        return
    if manager is not _host().mcp_manager:
        # A reload finished while we were connecting: `manager` is no longer reachable from any
        # request handler, so what we just added on it would otherwise run forever unattended.
        print(f"Glyph: MCP manager was reloaded mid-provisioning for project {project_id}; "
              f"closing the now-orphaned server(s): {', '.join(added)}")
        try:
            await manager.close_named(added)
        except Exception as exc:
            print(f"Glyph: failed to close orphaned MCP server(s) for {project_id}: {exc}")
        return
    print(f"Glyph: provisioned new MCP server(s) for project {project_id}: {', '.join(added)}")

