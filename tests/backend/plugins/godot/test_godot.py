"""GodotTool — exercised without a real Godot via a fake binary, plus pure (info/confinement) paths."""
import base64
import os
from pathlib import Path

import pytest

from glyph.plugins.godot.tool import GodotTool, GodotArgs


def _fake_godot(tmp_path: Path, body: str) -> str:
    """Write an executable shell script that stands in for the Godot binary."""
    p = tmp_path / "fake_godot.sh"
    p.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    p.chmod(0o755)
    return str(p)


def _fake_fennara(tmp_path: Path, body: str, name: str = "fake_fennara.sh") -> str:
    """Write an executable shell script that stands in for the `fennara` CLI."""
    p = tmp_path / name
    p.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    p.chmod(0o755)
    return str(p)


def _project(tmp_path: Path) -> Path:
    proj = tmp_path / "game"
    proj.mkdir()
    (proj / "project.godot").write_text(
        'config_version=5\n[application]\nconfig/name="My Game"\nrun/main_scene="res://main.tscn"\n',
        encoding="utf-8")
    (proj / "main.tscn").write_text('[gd_scene format=3]\n[node name="Main" type="Node2D"]\n', encoding="utf-8")
    (proj / "scripts").mkdir()
    (proj / "scripts" / "player.gd").write_text("extends Node\n", encoding="utf-8")
    return proj


def _project_with_fennara_autoload(tmp_path: Path) -> Path:
    """A project like `_project`, but with the Fennara dev-addon autoload entry that
    `fennara prepare-export` exists to strip before a real export."""
    proj = _project(tmp_path)
    cfg = proj / "project.godot"
    cfg.write_text(
        cfg.read_text(encoding="utf-8") +
        '\n[autoload]\n\n_fennara_game_capture="*res://addons/fennara/runtime/game_capture_helper.gd"\n',
        encoding="utf-8")
    return proj


# I5: the tool description must explain each action AND still carry the Fennara note — an
# earlier fix (5306a0d) dropped the per-action explanations while adding the Fennara note, and
# under the default "both" backend the SKILL only describes the Fennara loop, so the CLI actions'
# only explanation left is this description.
def test_description_explains_every_action_and_still_names_the_fennara_narrowing():
    desc = GodotTool.description
    for action in ("check", "run", "script", "export", "info", "render"):
        assert action in desc
    assert "fast correctness" in desc          # check
    assert "print() output" in desc            # run
    assert "SEE it" in desc                    # render
    assert "Fennara" in desc and "export and open_editor are available" in desc


async def test_godot_info_parses_project(tmp_path):
    proj = _project(tmp_path)
    tool = GodotTool()
    tool.cwd = str(proj)
    res = await tool.run(GodotArgs(action="info"))
    assert res["ok"] is True
    assert res["name"] == "My Game"
    assert res["main_scene"] == "res://main.tscn"
    assert "main.tscn" in res["scenes"]
    assert "scripts/player.gd" in res["scripts"]


async def test_godot_binary_not_found_is_graceful(tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.plugins.godot.tool.default_binary", lambda: None)
    tool = GodotTool()
    tool.cwd = str(tmp_path)
    res = await tool.run(GodotArgs(action="run"))
    assert res["ok"] is False and "not found" in res["error"].lower()


async def test_godot_confines_path_to_working_dir(tmp_path):
    tool = GodotTool()
    tool.cwd = str(tmp_path / "inside")
    (tmp_path / "inside").mkdir()
    res = await tool.run(GodotArgs(action="info", path=".."))
    assert res["ok"] is False and "outside" in res["error"].lower()


async def test_godot_run_captures_output(tmp_path):
    proj = _project(tmp_path)
    tool = GodotTool()
    tool.cwd = str(proj)
    tool.binary = _fake_godot(tmp_path, 'echo "MARKER_RUN_OK"; exit 0')
    res = await tool.run(GodotArgs(action="run", frames=2))
    assert res["ok"] is True
    assert "MARKER_RUN_OK" in res["output"]
    assert res["errors"] == []


async def test_godot_check_reports_errors(tmp_path):
    proj = _project(tmp_path)
    tool = GodotTool()
    tool.cwd = str(proj)
    tool.binary = _fake_godot(tmp_path, 'echo "SCRIPT ERROR: boom" 1>&2; exit 1')
    res = await tool.run(GodotArgs(action="check"))
    assert res["ok"] is False
    assert res["failures"] and any("SCRIPT ERROR" in " ".join(f["errors"]) for f in res["failures"])


@pytest.mark.parametrize("use_working_dir", [False, True], ids=["project-relative", "working-directory-relative"])
async def test_godot_check_of_one_script_uses_its_containing_project(tmp_path, use_working_dir):
    proj = _project(tmp_path)
    args_log = tmp_path / "godot_args"
    tool = GodotTool()
    tool.cwd = str(tmp_path if use_working_dir else proj)
    path = "game/scripts/player.gd" if use_working_dir else "scripts/player.gd"
    tool.binary = _fake_godot(tmp_path, f'printf "%s\\n" "$@" > "{args_log}"; exit 0')

    res = await tool.run(GodotArgs(action="check", path=path))

    assert res["ok"] is True
    assert res["checked"] == 1
    assert args_log.read_text(encoding="utf-8").splitlines() == [
        "--headless", "--path", str(proj), "--check-only", "--script",
        str(proj / "scripts" / "player.gd"),
    ]


@pytest.mark.parametrize("path", ["scripts/player.gd", "res://scripts/player.gd", "game/scripts/player.gd"])
@pytest.mark.parametrize("through_link", [False, True], ids=["folder", "symlink"])
async def test_godot_check_finds_a_script_however_it_is_named(tmp_path, path, through_link):
    """The game sits one folder down; the tool's own description gives paths from the game's folder."""
    (tmp_path / "work").mkdir()
    proj = _project(tmp_path / "work")
    (tmp_path / "link").symlink_to(tmp_path / "work")
    args_log = tmp_path / "godot_args"
    tool = GodotTool()
    tool.cwd = str(tmp_path / ("link" if through_link else "work"))
    tool.binary = _fake_godot(tmp_path, f'printf "%s\\n" "$@" > "{args_log}"; echo "SCRIPT ERROR: x"; exit 1')
    res = await tool.run(GodotArgs(action="check", path=path))
    assert [f["file"] for f in res["failures"]] == ["scripts/player.gd"]
    args = args_log.read_text(encoding="utf-8").splitlines()
    assert args[2] == str(proj.resolve()) and args[-1] == str((proj / "scripts" / "player.gd").resolve())


async def test_godot_check_says_when_the_script_is_not_there(tmp_path):
    tool = GodotTool()
    tool.cwd = str(_project(tmp_path))
    tool.binary = _fake_godot(tmp_path, "exit 0")
    res = await tool.run(GodotArgs(action="check", path="scripts/typo.gd"))
    assert res["ok"] is False and "scripts/typo.gd" in res["error"]


async def test_godot_render_returns_screenshot_b64(tmp_path):
    proj = _project(tmp_path)
    tool = GodotTool()
    tool.cwd = str(proj)
    # the fake "renderer" writes bytes to the path the tool asked for via GLYPH_RENDER_OUT
    tool.binary = _fake_godot(tmp_path, 'printf "PNGBYTES" > "$GLYPH_RENDER_OUT"; exit 0')
    res = await tool.run(GodotArgs(action="render", scene="res://main.tscn", frames=2))
    assert res["ok"] is True
    assert base64.b64decode(res["screenshot_b64"]) == b"PNGBYTES"
    # temp artifacts are cleaned up
    assert not list((proj / ".glyph_tmp").glob("__render_*.png"))
    assert not list((proj / ".glyph_tmp").glob("__cap_*.gd"))


async def test_a_restricted_godot_tool_refuses_check_and_names_the_replacement(tmp_path):
    tool = GodotTool()
    tool.cwd = str(tmp_path)
    tool.allowed_actions = {"export"}
    res = await tool.run(GodotArgs(action="check"))
    assert res["ok"] is False
    assert "script_diagnostics" in res["error"]


async def test_a_restricted_godot_tool_still_exports(tmp_path):
    tool = GodotTool()
    tool.cwd = str(tmp_path)
    tool.allowed_actions = {"export"}
    res = await tool.run(GodotArgs(action="export", preset="Mac"))
    # Reaches the real code path (and fails on a missing project/binary, not on the gate).
    assert "script_diagnostics" not in str(res.get("error", ""))


async def test_an_unrestricted_godot_tool_is_unchanged(tmp_path):
    tool = GodotTool()
    tool.cwd = str(tmp_path)
    assert tool.allowed_actions is None


# ---- export vs. the Fennara dev-addon autoload -----------------------------
#
# Fennara's `prepare-export` strips its `_fennara_game_capture` autoload from project.godot
# before a real export so the shipped build never carries the dev-only addon. Glyph's export
# path must call it, then restore the user's project.godot byte-for-byte no matter what
# happens next — the editor is very likely open on that same file while this runs.

async def test_export_removes_fennara_autoload_and_restores_it_after_success(tmp_path, monkeypatch):
    proj = _project_with_fennara_autoload(tmp_path)
    cfg = proj / "project.godot"
    original = cfg.read_bytes()

    marker = tmp_path / "prepare_export_called"
    fake_fennara = _fake_fennara(tmp_path, f'''
touch "{marker}"
proj="$3"
grep -v _fennara_game_capture "$proj/project.godot" > "$proj/project.godot.tmp"
mv "$proj/project.godot.tmp" "$proj/project.godot"
exit 0
''')
    monkeypatch.setattr("glyph.plugins.godot.tool.fennara_cli", lambda: fake_fennara)

    tool = GodotTool()
    tool.cwd = str(proj)
    tool.binary = _fake_godot(tmp_path, 'touch "$6"; exit 0')
    res = await tool.run(GodotArgs(action="export", preset="Mac", output="build/game.zip"))

    assert marker.exists(), "fennara prepare-export was never invoked"
    assert res["ok"] is True
    assert "fennara_autoload" in res
    assert "removed" in res["fennara_autoload"].lower()
    assert cfg.read_bytes() == original, "project.godot must be byte-identical after the build"


async def test_export_failure_still_restores_the_autoload(tmp_path, monkeypatch):
    proj = _project_with_fennara_autoload(tmp_path)
    cfg = proj / "project.godot"
    original = cfg.read_bytes()

    fake_fennara = _fake_fennara(tmp_path, '''
proj="$3"
grep -v _fennara_game_capture "$proj/project.godot" > "$proj/project.godot.tmp"
mv "$proj/project.godot.tmp" "$proj/project.godot"
exit 0
''')
    monkeypatch.setattr("glyph.plugins.godot.tool.fennara_cli", lambda: fake_fennara)

    tool = GodotTool()
    tool.cwd = str(proj)
    # The Godot export itself fails (nonzero exit, no output produced).
    tool.binary = _fake_godot(tmp_path, 'exit 1')
    res = await tool.run(GodotArgs(action="export", preset="Mac", output="build/game.zip"))

    assert res["ok"] is False
    assert cfg.read_bytes() == original, "a failed export must not leave project.godot mutated"


async def test_export_timeout_still_restores_the_autoload(tmp_path, monkeypatch):
    proj = _project_with_fennara_autoload(tmp_path)
    cfg = proj / "project.godot"
    original = cfg.read_bytes()

    fake_fennara = _fake_fennara(tmp_path, '''
proj="$3"
grep -v _fennara_game_capture "$proj/project.godot" > "$proj/project.godot.tmp"
mv "$proj/project.godot.tmp" "$proj/project.godot"
exit 0
''')
    monkeypatch.setattr("glyph.plugins.godot.tool.fennara_cli", lambda: fake_fennara)

    tool = GodotTool()
    tool.cwd = str(proj)
    # The Godot export hangs well past the timeout, forcing the _launch() kill path.
    tool.binary = _fake_godot(tmp_path, 'sleep 5; exit 0')
    res = await tool.run(GodotArgs(action="export", preset="Mac", output="build/game.zip", timeout_sec=1))

    assert res["ok"] is False
    assert res["timed_out"] is True
    assert cfg.read_bytes() == original, "a timed-out export must not leave project.godot mutated"


async def test_export_without_fennara_autoload_is_unchanged(tmp_path, monkeypatch):
    proj = _project(tmp_path)  # no autoload entry
    cfg = proj / "project.godot"
    original = cfg.read_bytes()

    def _boom():
        raise AssertionError("fennara_cli() must not be consulted when there is no autoload to remove")
    monkeypatch.setattr("glyph.plugins.godot.tool.fennara_cli", _boom)

    tool = GodotTool()
    tool.cwd = str(proj)
    tool.binary = _fake_godot(tmp_path, 'touch "$6"; exit 0')
    res = await tool.run(GodotArgs(action="export", preset="Mac", output="build/game.zip"))

    assert res["ok"] is True
    assert "fennara_autoload" not in res
    assert cfg.read_bytes() == original


async def test_export_when_prepare_export_fails_still_exports_with_autoload_left_in_place(tmp_path, monkeypatch):
    proj = _project_with_fennara_autoload(tmp_path)
    cfg = proj / "project.godot"
    original = cfg.read_bytes()

    # The realistic failure: prepare-export rewrites project.godot and THEN errors on some
    # later step. A fake that never touches the file would make the byte-identity assertion
    # below trivially true even with the restore code deleted — this version actually mutates
    # the file first, so restoring it afterwards is the only way the assertion can pass.
    fake_fennara = _fake_fennara(tmp_path, '''
proj="$3"
grep -v _fennara_game_capture "$proj/project.godot" > "$proj/project.godot.tmp"
mv "$proj/project.godot.tmp" "$proj/project.godot"
echo "boom" 1>&2
exit 1
''')
    monkeypatch.setattr("glyph.plugins.godot.tool.fennara_cli", lambda: fake_fennara)

    tool = GodotTool()
    tool.cwd = str(proj)
    tool.binary = _fake_godot(tmp_path, 'touch "$6"; exit 0')
    res = await tool.run(GodotArgs(action="export", preset="Mac", output="build/game.zip"))

    # An export that ships the addon beats no export at all.
    assert res["ok"] is True
    assert "fennara_autoload" in res
    assert "left in place" in res["fennara_autoload"]
    assert cfg.read_bytes() == original


async def test_export_when_prepare_export_launch_raises_still_exports_with_autoload_left_in_place(tmp_path, monkeypatch):
    """A raised exception from the `_launch` call (e.g. GLYPH_FENNARA_CLI pointed at a
    non-executable file -> PermissionError) must be treated as failure, not success. A prior
    bug set `prc = None` in the except branch, and `None in (0, None)` is True, so the
    exception silently fell into the "removed" success branch while prepare-export never ran
    and the autoload was still in the file."""
    proj = _project_with_fennara_autoload(tmp_path)
    cfg = proj / "project.godot"
    original = cfg.read_bytes()

    monkeypatch.setattr("glyph.plugins.godot.tool.fennara_cli", lambda: "/does/not/matter")

    real_launch = GodotTool._launch

    async def fake_launch(self, cmd, timeout, env=None):
        if cmd and cmd[0] == "/does/not/matter":
            raise PermissionError("[Errno 13] Permission denied: '/does/not/matter'")
        return await real_launch(self, cmd, timeout, env)

    monkeypatch.setattr(GodotTool, "_launch", fake_launch)

    tool = GodotTool()
    tool.cwd = str(proj)
    tool.binary = _fake_godot(tmp_path, 'touch "$6"; exit 0')
    res = await tool.run(GodotArgs(action="export", preset="Mac", output="build/game.zip"))

    assert res["ok"] is True
    assert "fennara_autoload" in res
    assert "left in place" in res["fennara_autoload"], res["fennara_autoload"]
    assert cfg.read_bytes() == original


async def test_export_when_fennara_cli_missing_still_exports_with_autoload_left_in_place(tmp_path, monkeypatch):
    proj = _project_with_fennara_autoload(tmp_path)
    cfg = proj / "project.godot"
    original = cfg.read_bytes()

    monkeypatch.setattr("glyph.plugins.godot.tool.fennara_cli", lambda: None)

    tool = GodotTool()
    tool.cwd = str(proj)
    tool.binary = _fake_godot(tmp_path, 'touch "$6"; exit 0')
    res = await tool.run(GodotArgs(action="export", preset="Mac", output="build/game.zip"))

    assert res["ok"] is True
    assert "fennara_autoload" in res
    assert "left in place" in res["fennara_autoload"]
    assert cfg.read_bytes() == original


async def test_fennara_cli_env_override_wins(tmp_path, monkeypatch):
    from glyph.plugins.godot.tool import fennara_cli
    fake = tmp_path / "my_fennara"
    fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("GLYPH_FENNARA_CLI", str(fake))
    assert fennara_cli() == str(fake)


async def test_fennara_cli_absent_everywhere_returns_none(tmp_path, monkeypatch):
    from glyph.plugins.godot.tool import fennara_cli
    monkeypatch.delenv("GLYPH_FENNARA_CLI", raising=False)
    monkeypatch.setattr("glyph.plugins.godot.tool.shutil.which", lambda name: None)
    # Point the platform-specific lookup at an empty fake home so it can't find a REAL Fennara
    # install on the machine running the test.
    fake_home = tmp_path / "empty_home"
    fake_home.mkdir()
    monkeypatch.setattr("glyph.plugins.godot.tool.Path.home", staticmethod(lambda: fake_home))
    monkeypatch.setenv("LOCALAPPDATA", str(fake_home))
    assert fennara_cli() is None
