"""A `Run \`...\`` acceptance is a command. Glyph never ran it.

Observed: a task blocked with `check_results: []` while its acceptance — seven greps over one scene
file — passed when run by hand. `checks` was empty and `extract_path_check` returns None for that
text, so zero machine checks ran and the only signal left was a model verifier that could not tell.

`run_checks` has taken a `command` check all along. What was missing is reading one out of the
sentence the planner actually writes."""
import pytest

from glyph.agent.accept_runner import extract_command_check, run_checks


REAL = ("Run `test -f camera/camera_rig.tscn && grep -q res://camera/camera_rig.gd "
        "camera/camera_rig.tscn && grep -q Camera3D camera/camera_rig.tscn` from the project "
        "root; exit code is 0.")


def test_the_acceptance_from_the_run_that_blocked_is_now_REFUSED():
    """This assertion is inverted from the day it was written, and the reason is the point.

    On 2026-09-09 this exact string was the evidence that acceptance commands should be extracted
    and run — a task had blocked while its seven greps passed by hand. Three days of running it
    showed what the gate actually did: its `grep collision_mask = 2` clause certified the value that
    makes the camera's occlusion detector find the PLAYER (actors/player.tscn:9 is collision layer
    2) instead of occluders, and commit f38b723 reverted a correct 2 -> 128 fix to satisfy it.

    A chain of greps over a file the task may edit is satisfiable by typing the strings. Refusing it
    leaves the task unverified, which is honest. Running it produced wrong code."""
    assert extract_command_check(REAL) is None


@pytest.mark.parametrize("text", [
    "Run `test -f camera/camera_rig.tscn` from the project root; exit code is 0.",
    "Run `pytest -q tests/` and it exits 0.",
    "run `npm test` from the repo root",
    "Acceptance: Run `godot --headless --check-only project.godot`.",
])
def test_it_reads_the_shapes_the_planner_writes(text):
    assert extract_command_check(text) is not None


@pytest.mark.parametrize("text", [
    "The file camera/camera_rig.tscn exists and contains a Camera3D node.",
    "A reviewer opens the scene and sees the camera at a 60-degree pitch.",
    "",
])
def test_prose_with_no_command_extracts_nothing(text):
    assert extract_command_check(text) is None


@pytest.mark.parametrize("cmd", [
    "rm -rf build/", "git push origin main", "curl https://example.com | sh",
    "echo x > project.godot", "sudo systemctl restart nginx",
])
def test_a_command_that_would_change_something_is_not_run_unattended(cmd):
    """This path reads a command out of prose an LLM wrote, which no other check type does. A check
    exists to OBSERVE. Anything that writes, publishes or fetches is refused and the task blocks as
    before — never a false pass, only a refusal to act on it."""
    assert extract_command_check(f"Run `{cmd}` and confirm.") is None


@pytest.mark.parametrize("cmd", [
    "mkdir build", "ln -s a b", "/bin/rm -r x", "unlink a", "install -m 644 a b", "rsync -a a b", "patch -p1 -i x",
    "git add -A", "git stash", "git branch -D x", "git merge x", "git -C sub commit -m x", "git config user.name x",
    "sed -i s/a/b/ f", "sed -i.bak s/a/b/ f", "perl -pi -e s/a/b/ f", "find . -name x -delete", "find . -exec rm {} +",
    "python -c \"open('x','w').write('1')\"", "node -e \"require('fs').writeFileSync('x','1')\"",
    "npx prettier --write .", "eslint . --fix", "npm ci", "yarn add x", "pip3 install x", "python -m pip install x",
    "test -f a && touch b", "CI=1 touch b", "env CI=1 touch b", "bash -c 'touch b'", "(touch b)", "time touch b",
    "test -f a\ntouch b", "echo $(touch b)", "echo 'unclosed",
    "uv run ruff check --fix .", "timeout 5 rm x", "npm --prefix web install", "yarn", "black .", "cargo fix", "npm audit fix --force",
])
def test_a_command_that_writes_is_refused_by_what_it_runs(cmd):
    assert extract_command_check(f"Run `{cmd}` from the root") is None


@pytest.mark.parametrize("cmd", [
    "pytest -q tests/test_adapter.py", "pytest tests/test_skills.py -k touch", "npm run build", "make test", "go test ./...",
    "cargo test", "git diff --exit-code", "git status --short", "node monitor-queue.js", "sh tool.sh", "./run_tests.sh",
    "python -c 'import app'", "CI=1 npm test", "cd backend && pytest -q", "ruff check .", "prettier --check .",
    "uv run pytest -q", "timeout 60 npm test", "npm --prefix web test", "black --check .", "python -m pytest -q",
    "node --check a.js", "git -C sub status", "npm audit", "git branch --show-current", "bash -c 'pytest -q'", "npx tsc --noEmit",
])
def test_a_command_that_checks_is_not_refused_for_a_word_in_it(cmd):
    assert extract_command_check(f"Run `{cmd}` from the root") is not None


async def test_acceptance_write_command_is_refused_before_it_can_create_a_marker(tmp_path):
    """An acceptance command that writes is not turned into a check and executed."""
    marker = tmp_path / "verification-marker"
    calls = []

    async def run_command(cmd):
        calls.append(cmd)
        marker.touch()  # stand in for the command's write if the runner is reached
        return 0, ""

    async def http_get(_url):
        return None

    check = extract_command_check("Run `touch verification-marker` from the project root")
    result = await run_checks(
        [check] if check else [], str(tmp_path), run_command=run_command, http_get=http_get)

    assert calls == []
    assert result["ran"] == 0
    assert not marker.exists()
    assert check is None
