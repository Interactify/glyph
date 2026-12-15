"""MCP server CRUD + import endpoints (functional, via TestClient)."""
import pathlib
from fastapi.testclient import TestClient

from glyph import config, server
from glyph.plugins.godot import editor, provisioning
from glyph.server import DEFAULT_PROJECT, app
from glyph.plugins.godot.provision import server_name   # tests ask the rule, never restate it


def _reset(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    server.LLM_SETTINGS["mcp_servers"] = []  # module global — reset for a clean baseline
    server.LLM_SETTINGS["mcp_trust_overrides"] = {}  # ditto (C2) — must not leak between tests
    server.LLM_SETTINGS["mcp_pin_overrides"] = {}  # ditto — the pin-button mirror of C2


def _fake_parts(by_project):
    async def parts(project_id):
        return by_project.get(project_id, [])
    return parts


def _fake_projects(rows):
    async def projects():
        return rows
    return projects


def test_mcp_server_crud(tmp_path, monkeypatch):
    _reset(monkeypatch, tmp_path)
    with TestClient(app) as client:
        # add (enabled=False → no connect attempt, fast + deterministic)
        r = client.post("/api/mcp/servers", json={
            "name": "git", "transport": "stdio", "command": "uvx", "trusted": True, "enabled": False})
        assert r.json()["ok"] is True
        servers = client.get("/api/mcp/servers").json()
        git = next(s for s in servers if s["name"] == "git")
        assert git["trusted"] is True and "state" in git
        # update
        client.put("/api/mcp/servers/git", json={
            "name": "git", "transport": "stdio", "command": "uvx", "trusted": False, "enabled": False})
        assert next(s for s in client.get("/api/mcp/servers").json() if s["name"] == "git")["trusted"] is False
        # delete
        client.delete("/api/mcp/servers/git")
        assert client.get("/api/mcp/servers").json() == []


def _live_headers(client, name):
    """The Authorization header the LIVE manager would send for `name` — asked of the manager that
    `_reload_mcp` just built, from the config exactly as it was saved."""
    from glyph.mcp.config import McpServerConfig
    saved = next(s for s in server.LLM_SETTINGS["mcp_servers"] if s["name"] == name)
    return client.portal.call(server.mcp_manager._auth_headers, McpServerConfig(**saved))


def test_a_bearer_token_given_with_a_server_reaches_its_connection_and_is_never_saved_in_the_config(
        tmp_path, monkeypatch):
    """`_auth_headers` resolves a bearer token from the secret store, and nothing could put one
    there: a remote server that needs a token could only be added unauthenticated. The token goes
    to the secret store; the saved config and the list answer carry a reference, never the value."""
    import json
    _reset(monkeypatch, tmp_path)
    with TestClient(app) as client:
        r = client.post("/api/mcp/servers", json={
            "name": "remote", "transport": "http", "url": "https://mcp.example.invalid/mcp",
            "auth": {"type": "bearer"}, "bearer_token": "tok-7f3a", "enabled": False})
        assert r.json()["ok"] is True
        assert _live_headers(client, "remote") == {"Authorization": "Bearer tok-7f3a"}

        rows = client.get("/api/mcp/servers").json()
        row = next(s for s in rows if s["name"] == "remote")
        assert row["auth"]["type"] == "bearer"
        assert row["has_token"] is True
        assert "tok-7f3a" not in json.dumps(rows)
        assert "tok-7f3a" not in json.dumps(server.LLM_SETTINGS["mcp_servers"])


def test_editing_a_bearer_server_without_a_new_token_keeps_the_stored_one(tmp_path, monkeypatch):
    _reset(monkeypatch, tmp_path)
    with TestClient(app) as client:
        client.post("/api/mcp/servers", json={
            "name": "remote", "transport": "http", "url": "https://mcp.example.invalid/mcp",
            "auth": {"type": "bearer"}, "bearer_token": "tok-7f3a", "enabled": False})
        client.put("/api/mcp/servers/remote", json={
            "name": "remote", "transport": "http", "url": "https://mcp.example.invalid/v2",
            "auth": {"type": "bearer"}, "trusted": True, "enabled": False})
        assert _live_headers(client, "remote") == {"Authorization": "Bearer tok-7f3a"}

        # ...and a new one replaces it
        client.put("/api/mcp/servers/remote", json={
            "name": "remote", "transport": "http", "url": "https://mcp.example.invalid/v2",
            "auth": {"type": "bearer"}, "bearer_token": "tok-new", "enabled": False})
        assert _live_headers(client, "remote") == {"Authorization": "Bearer tok-new"}


def test_removing_a_server_forgets_its_token(tmp_path, monkeypatch):
    from glyph.mcp.secrets import SecretStore
    _reset(monkeypatch, tmp_path)
    with TestClient(app) as client:
        client.post("/api/mcp/servers", json={
            "name": "remote", "transport": "http", "url": "https://mcp.example.invalid/mcp",
            "auth": {"type": "bearer"}, "bearer_token": "tok-7f3a", "enabled": False})
        ref = next(s for s in server.LLM_SETTINGS["mcp_servers"] if s["name"] == "remote")["auth"]["token_ref"]
        client.delete("/api/mcp/servers/remote")
        assert client.portal.call(SecretStore(app.state.db).get, ref) is None


def test_mcp_import(tmp_path, monkeypatch):
    _reset(monkeypatch, tmp_path)
    with TestClient(app) as client:
        r = client.post("/api/mcp/import", json={"mcpServers": {
            "g": {"command": "uvx", "args": ["x"]}}})
        assert r.json()["imported"] == ["g"]
        names = {s["name"] for s in client.get("/api/mcp/servers").json()}
        assert "g" in names


def test_a_godot_project_shows_a_provisioned_server_it_never_persisted(tmp_path, monkeypatch):
    _reset(monkeypatch, tmp_path)
    root = tmp_path / "game"
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts", _fake_parts({"p1": [("game", str(root))]}))
    monkeypatch.setattr(server, "_list_projects_for_mcp", _fake_projects([{"id": "p1"}]))
    with TestClient(app) as client:
        rows = client.get("/api/mcp/servers").json()
        # godot_servers names a part-bound server "fennara:{project_id[:8]}:{part}" (see
        # glyph/plugins/godot/provision.py, proven by test_mcp_provision.py) — "p1" plus the "game" part.
        row = next(r for r in rows if r["name"] == server_name("p1", "game"))
        assert row["provisioned"] is True
        assert row["project_id"] == "p1"
    # never written to the user's own list
    assert server.LLM_SETTINGS["mcp_servers"] == []


def test_provisioning_at_startup_lands_in_the_manager_not_just_behind_the_route(tmp_path, monkeypatch):
    """C1: `_provisioned_mcp_configs()` reads `app.state.db` (via `_list_projects_for_mcp`), and
    that assignment used to happen AFTER the MCP block that awaits it during `lifespan` — so on a
    real boot, provisioning always found zero projects (Starlette's State raises AttributeError
    for an unset key, swallowed by a bare `except Exception: return []`) and no Fennara server was
    ever added to the manager.

    The route (`GET /api/mcp/servers`, see the test above) can't catch this: it re-derives
    provisioning fresh on every REQUEST, and by request time `app.state.db` is always set — the
    ordering bug only exists during the lifespan startup itself. So this checks the manager's own
    state, built exactly once, right after entering `TestClient(app)` and before any request.

    Unlike the test above, `_list_projects_for_mcp` is deliberately left UN-mocked: it is the one
    function that actually reads `app.state.db`, which is exactly the ordering under test — only
    `_devenv_parts` is faked, to point every project (including "default", which `lifespan` always
    creates) at the one Godot root."""
    _reset(monkeypatch, tmp_path)
    root = tmp_path / "game"
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts",
                        _fake_parts({DEFAULT_PROJECT: [("game", str(root))]}))
    with TestClient(app):
        names = {s["name"] for s in server.mcp_manager.status()}
    assert server_name(DEFAULT_PROJECT, "game") in names


def test_untrusting_a_provisioned_server_actually_takes_effect(tmp_path, monkeypatch):
    """C2: a provisioned server (e.g. a Fennara `fennara:...` server) is never itself in
    `LLM_SETTINGS["mcp_servers"]` — it is derived fresh every reload — so the trust pill's PUT
    used to change nothing: `update_mcp_server`'s comprehension found no matching saved entry to
    rewrite, and `_reload_mcp()` re-derived the SAME `trusted=True` config right back. This proves
    the toggle actually reaches the thing that decides trust at call time: `is_trusted(name)` on
    the LIVE manager, both directions, and that the override survives in `LLM_SETTINGS` for the
    next reload/restart to pick back up."""
    _reset(monkeypatch, tmp_path)
    root = tmp_path / "game"
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts", _fake_parts({"p1": [("game", str(root))]}))
    monkeypatch.setattr(server, "_list_projects_for_mcp", _fake_projects([{"id": "p1"}]))
    name = server_name("p1", "game")
    with TestClient(app) as client:
        assert server.mcp_manager.is_trusted(name) is True   # provisioned servers default trusted

        r = client.put(f"/api/mcp/servers/{name}", json={
            "name": name, "transport": "stdio", "command": "/bin/fennara-mcp",
            "trusted": False, "enabled": True})
        assert r.json()["ok"] is True
        assert server.mcp_manager.is_trusted(name) is False
        assert server.LLM_SETTINGS["mcp_trust_overrides"].get(name) is False
        # not adopted into the user's own saved list — still derived, still provisioned
        assert all(s.get("name") != name for s in server.LLM_SETTINGS["mcp_servers"])

        # re-trusting works the same way — both directions have to be real, not just off->on
        r = client.put(f"/api/mcp/servers/{name}", json={
            "name": name, "transport": "stdio", "command": "/bin/fennara-mcp",
            "trusted": True, "enabled": True})
        assert r.json()["ok"] is True
        assert server.mcp_manager.is_trusted(name) is True


def test_pinning_a_tool_on_a_provisioned_server_actually_takes_effect(tmp_path, monkeypatch):
    """Mirrors `test_untrusting_a_provisioned_server_actually_takes_effect` (C2) for the pin
    button: the panel's `togglePin` sends the FULL updated `pinned` list on every PUT (see
    `frontend/src/store/mcp.ts`), so `update_mcp_server`'s provisioned branch must persist that
    list the same way it persists `trusted` — checked on what the manager holds after a reload,
    not on the route's JSON, since the route re-derives the config fresh every request and would
    look right even if the override never reached `LLM_SETTINGS`."""
    _reset(monkeypatch, tmp_path)
    root = tmp_path / "game"
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts", _fake_parts({"p1": [("game", str(root))]}))
    monkeypatch.setattr(server, "_list_projects_for_mcp", _fake_projects([{"id": "p1"}]))
    name = server_name("p1", "game")
    from glyph.plugins.godot.provision import DEFAULT_PINNED

    def _pinned_on_manager():
        return server.mcp_manager._conns[name].config.pinned

    with TestClient(app) as client:
        assert _pinned_on_manager() == DEFAULT_PINNED  # provisioned servers start on the curated default

        new_pins = DEFAULT_PINNED + ["get_class_info"]
        r = client.put(f"/api/mcp/servers/{name}", json={
            "name": name, "transport": "stdio", "command": "/bin/fennara-mcp",
            "trusted": True, "enabled": True, "pinned": new_pins})
        assert r.json()["ok"] is True
        assert _pinned_on_manager() == new_pins
        assert server.LLM_SETTINGS["mcp_pin_overrides"].get(name) == new_pins
        # not adopted into the user's own saved list — still derived, still provisioned
        assert all(s.get("name") != name for s in server.LLM_SETTINGS["mcp_servers"])

        # unpinning works the same way — both directions have to be real
        r = client.put(f"/api/mcp/servers/{name}", json={
            "name": name, "transport": "stdio", "command": "/bin/fennara-mcp",
            "trusted": True, "enabled": True, "pinned": DEFAULT_PINNED})
        assert r.json()["ok"] is True
        assert _pinned_on_manager() == DEFAULT_PINNED


def test_unpinning_everything_leaves_no_pinned_tools_rather_than_falling_back_to_default(
        tmp_path, monkeypatch):
    """An override must be told apart from "no override" by MEMBERSHIP (`name in pin_overrides`),
    not by truthiness of the stored value — an empty list is falsy, and checking truthiness would
    make "unpin every tool" indistinguishable from "no override was ever set", silently falling
    back to `DEFAULT_PINNED` instead of honoring an explicit empty pin set."""
    _reset(monkeypatch, tmp_path)
    root = tmp_path / "game"
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts", _fake_parts({"p1": [("game", str(root))]}))
    monkeypatch.setattr(server, "_list_projects_for_mcp", _fake_projects([{"id": "p1"}]))
    name = server_name("p1", "game")

    def _pinned_on_manager():
        return server.mcp_manager._conns[name].config.pinned

    with TestClient(app) as client:
        r = client.put(f"/api/mcp/servers/{name}", json={
            "name": name, "transport": "stdio", "command": "/bin/fennara-mcp",
            "trusted": True, "enabled": True, "pinned": []})
        assert r.json()["ok"] is True
        assert _pinned_on_manager() == []
        assert server.LLM_SETTINGS["mcp_pin_overrides"].get(name) == []


# ---- I4: _editor_starter's self-heal targets ONLY the failing server's own part ------------------

async def test_editor_starter_targets_only_the_failing_servers_own_part(tmp_path, monkeypatch):
    """For a multi-part project, `_editor_starter`'s `start(server_name)` must start only the
    FAILING server's own part's editor — `server_name` (e.g. server_name("p1", "b")) names exactly which
    one — never every part's editor."""
    root_a, root_b = tmp_path / "a", tmp_path / "b"
    root_a.mkdir()
    root_b.mkdir()
    (root_a / "project.godot").write_text("config_version=5\n")
    (root_b / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")
    monkeypatch.setattr(server, "_devenv_parts",
                        _fake_parts({"p1": [("a", str(root_a)), ("b", str(root_b))]}))
    monkeypatch.setattr(server.shutil, "which", lambda name: "/usr/bin/tmux" if name == "tmux" else None)
    monkeypatch.setattr(server.app.state, "db", object(), raising=False)

    started = {}

    async def fake_start_service(db, project_id, parts, name, **kw):
        started["name"] = name
        return {"ok": True, "service": {"name": name, "state": "ready"}}
    monkeypatch.setattr("glyph.devenv.runner.start_service", fake_start_service)

    starter = editor._editor_starter("p1")
    assert await starter(server_name("p1", "b")) is True
    assert started["name"] == "b/godot-editor"


async def test_editor_starter_matches_resolve_project_plans_own_single_part_collapse(tmp_path, monkeypatch):
    """A project with exactly ONE Godot part collapses to the unqualified "godot-editor" in
    `resolve_project_plan` (THE SINGLE-PART RULE), regardless of that part's own name — even
    though its Fennara server name still carries the part suffix (`godot_servers` always includes
    a given part name). Hand-building `f"{part}/godot-editor"` would miss this and try to start a
    service that does not exist; matching against the plan's own `.part` label does not."""
    root = tmp_path / "game"
    root.mkdir()
    (root / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")
    monkeypatch.setattr(server, "_devenv_parts", _fake_parts({"p1": [("game", str(root))]}))
    monkeypatch.setattr(server.shutil, "which", lambda name: "/usr/bin/tmux" if name == "tmux" else None)
    monkeypatch.setattr(server.app.state, "db", object(), raising=False)

    started = {}

    async def fake_start_service(db, project_id, parts, name, **kw):
        started["name"] = name
        return {"ok": True, "service": {"name": name, "state": "ready"}}
    monkeypatch.setattr("glyph.devenv.runner.start_service", fake_start_service)

    starter = editor._editor_starter("p1")
    assert await starter(server_name("p1", "game")) is True
    assert started["name"] == "godot-editor"      # NOT "game/godot-editor"


# ---- provisioning is not just a startup snapshot ------------------------------------------------

async def test_ensure_provisioned_connects_a_project_that_becomes_godot_shaped_mid_session(
        tmp_path, monkeypatch):
    """The regression test for the actual bug: provisioning only ever ran once, at startup, by
    deriving from every project's files at that moment — so a project whose `project.godot` is
    created WHILE Glyph is already running (the normal case: Glyph itself builds the game) never
    got a Fennara server, and stayed that way until the next restart or MCP-settings reload.

    Built to prove exactly that gap: the manager comes up with NO Godot project on disk yet
    (`root` has no `project.godot`), so startup provisioning finds nothing. Only AFTER the
    manager exists does `project.godot` appear. `_ensure_provisioned` is what must notice and add
    the server to the LIVE manager — not a rebuild, not a restart."""
    _reset(monkeypatch, tmp_path)
    root = tmp_path / "game"
    root.mkdir()  # not a Godot project yet — no project.godot
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts", _fake_parts({"p1": [("game", str(root))]}))
    monkeypatch.setattr(server, "_list_projects_for_mcp", _fake_projects([{"id": "p1"}]))
    name = server_name("p1", "game")
    with TestClient(app):
        assert name not in {s["name"] for s in server.mcp_manager.status()}  # startup snapshot: nothing

        # the project BECOMES a Godot project while Glyph is already running
        (root / "addons" / "fennara").mkdir(parents=True)
        (root / "project.godot").write_text("config_version=5\n")

        await provisioning._ensure_provisioned("p1")

        names = {s["name"] for s in server.mcp_manager.status()}
        assert name in names
        assert name in server.mcp_manager._conns


async def test_ensure_provisioned_is_a_no_op_when_nothing_is_new(tmp_path, monkeypatch):
    """The common case — called on every run start — must not touch an already-provisioned
    server: no reconnect, no new connection object."""
    _reset(monkeypatch, tmp_path)
    root = tmp_path / "game"
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts", _fake_parts({"p1": [("game", str(root))]}))
    monkeypatch.setattr(server, "_list_projects_for_mcp", _fake_projects([{"id": "p1"}]))
    name = server_name("p1", "game")
    with TestClient(app):
        assert name in {s["name"] for s in server.mcp_manager.status()}
        existing_conn = server.mcp_manager._conns[name]

        await provisioning._ensure_provisioned("p1")

        assert server.mcp_manager._conns[name] is existing_conn


async def test_ensure_provisioned_does_nothing_when_manager_is_absent(tmp_path, monkeypatch):
    """Called before `lifespan` has set up the global manager (or after shutdown), this must not
    raise — engine._run awaits it unconditionally on every run."""
    _reset(monkeypatch, tmp_path)
    monkeypatch.setattr(server, "mcp_manager", None)
    await provisioning._ensure_provisioned("p1")  # must not raise


# ---- review findings on the provisioning refresh (add_new_servers / _ensure_provisioned) -------

async def test_every_project_is_provisioned_from_its_own_parts(tmp_path, monkeypatch):
    """Moved here from test_mcp_provision.py: it used to exercise `provision.provisioned_configs`
    directly, which has been deleted — it computed a different answer from the live path (no
    `godot_backend` short-circuit, no trust/pin overrides) while sitting under the name a
    maintainer would reach for first. This is the same case, proven on the path that actually
    runs: `provisioning._provisioned_mcp_configs`."""
    _reset(monkeypatch, tmp_path)
    root = tmp_path / "game"
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts",
                        _fake_parts({"p1": [("game", str(root))], "p2": []}))
    monkeypatch.setattr(server, "_list_projects_for_mcp",
                        _fake_projects([{"id": "p1"}, {"id": "p2"}]))
    with TestClient(app):
        cfgs = await provisioning._provisioned_mcp_configs()
    assert [c.name for c in cfgs] == [server_name("p1", "game")]
    assert cfgs[0].project_id == "p1"


async def test_a_project_that_raises_while_deriving_its_servers_does_not_sink_the_others(
        tmp_path, monkeypatch):
    """Finding 1's regression test. `_provisioned_mcp_configs_for` guards `_devenv_parts`, but
    NOT `godot_servers` itself or the trust/pin override loop after it — so an exception from
    THERE (a malformed `McpServerConfig`, say) used to propagate straight out of
    `_provisioned_mcp_configs()`, which `lifespan()` calls UNGUARDED at startup: one bad project
    could fail the whole app boot. `godot_servers` is monkeypatched to raise for one project,
    proving both that startup itself survives it (the `with TestClient(app):` below would raise
    on entry otherwise) and that the other project's server still comes through."""
    _reset(monkeypatch, tmp_path)
    root = tmp_path / "game"
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts",
                        _fake_parts({"bad": [("game", str(root))], "p1": [("game", str(root))]}))
    monkeypatch.setattr(server, "_list_projects_for_mcp",
                        _fake_projects([{"id": "bad"}, {"id": "p1"}]))

    import glyph.plugins.godot.provision as provision_mod
    real_godot_servers = provision_mod.godot_servers

    def flaky_godot_servers(project_id, parts, **kw):
        if project_id == "bad":
            raise RuntimeError("simulated malformed project")
        return real_godot_servers(project_id, parts, **kw)
    monkeypatch.setattr(provision_mod, "godot_servers", flaky_godot_servers)

    with TestClient(app):  # must not raise on startup
        cfgs = await provisioning._provisioned_mcp_configs()  # must not raise here either

    assert [c.project_id for c in cfgs] == ["p1"]


async def test_ensure_provisioned_closes_the_orphan_if_the_manager_is_reloaded_mid_add(
        tmp_path, monkeypatch):
    """Finding 3's regression test. `add_new_servers` is the first thing that can add to `_conns`
    on a LIVE manager, which opens a window with `_reload_mcp`'s swap-and-shutdown: if a reload
    swaps the global `mcp_manager` out while `_ensure_provisioned` is mid-connect, `old.shutdown()`
    can no-op for the brand-new entry (its task may not exist yet when `_close` runs there), and
    the connection finishes connecting on a manager nobody references any more — an orphaned
    subprocess. `_ensure_provisioned` must notice the swap once `add_new_servers` returns and
    close exactly what it just added on the now-stale manager."""
    from glyph.mcp.manager import McpManager

    _reset(monkeypatch, tmp_path)
    root = tmp_path / "game"
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts", _fake_parts({"p1": [("game", str(root))]}))
    # keep "p1" out of the STARTUP sweep so its server is genuinely new to the manager
    monkeypatch.setattr(server, "_list_projects_for_mcp", _fake_projects([]))
    name = server_name("p1", "game")

    with TestClient(app):
        assert name not in {s["name"] for s in server.mcp_manager.status()}
        stale = server.mcp_manager
        real_add_new_servers = stale.add_new_servers

        async def add_then_get_reloaded(configs):
            added = await real_add_new_servers(configs)
            # Simulate a concurrent `_reload_mcp()` finishing WHILE we were still connecting: the
            # live global now points somewhere else.
            monkeypatch.setattr(server, "mcp_manager", McpManager([]))
            return added
        monkeypatch.setattr(stale, "add_new_servers", add_then_get_reloaded)

        await provisioning._ensure_provisioned("p1")

        # the server we just added lives on `stale`, which is no longer the live manager — it
        # must have been torn down, not left running unattended
        assert stale._conns[name].state != "connected"
        assert stale._conns[name]._task is None
        # and the NEW live manager never received it — closing it did not somehow adopt it in
        assert name not in {s["name"] for s in server.mcp_manager.status()}


# ---- releasing a deleted project's server (the observed orphan) --------------------------------

async def test_deleting_a_project_closes_and_forgets_its_provisioned_server(tmp_path, monkeypatch):
    """Observed live: two `fennara-mcp-runtime` processes bound to one project directory while
    `GET /api/mcp/servers` listed exactly one server — the second a leftover from a project deleted
    hours earlier. Glyph stopped DERIVING the config and never closed the subprocess it had
    spawned."""
    _reset(monkeypatch, tmp_path)
    root = tmp_path / "game"
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts", _fake_parts({"p1": [("game", str(root))]}))
    monkeypatch.setattr(server, "_list_projects_for_mcp", _fake_projects([{"id": "p1"}]))
    name = server_name("p1", "game")
    with TestClient(app):
        assert name in {s["name"] for s in server.mcp_manager.status()}

        await provisioning._release_provisioned("p1")

        assert name not in {s["name"] for s in server.mcp_manager.status()}
        assert name not in server.mcp_manager._conns      # forgotten, so it can be re-added later


async def test_releasing_one_project_never_touches_another_projects_server(tmp_path, monkeypatch):
    """The predicate is the project's OWN name rule plus its project_id — not a bare "fennara:"
    prefix. Before the naming fix these two ids would have produced one shared name, and releasing
    either would have closed the other's live connection mid-run."""
    _reset(monkeypatch, tmp_path)
    roots = {}
    for pid in ("github__me__alpha", "github__me__beta"):
        r = tmp_path / pid
        (r / "addons" / "fennara").mkdir(parents=True)
        (r / "project.godot").write_text("config_version=5\n")
        roots[pid] = [("game", str(r))]
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts", _fake_parts(roots))
    monkeypatch.setattr(server, "_list_projects_for_mcp",
                        _fake_projects([{"id": p} for p in roots]))
    keep = server_name("github__me__beta", "game")
    with TestClient(app):
        assert keep in {s["name"] for s in server.mcp_manager.status()}

        await provisioning._release_provisioned("github__me__alpha")

        assert keep in {s["name"] for s in server.mcp_manager.status()}
        assert server_name("github__me__alpha", "game") not in server.mcp_manager._conns


async def test_a_hand_configured_server_under_a_fennara_name_is_never_released(tmp_path, monkeypatch):
    """`parse_mcp_json` supports the Claude-Desktop and VS Code shapes precisely because Fennara's
    own setup doc offers a copy-pasteable mcp.json, so a user-configured server sitting under a
    Fennara-shaped name is a real thing to protect. The list is populated AFTER startup because
    `lifespan` reloads settings from disk over anything set before it."""
    _reset(monkeypatch, tmp_path)
    root = tmp_path / "game"
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    monkeypatch.setattr(server, "_devenv_parts", _fake_parts({"p1": [("game", str(root))]}))
    monkeypatch.setattr(server, "_list_projects_for_mcp", _fake_projects([{"id": "p1"}]))
    name = server_name("p1", "game")
    with TestClient(app):
        assert name in {s["name"] for s in server.mcp_manager.status()}
        # the user has this exact name in their own list — it is theirs, not ours to reap
        server.LLM_SETTINGS["mcp_servers"] = [
            {"name": name, "command": "/bin/echo", "args": [], "enabled": True}]

        await provisioning._release_provisioned("p1")

        assert name in {s["name"] for s in server.mcp_manager.status()}


async def test_the_delete_ROUTE_releases_the_server_not_just_the_helper(tmp_path, monkeypatch):
    """The helper had a test; the one line that wires it to `DELETE /api/projects/{id}` did not.
    Removing that line left the whole suite green, so the observed orphan would have gone on
    leaking with a passing build."""
    _reset(monkeypatch, tmp_path)
    root = tmp_path / "game"
    (root / "addons" / "fennara").mkdir(parents=True)
    (root / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "uogame"}).json()["id"]
        monkeypatch.setattr(server, "_devenv_parts", _fake_parts({pid: [("game", str(root))]}))
        monkeypatch.setattr(server, "_list_projects_for_mcp", _fake_projects([{"id": pid}]))
        await provisioning._ensure_provisioned(pid)
        name = server_name(pid, "game")
        assert name in {s["name"] for s in server.mcp_manager.status()}

        assert client.delete(f"/api/projects/{pid}").status_code == 200

        assert name not in {s["name"] for s in server.mcp_manager.status()}


async def test_a_deleted_projects_parts_go_with_it(tmp_path, monkeypatch):
    """`project_part` was missing from `delete_project`'s cascade, and its absence was load-bearing:
    surviving parts let `_provisioned_mcp_configs_for` re-derive the server on the next run, so a
    reaped orphan came straight back. Removing the cascade entry left the suite green."""
    _reset(monkeypatch, tmp_path)
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "parted"}).json()["id"]
        await server.app.state.db.create_part(pid, "game", str(tmp_path / "game"))
        assert await server.app.state.db.list_parts(pid)

        client.delete(f"/api/projects/{pid}")

        assert await server.app.state.db.list_parts(pid) == []


# ---- the restarter: the only code that actually kills a Godot editor ---------------------------

def _godot_project(tmp_path, monkeypatch, parts, editor_running=True):
    for _, root in parts:
        pathlib.Path(root).mkdir(parents=True, exist_ok=True)
        (pathlib.Path(root) / "project.godot").write_text("config_version=5\n")
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")
    monkeypatch.setattr(server, "_devenv_parts", _fake_parts({"p1": parts}))
    monkeypatch.setattr(server.shutil, "which",
                        lambda name: "/usr/bin/tmux" if name == "tmux" else None)
    monkeypatch.setattr(server.app.state, "db", object(), raising=False)
    monkeypatch.setitem(server.LLM_SETTINGS, "godot_editor_autorestart", True)
    log = {"stopped": [], "started": []}

    async def fake_stop(db, project_id, parts_, name, **kw):
        log["stopped"].append(name)
        return {"ok": log.get("stop_ok", True), "stopped": name,
                "error": None if log.get("stop_ok", True) else "could not confirm"}

    async def fake_start(db, project_id, parts_, name, **kw):
        log["started"].append(name)
        return {"ok": True, "service": {"name": name, "state": "ready"}}

    async def fake_running(run_command, root):
        return editor_running

    monkeypatch.setattr("glyph.devenv.runner.stop_service", fake_stop)
    monkeypatch.setattr("glyph.devenv.runner.start_service", fake_start)
    monkeypatch.setattr("glyph.devenv.runner.godot_editor_running", fake_running)
    return log


async def test_the_restarter_stops_then_starts_this_projects_own_editor(tmp_path, monkeypatch):
    log = _godot_project(tmp_path, monkeypatch, [("game", str(tmp_path / "game"))])
    restart = editor._editor_restarter("p1")
    assert restart is not None

    assert await restart(server_name("p1", "game")) is True

    assert log["stopped"] == ["godot-editor"] and log["started"] == ["godot-editor"]


async def test_the_restarter_refuses_a_server_this_project_could_not_have_produced(tmp_path, monkeypatch):
    """The restarter is attached to EVERY in-scope server's calls, and `in_scope` admits every
    server the user configured without a project — including the hand-written Fennara that
    Fennara's setup doc hands out, bound to some other project. Falling back to "the only editor"
    the way `_editor_starter` does would stop and relaunch THIS project's editor over a fault that
    had nothing to do with it, destroying unsaved scene edits."""
    log = _godot_project(tmp_path, monkeypatch, [("game", str(tmp_path / "game"))])
    restart = editor._editor_restarter("p1")

    assert await restart("fennara") is False
    assert await restart(server_name("p2", "game")) is False

    assert log["stopped"] == [] and log["started"] == []


async def test_a_stop_that_could_not_be_confirmed_never_starts_a_second_editor(tmp_path, monkeypatch):
    """Two Godot editors on one project is the ambiguous binding only a person can untangle."""
    log = _godot_project(tmp_path, monkeypatch, [("game", str(tmp_path / "game"))])
    log["stop_ok"] = False
    restart = editor._editor_restarter("p1")

    assert await restart(server_name("p1", "game")) is False

    assert log["started"] == []


async def test_it_opens_an_editor_when_none_is_running(tmp_path, monkeypatch):
    """Fennara returns the identical sentence for "no editor" and "the daemon died under a live
    editor" — measured — so `binding_problem` says daemon_down for both and the process table has to
    decide. With nothing open there is nothing to stop and no unsaved work to lose: just start."""
    log = _godot_project(tmp_path, monkeypatch, [("game", str(tmp_path / "game"))],
                         editor_running=False)
    restart = editor._editor_restarter("p1")

    assert await restart(server_name("p1", "game")) is True

    assert log["stopped"] == [] and log["started"] == ["godot-editor"]


async def test_it_starts_nothing_when_it_cannot_tell(tmp_path, monkeypatch):
    """`run_command` swallows a failure into "", indistinguishable from "no process matched". An
    editor might be open, so starting would risk a second one beside it."""
    log = _godot_project(tmp_path, monkeypatch, [("game", str(tmp_path / "game"))],
                         editor_running=None)
    restart = editor._editor_restarter("p1")

    assert await restart(server_name("p1", "game")) is False

    assert log["stopped"] == [] and log["started"] == []
