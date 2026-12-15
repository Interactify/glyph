"""A project whose build lives one folder down still gets checked.

`detect_project_checks` looked for package.json (and the python/php markers) in the session's
working directory and nowhere else. Your session's working directory is `llmtest/cc`; the app is in
`cc/global-front/`. So NOTHING was auto-detected — which is why the planner wrote
`cd global-front && npm run build` into every check by hand, and why the four children of a split,
which had no hand-written check, had no machine signal at all.

Only when the root itself yields nothing: a repository that has its own package.json behaves
exactly as it did.
"""
import json

from glyph.agent.accept_runner import detect_project_checks


def _node(d, scripts):
    d.mkdir(parents=True, exist_ok=True)
    (d / "package.json").write_text(json.dumps({"scripts": scripts}))


def test_the_root_still_wins_when_it_is_a_project(tmp_path):
    _node(tmp_path, {"build": "vite build", "test": "vitest"})
    _node(tmp_path / "web", {"build": "tsc"})
    cmds = [c["cmd"] for c in detect_project_checks(str(tmp_path))]
    assert "npm test" in cmds and "npm run build" in cmds
    assert not any("cd " in c for c in cmds), "a normal repo is untouched"


def test_a_build_one_folder_down_is_found_and_run_there(tmp_path):
    _node(tmp_path / "global-front", {"build": "vite build"})
    cmds = [c["cmd"] for c in detect_project_checks(str(tmp_path))]
    assert cmds == ["cd global-front && npm run build"]


def test_the_check_says_where_it_ran(tmp_path):
    _node(tmp_path / "global-front", {"test": "vitest"})
    c = detect_project_checks(str(tmp_path))[0]
    assert "global-front" in c["name"], f"a failing check has to say which project: {c['name']}"


def test_a_python_project_one_folder_down_too(tmp_path):
    (tmp_path / "api").mkdir()
    (tmp_path / "api" / "pyproject.toml").write_text("[project]\nname='x'\n")
    assert [c["cmd"] for c in detect_project_checks(str(tmp_path))] == ["cd api && pytest -q"]


def test_two_projects_side_by_side_are_both_checked(tmp_path):
    _node(tmp_path / "frontend", {"build": "vite build"})
    _node(tmp_path / "admin", {"build": "tsc"})
    cmds = sorted(c["cmd"] for c in detect_project_checks(str(tmp_path)))
    assert cmds == ["cd admin && npm run build", "cd frontend && npm run build"]


def test_it_does_not_walk_into_the_places_that_would_make_it_useless(tmp_path):
    for junk in ("node_modules", ".git", "dist", "build", "venv", ".venv", "vendor"):
        _node(tmp_path / junk, {"build": "echo no"})
    assert detect_project_checks(str(tmp_path)) == []


def test_it_stops_at_one_level(tmp_path):
    """Cheap and predictable: a build three folders deep is the planner's job to name, not a
    search's job to find."""
    _node(tmp_path / "a" / "b", {"build": "vite build"})
    assert detect_project_checks(str(tmp_path)) == []


def test_a_folder_of_many_projects_does_not_become_a_build_farm(tmp_path):
    for i in range(9):
        _node(tmp_path / f"pkg{i}", {"build": "vite build"})
    found = detect_project_checks(str(tmp_path))
    assert 0 < len(found) <= 3, f"a gate that runs nine builds is not a gate: {len(found)}"


def test_nothing_anywhere_is_still_nothing(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "readme.md").write_text("hi")
    assert detect_project_checks(str(tmp_path)) == []


# --- the project's own suite, whatever it is called ------------------------------------------------
# Global Front's sub-agents wrote thirteen acceptance suites and a `verify:all` that runs them. The
# gate only knew `test`, so every task in the plan was judged by `npm run build` alone.

def _scripts(tmp_path, scripts):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": scripts}), encoding="utf-8")
    return [c["cmd"] for c in detect_project_checks(str(tmp_path))]


def test_a_suite_called_verify_all_is_run_when_there_is_no_test(tmp_path):
    cmds = _scripts(tmp_path, {"build": "vite build", "verify": "node a.mjs",
                               "verify:all": "npm run verify && node b.mjs"})
    assert "npm run verify:all" in cmds
    assert "npm run verify" not in cmds, "first match only — verify:all already runs it"
    assert "npm run build" in cmds


def test_a_real_test_script_still_wins(tmp_path):
    cmds = _scripts(tmp_path, {"test": "vitest run", "verify:all": "node all.mjs"})
    assert cmds == ["npm test"]


def test_npm_inits_placeholder_is_not_a_suite(tmp_path):
    cmds = _scripts(tmp_path, {"test": 'echo "Error: no test specified" && exit 1',
                               "verify": "node v.mjs"})
    assert cmds == ["npm run verify"]


def test_the_global_front_layout_one_folder_down(tmp_path):
    (tmp_path / "global-front").mkdir()
    (tmp_path / "global-front" / "package.json").write_text(json.dumps({"scripts": {
        "dev": "vite", "build": "vite build", "verify:all": "npm run verify"}}), encoding="utf-8")
    cmds = [c["cmd"] for c in detect_project_checks(str(tmp_path))]
    assert "cd global-front && npm run verify:all" in cmds
    assert "cd global-front && npm run build" in cmds
    assert not any("dev" in c for c in cmds), "a dev server never exits"
