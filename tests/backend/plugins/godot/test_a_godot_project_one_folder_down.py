"""A Godot project one folder down is found, opened and connected — and the right one.

On a second machine the user's project folder held `game/` beside `docs/` and `art/`. Glyph never
opened the editor, never created the Fennara integration, and told the model the addon was missing;
the model tried `open -a Godot`, got Godot's Project Manager, and reported the project open. Every
Godot lookup required project.godot at the root, and nothing told the model how the editor is opened.
"""
import os
import pathlib

import pytest

from glyph import server
from glyph.plugins.godot import editor, provisioning
from glyph.agent.engine_detect import detect_engine, engine_role_hint, godot_shell_intent
from glyph.devenv.plan import resolve_plan, resolve_project_plan
from glyph.devenv.runner import _editor_pids_from
from glyph.plugins.godot.provision import godot_servers, preflight_message, server_name, _MAX_SERVER_NAME
from glyph.project_dirs import godot_project_dirs
from glyph.plugins.godot.tool import GodotArgs, GodotTool


def _layout(tmp_path, *games, root_game=False, addon=True):
    p = tmp_path / "myproject"
    for d in ("docs", "art", "node_modules/pkg", ".hidden"):
        (p / d).mkdir(parents=True, exist_ok=True)
    (p / "node_modules/pkg/project.godot").write_text("x")
    (p / ".hidden/project.godot").write_text("x")
    for g in games:
        (p / g).mkdir(parents=True, exist_ok=True)
        (p / g / "project.godot").write_text("config_version=5\n")
        if addon:
            (p / g / "addons" / "fennara").mkdir(parents=True)
    if root_game:
        (p / "project.godot").write_text("config_version=5\n")
    return p


def _real(p):
    return os.path.realpath(str(p))


# ── the rule ───────────────────────────────────────────────────────────────────────────────────────

def test_the_game_one_folder_down_is_found_and_the_rest_is_not(tmp_path):
    p = _layout(tmp_path, "game")
    assert [s for s, _ in godot_project_dirs(str(p))] == ["game"]


def test_a_project_godot_at_the_root_wins(tmp_path):
    p = _layout(tmp_path, "game", root_game=True)
    assert godot_project_dirs(str(p)) == [("", str(p))]


def test_it_stops_at_three_and_a_missing_folder_is_nothing(tmp_path):
    p = _layout(tmp_path, "a", "b", "c", "d")
    assert [s for s, _ in godot_project_dirs(str(p))] == ["a", "b", "c"]
    assert godot_project_dirs(str(tmp_path / "gone")) == []


# ── the editor ─────────────────────────────────────────────────────────────────────────────────────

def test_the_editor_opens_the_game_folder_not_the_project_folder(tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")
    p = _layout(tmp_path, "game")
    editor = next(s for s in resolve_plan(str(p)) if s.godot_root)
    game = _real(p / "game")
    assert editor.name == "game/godot-editor"
    assert editor.root == game and editor.godot_root == game and editor.ready["fennara"] == game
    assert f"--path {game}" in editor.start


def test_a_root_level_game_keeps_its_plain_name(tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")
    p = _layout(tmp_path, root_game=True)
    assert [s.name for s in resolve_project_plan([("", str(p))]) if s.godot_root] == ["godot-editor"]


def test_an_editor_on_a_sibling_folder_is_not_this_editor():
    listing = ("101 /A/Godot --path /Users/x/p/game --editor\n"
               "102 /A/Godot --editor --path /Users/x/p/game-old\n"
               "103 /A/Godot --path /Users/x/p --editor")
    assert _editor_pids_from(listing, "/Users/x/p/game") == ["101"]
    assert _editor_pids_from(listing, "/Users/x/p") == ["103"]
    # ps joins argv with spaces and no quoting: Finder's "game copy" and "game 2" are other folders
    spaced = ("202 /A/Godot --path /Users/x/p/game 2 --editor\n"
              "303 /A/Godot --editor --path /Users/x/p/game copy\n"
              "404 /A/Godot --editor --path=/Users/x/p/game/")
    assert _editor_pids_from(spaced, "/Users/x/p/game") == ["404"]
    assert _editor_pids_from(spaced, "/Users/x/p/game copy") == ["303"]


# ── Fennara ────────────────────────────────────────────────────────────────────────────────────────

def test_the_fennara_server_is_bound_to_the_game_folder(tmp_path):
    p = _layout(tmp_path, "game")
    (cfg,) = godot_servers("p1", [("", str(p))], launcher="/bin/fennara-mcp")
    assert cfg.name == server_name("p1", "", "game") == f"{server_name('p1')}:game"
    assert cfg.args == ["--project-path", _real(p / "game")] and cfg.cwd == _real(p / "game")


def test_two_games_are_two_servers_with_stable_names_inside_the_budget(tmp_path):
    p = _layout(tmp_path, "game", "prototype")
    names = [c.name for c in godot_servers("p1", [("", str(p))], launcher="/bin/fennara-mcp")]
    assert len(set(names)) == 2
    long = server_name("a" * 32, "client-application-with-a-long-name", "godot-project")
    assert len(long) <= _MAX_SERVER_NAME and long == server_name("a" * 32, "client-application-with-a-long-name", "godot-project")


def test_the_preflight_looks_for_the_addon_where_the_game_is(tmp_path):
    p = _layout(tmp_path, "game")
    assert preflight_message(str(p), launcher="/bin/fennara-mcp", mode="fennara") == ""
    bare = _layout(tmp_path / "other", "game", addon=False)
    msg = preflight_message(str(bare), launcher="/bin/fennara-mcp", mode="fennara")
    assert "`game/addons/fennara/`" in msg and "in `game/`" in msg


# ── the run ────────────────────────────────────────────────────────────────────────────────────────

def test_the_run_knows_it_is_a_godot_project_and_where_it_is(tmp_path):
    p = _layout(tmp_path, "game")
    assert detect_engine(str(p), "", "") == "godot"
    hint = engine_role_hint("godot", "both", str(p), fennara_installed=True)
    assert "`game/` folder" in hint and "open_editor" in hint
    assert engine_role_hint("godot", "both", "", fennara_installed=False) == ""


def test_opening_godot_through_the_shell_is_named_as_that(tmp_path):
    assert godot_shell_intent("open -a Godot") == "editor"
    assert godot_shell_intent("cd game && open -a /Applications/Godot.app --args --path . --editor") == "editor"
    assert godot_shell_intent("echo open godot") == ""
    from glyph.tools.shell import _GODOT_FENNARA_SHELL_MSG
    assert "open_editor" in _GODOT_FENNARA_SHELL_MSG["editor"]


async def test_the_godot_tool_finds_the_game_and_opens_the_editor_through_glyph(tmp_path):
    p = _layout(tmp_path, "game")
    t = GodotTool(binary="/bin/godot")
    t.cwd = str(p)
    assert t._project(None) == _real(p / "game")
    info = t._info(t._project(None))
    assert info["ok"] is True
    res = await t.run(GodotArgs(action="open_editor"))
    assert res["ok"] is False and "Do not launch Godot through the shell" in res["error"]
    seen = {}

    async def opener(folder):
        seen["folder"] = folder
        return {"ok": True, "message": "open"}
    t.editor_opener = opener
    t.allowed_actions = {"export", "open_editor"}
    assert (await t.run(GodotArgs(action="open_editor")))["ok"] is True
    assert seen["folder"] == _real(p / "game")


async def test_two_games_are_a_question_not_a_guess(tmp_path):
    p = _layout(tmp_path, "game", "prototype")
    t = GodotTool(binary="/bin/godot")
    t.cwd = str(p)
    res = await t.run(GodotArgs(action="open_editor"))
    assert res["ok"] is False and "game/" in res["error"] and "prototype/" in res["error"]


# ── the server: restarting the right editor, and opening one ──────────────────────────────────────

def _server_setup(tmp_path, monkeypatch, games, editor_running=True):
    p = _layout(tmp_path, *games)
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")

    async def parts(project_id):
        return [("", str(p))] if project_id == "p1" else []
    monkeypatch.setattr(server, "_devenv_parts", parts)
    monkeypatch.setattr(server.shutil, "which", lambda name: None)            # a fresh install: no tmux
    monkeypatch.setattr("glyph.devenv.plan.editor_where", lambda: "app")      # a macOS editor
    monkeypatch.setattr(server.app.state, "db", object(), raising=False)
    monkeypatch.setitem(server.LLM_SETTINGS, "godot_editor_autorestart", True)
    monkeypatch.setattr(server, "mcp_manager", None)
    log = {"stopped": [], "started": [], "running_asked": []}

    async def fake_stop(db, project_id, parts_, name, **kw):
        log["stopped"].append(name)
        return {"ok": True}

    async def fake_start(db, project_id, parts_, name, **kw):
        log["started"].append(name)
        return {"ok": True, "service": {"name": name, "state": "ready"}}

    async def fake_running(run_command, root):
        log["running_asked"].append(root)
        # "not running" means: not until Glyph starts it — then the process table shows it
        return editor_running or bool(log["started"])

    async def no_provision(project_id):
        return None
    monkeypatch.setattr("glyph.devenv.runner.stop_service", fake_stop)
    monkeypatch.setattr("glyph.devenv.runner.start_service", fake_start)
    monkeypatch.setattr("glyph.devenv.runner.godot_editor_running", fake_running)
    monkeypatch.setattr(provisioning, "_ensure_provisioned", no_provision)
    return p, log


async def test_a_dead_daemon_on_one_game_restarts_that_games_editor_only(tmp_path, monkeypatch):
    p, log = _server_setup(tmp_path, monkeypatch, ["game", "prototype"])
    restart = editor._editor_restarter("p1")
    assert restart is not None, "no tmux is not a reason to give up on a macOS editor"
    assert await restart(server_name("p1", "", "prototype")) is True
    assert log["stopped"] == ["prototype/godot-editor"] and log["started"] == ["prototype/godot-editor"]
    assert log["running_asked"] == [_real(p / "prototype")]


async def test_open_editor_opens_the_game_folder_and_says_so(tmp_path, monkeypatch):
    p, log = _server_setup(tmp_path, monkeypatch, ["game"], editor_running=False)
    opener = editor._editor_opener("p1")
    res = await opener(_real(p / "game"))
    assert log["started"] == ["game/godot-editor"]
    assert res["project"] == "game" and "opened on game" in res["message"]
    assert "Fennara is not connected" in res["message"], "no Fennara server: opened is not connected"


async def test_open_editor_never_opens_a_second_editor(tmp_path, monkeypatch):
    p, log = _server_setup(tmp_path, monkeypatch, ["game"], editor_running=True)
    res = await editor._editor_opener("p1")(_real(p / "game"))
    assert log["started"] == [] and res["editor"] == "already open"


async def test_open_editor_does_not_guess_when_it_cannot_tell(tmp_path, monkeypatch):
    p, log = _server_setup(tmp_path, monkeypatch, ["game"])

    async def unknown(run_command, root):
        return None
    monkeypatch.setattr("glyph.devenv.runner.godot_editor_running", unknown)
    res = await editor._editor_opener("p1")(_real(p / "game"))
    assert res["ok"] is False and "could not tell" in res["error"] and log["started"] == []


async def test_open_editor_says_when_the_addon_is_missing(tmp_path, monkeypatch):
    p, log = _server_setup(tmp_path, monkeypatch, ["game"], editor_running=False)
    import shutil as _sh
    _sh.rmtree(p / "game" / "addons")
    res = await editor._editor_opener("p1")(_real(p / "game"))
    assert "`game/addons/fennara/` is missing" in res["message"]


def test_a_res_path_is_searched_in_the_godot_folder(tmp_path):
    from glyph.builtin.tools import CodeSearchTool
    p = _layout(tmp_path, "game")
    (p / "game" / "camera").mkdir()
    t = CodeSearchTool()
    t.cwd = str(p)
    live, dead = t._live_roots(["res://camera"])
    assert live == ["game/camera"] and dead == []


# ── what the review of this change found ──────────────────────────────────────────────────────────

def test_names_that_would_read_alike_to_the_model_stay_apart():
    from glyph.mcp.adapter import _safe_tool_name, model_tool_name
    a, b = server_name("p1", "client", "game"), server_name("p1", "client_game")
    assert _safe_tool_name(a) != _safe_tool_name(b)
    assert server_name("p1", "", "game copy") != server_name("p1", "", "game_copy")
    assert len(model_tool_name("fennara:abcdefgh:" + "x" * 60, "run_asset_import_script")) <= 64


def test_one_godot_folder_reachable_from_two_parts_is_one_server_and_one_editor(tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")
    p = _layout(tmp_path, "game")
    parts = [("site", str(p)), ("game", str(p / "game"))]
    cfgs = godot_servers("p1", parts, launcher="/bin/fennara-mcp")
    assert [c.name for c in cfgs] == [server_name("p1", "game")]
    editors = [s for s in resolve_project_plan(parts) if s.godot_root]
    assert [s.name for s in editors] == ["game/godot-editor"]


def test_a_declared_editor_override_keeps_the_game_folder(tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")
    p = _layout(tmp_path, "game")
    (p / ".glyph").mkdir()
    (p / ".glyph" / "dev-env.yaml").write_text(
        '{"services": [{"name": "game/godot-editor", "where": "app", "start": "open -a Godot"}]}')
    svc = next(s for s in resolve_plan(str(p)) if s.name == "game/godot-editor")
    assert svc.source == "declared" and svc.godot_root == _real(p / "game") and svc.root == _real(p / "game")


class _Mgr:
    def __init__(self, rows):
        self.rows, self.removed = rows, []

    def status(self):
        return self.rows

    async def remove_named(self, names):
        self.removed += names
        return names, []

    async def add_new_servers(self, configs):
        return []


def test_asking_about_one_game_is_never_answered_by_the_other(tmp_path, monkeypatch):
    p = _layout(tmp_path, "game", "prototype")
    other = _real(p / "prototype")
    monkeypatch.setattr(server, "mcp_manager", _Mgr([
        {"name": server_name("p1", "", "prototype"), "state": "connected", "cwd": other, "project_id": "p1"}]))
    assert editor._fennara_status_for("p1", _real(p / "game")) is None
    assert editor._fennara_status_for("p1", other) is not None


async def test_a_server_the_folders_no_longer_produce_is_retired(tmp_path, monkeypatch):
    p = _layout(tmp_path, "game")
    stale = server_name("p1")                       # was bound to the root before the game moved down
    mgr = _Mgr([{"name": stale, "state": "connected", "cwd": str(p), "project_id": "p1"},
                {"name": "my-own-server", "state": "connected", "cwd": str(p), "project_id": "p1"}])
    monkeypatch.setattr(server, "mcp_manager", mgr)

    async def configs(project_id):
        return godot_servers("p1", [("", str(p))], launcher="/bin/fennara-mcp")
    monkeypatch.setattr(provisioning, "_provisioned_mcp_configs_for", configs)
    await provisioning._ensure_provisioned("p1")
    assert mgr.removed == [stale], "only this project's own provisioned name, never the user's server"


def test_the_restart_cooldown_is_per_folder(tmp_path):
    from glyph.mcp.adapter import _restart_key
    folder = _real(tmp_path)
    mgr = _Mgr([{"name": "a", "cwd": folder}, {"name": "b", "cwd": folder}])
    assert _restart_key(mgr, "a") == _restart_key(mgr, "b") == folder


async def test_open_godot_as_an_app_is_refused_on_the_default_backend_too(tmp_path):
    from glyph.tools.shell import ShellArgs, ShellTool
    sh = ShellTool()
    sh.cwd = str(tmp_path)
    sh.godot_project = True
    res = await sh.run(ShellArgs(command="open -a Godot"))
    assert res["denied"] is True and "open_editor" in res["stderr"]
    ok = await sh.run(ShellArgs(command="echo not godot"))
    assert ok.get("denied") is not True


def test_no_open_editor_sentence_without_an_editor_to_open(tmp_path):
    only_web = tmp_path / "web"
    only_web.mkdir()
    assert "open_editor" not in engine_role_hint("godot", "both", str(only_web), fennara_installed=True)
    bare = _layout(tmp_path / "b", "game", addon=False)
    assert "open_editor" not in engine_role_hint("godot", "both", str(bare), fennara_installed=True)
    on_fennara = engine_role_hint("godot", "fennara", str(_layout(tmp_path / "c", "game")))
    assert "test -f game/scenes/main.tscn" in on_fennara


def test_a_bare_res_path_is_the_godot_folder(tmp_path):
    from glyph.builtin.tools import CodeSearchTool
    p = _layout(tmp_path, "game")
    (p / "scripts").mkdir()
    (p / "game" / "scripts").mkdir()
    t = CodeSearchTool()
    t.cwd = str(p)
    assert t._live_roots(["res://"])[0] == ["game"]
    assert t._live_roots(["res://scripts"])[0] == ["game/scripts"]


def test_the_godot_tool_takes_a_project_file_and_names_folders_from_the_working_dir(tmp_path):
    p = _layout(tmp_path, "games/a", "games/b")
    t = GodotTool(binary="/bin/godot")
    t.cwd = str(p)
    assert t._project("games/a/project.godot") == _real(p / "games" / "a")
    with pytest.raises(ValueError) as e:
        t._project("games")
    assert "games/a/" in str(e.value) and "games/b/" in str(e.value)


async def test_dev_env_status_and_stop_work_without_tmux_for_an_app_editor(tmp_path, monkeypatch):
    p, log = _server_setup(tmp_path, monkeypatch, ["game"], editor_running=True)

    async def fake_status(db, project_id, parts, **kw):
        return {"ok": True, "services": [{"name": "game/godot-editor", "state": "running"}]}

    async def fake_stop_env(db, project_id, parts, **kw):
        return {"ok": True, "stopped": ["game/godot-editor"]}
    monkeypatch.setattr("glyph.devenv.runner.environment_status", fake_status)
    monkeypatch.setattr("glyph.devenv.runner.stop_environment", fake_stop_env)
    assert (await server.devenv_status("p1"))["ok"] is True
    assert (await server.devenv_stop("p1"))["ok"] is True


# ── the recheck ────────────────────────────────────────────────────────────────────────────────────

async def test_start_does_not_open_a_second_editor_on_an_open_game(tmp_path, monkeypatch):
    from glyph.devenv import runner
    p = _layout(tmp_path, "game")
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/Applications/Godot.app/Contents/MacOS/Godot")
    monkeypatch.setattr("glyph.devenv.plan.editor_where", lambda: "app")
    launched = []

    async def run_command(argv, cwd, timeout=120):
        if argv and argv[0] == "ps":
            return f"4242 /Applications/Godot.app/Contents/MacOS/Godot --path {_real(p / 'game')} --editor\n"
        if argv and argv[0] == "tmux":
            return ""
        launched.append(argv)
        return ""

    class _Db:
        async def add_process(self, *a, **k):
            pass

        async def list_processes(self):
            return {"running": []}

    res = await runner._start_environment(_Db(), "p1", [("", str(p))], run_command=run_command,
                                          smoke=None, poll_interval=0.01, timeout_override=0.05)
    assert launched == []
    assert any(s["state"] == "running" for s in res["services"])


def test_an_editor_godot_restarted_itself_is_still_open():
    assert _editor_pids_from("601 /A/Godot --path /Users/x/p/game -e res://main.tscn", "/Users/x/p/game") == ["601"]


def test_two_long_tools_of_one_server_keep_two_names():
    from glyph.mcp.adapter import model_tool_name
    a = model_tool_name("my-long-integration-server", "get_repository_pull_request_review_comments_for_thread_alpha")
    b = model_tool_name("my-long-integration-server", "get_repository_pull_request_review_comments_for_thread_bravo")
    assert a != b and len(a) <= 64 and len(b) <= 64


def test_opening_the_project_file_in_another_app_is_not_launching_godot():
    from glyph.agent.engine_detect import opens_godot_app
    for cmd in ("open -a TextEdit game/project.godot", "open -e game/project.godot", "open -R game/project.godot"):
        assert opens_godot_app(cmd) is False, cmd
    assert opens_godot_app("env FOO=1 open -a Godot") is True


async def test_a_server_whose_game_is_gone_is_retired_even_when_nothing_is_derived(tmp_path, monkeypatch):
    gone = tmp_path / "was-a-game"
    gone.mkdir()
    mgr = _Mgr([{"name": server_name("p1"), "state": "connected", "cwd": str(gone), "project_id": "p1"}])
    monkeypatch.setattr(server, "mcp_manager", mgr)

    async def nothing(project_id):
        return []
    monkeypatch.setattr(provisioning, "_provisioned_mcp_configs_for", nothing)
    await provisioning._ensure_provisioned("p1")
    assert mgr.removed == [server_name("p1")]


async def test_a_part_server_keeps_its_trust_choice(tmp_path, monkeypatch):
    p = _layout(tmp_path, root_game=True)
    part = "uogame-multiplayer-client"
    monkeypatch.setitem(server.LLM_SETTINGS, "godot_backend", "both")
    monkeypatch.setitem(server.LLM_SETTINGS, "mcp_trust_overrides", {f"fennara:{'p1-long-id'[:8]}:{part}": False})
    monkeypatch.setitem(server.LLM_SETTINGS, "mcp_pin_overrides", {})
    monkeypatch.setattr("glyph.plugins.godot.provision.fennara_launcher", lambda: "/bin/fennara-mcp")

    async def parts(project_id):
        return [(part, str(p)), ("docs", str(tmp_path / "docs-elsewhere"))]
    monkeypatch.setattr(server, "_devenv_parts", parts)
    (cfg,) = await provisioning._provisioned_mcp_configs_for("p1-long-id")
    assert cfg.name != f"fennara:{'p1-long-id'[:8]}:{part}" and cfg.trusted is False
