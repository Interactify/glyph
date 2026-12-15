"""The shell and the python tool are no side door around the github tool.

`gh pr merge`, `gh issue close/reopen`, `gh pr close` and the `gh api` merge/state-PATCH forms are
refused — they would act as whoever `gh` is logged in as, outside this repository's rules. A shell
`git push` gets the same around-the-PR check as the tool's push.

`gh` and `git` are stubs on PATH for this whole module (memory red-first-guard-tests-run-the-attack):
a red run of these tests must never reach a real `gh` or a real `git push`.
"""
from __future__ import annotations

import os

import pytest

from glyph.tools.github_commands import GH_REFUSAL, code_gh_closing, gh_closing, git_pushes


@pytest.fixture(scope="module")
def _net_shims(tmp_path_factory):
    shims = tmp_path_factory.mktemp("bypass-shims")
    for name in ("gh", "git"):
        stub = shims / name
        stub.write_text(f"#!/bin/sh\necho 'test net: {name} is blocked here' >&2\nexit 97\n")
        stub.chmod(0o755)
    return str(shims)


@pytest.fixture(autouse=True)
def _never_real(monkeypatch, _net_shims):
    monkeypatch.setenv("PATH", f"{_net_shims}{os.pathsep}{os.environ.get('PATH', '')}")


CLOSING = [
    "gh pr merge 147 --squash",
    "gh pr merge --merge",
    "gh pr close 12",
    "gh issue close 12 --comment done",
    "gh issue reopen 12",
    "cd repo && gh issue close 12",
    "sh -c 'gh pr merge 7 --rebase'",
    "GH_TOKEN=x gh pr merge 7",
    "gh -R o/r pr merge 7",
    "gh api repos/o/r/pulls/7/merge -X PUT",
    "gh api -X PUT repos/o/r/pulls/7/merge",
    "gh api repos/o/r/merges -f base=beta -f head=fix",
    "gh api repos/o/r/issues/12 -X PATCH -f state=closed",
    "gh api --method PATCH repos/o/r/pulls/7 -f state=closed",
    "gh api repos/{owner}/{repo}/issues/12 -XPATCH -f state=closed",
]

HARMLESS = [
    "gh pr view 7",
    "gh pr list --state open",
    "gh issue view 12 --comments",
    "gh pr checks 7",
    "gh api repos/o/r/pulls/7",
    "gh api repos/o/r/issues/12/comments",
    'echo "gh pr merge 7"',
    'grep -rn "gh issue close" docs/',
    "git merge fix/x",
]


@pytest.mark.parametrize("command", CLOSING)
def test_closing_gh_commands_are_recognised(command):
    assert gh_closing(command)


@pytest.mark.parametrize("command", HARMLESS)
def test_reading_gh_commands_are_not(command):
    assert gh_closing(command) is None


@pytest.mark.parametrize("code,closing", [
    ('import subprocess\nsubprocess.run(["gh", "pr", "merge", "7", "--squash"])', True),
    ("import os\nos.system('gh issue close 12')", True),
    ('subprocess.run("gh api repos/o/r/issues/3 -X PATCH -f state=closed", shell=True)', True),
    ('subprocess.run(["gh", "pr", "view", "7"])', False),
    ('print("merge the PR with merge_pr")', False),
])
def test_python_code_is_read_for_the_same_commands(code, closing):
    assert bool(code_gh_closing(code)) is closing


async def _shell(command, cwd, **attrs):
    from glyph.tools.shell import ShellArgs, ShellTool
    sh = ShellTool()
    sh.cwd = str(cwd)
    for k, v in attrs.items():
        setattr(sh, k, v)
    return await sh.run(ShellArgs(command=command))


@pytest.mark.parametrize("command", CLOSING[:6])
async def test_the_shell_refuses_closing_gh_commands(command, tmp_path):
    res = await _shell(command, tmp_path)
    assert res["ok"] is False and res.get("denied") is True
    assert GH_REFUSAL in res["stderr"]


async def test_the_python_tool_refuses_closing_gh_commands(tmp_path):
    from glyph.builtin.tools import PythonArgs, PythonTool
    py = PythonTool()
    py.cwd = str(tmp_path)
    res = await py.run(PythonArgs(code='import subprocess\nsubprocess.run(["gh", "pr", "merge", "7"])'))
    assert res["ok"] is False and GH_REFUSAL in res["error"]


def test_the_refusal_is_the_ruled_text():
    assert GH_REFUSAL == ("use the github tool (merge_pr/close_issue) — it acts as Glyph's bot, "
                          "under this repo's rules")


# --- shell git push: the same around-the-PR check as the tool's push -------------------------

@pytest.mark.parametrize("command,expected", [
    ("git push origin beta", [("beta",)]),
    ("git push", [(None,)]),
    ("git push -u origin fix/x", [("fix/x",)]),
    ("git push origin HEAD:beta +local:main", [("HEAD:beta",), ("+local:main",)]),
    ("git push --force-with-lease origin beta", [("beta",)]),
    ("git push origin", [(None,)]),
    ("git -C sub push origin beta", [("beta",)]),
    ("git push --all origin", [("--all",)]),
    ("git push origin --delete old", []),
    ("git push --tags", []),
    ('echo "git push origin beta"', []),
    ("git fetch origin && git push origin beta", [("beta",)]),
])
def test_git_pushes_are_parsed(command, expected, tmp_path):
    got = [(spec,) for _cwd, spec in git_pushes(command, str(tmp_path))]
    assert got == expected


async def test_git_push_minus_c_runs_in_that_dir(tmp_path):
    (tmp_path / "sub").mkdir()
    [(cwd, _)] = git_pushes("git -C sub push origin beta", str(tmp_path))
    assert cwd == str(tmp_path / "sub")
    [(cwd, _)] = git_pushes("cd sub && git push origin beta", str(tmp_path))
    assert cwd == str(tmp_path / "sub")


async def test_the_shell_refuses_a_push_around_an_open_pr(tmp_path):
    asked = []

    async def guard(cwd, spec):
        asked.append((cwd, spec))
        return "refused: this push would put PR #147's head on 'beta' — merge it with merge_pr"
    res = await _shell("git merge fix/x && git push origin beta", tmp_path, push_guard=guard)
    assert res["ok"] is False and res.get("denied") is True and "merge_pr" in res["stderr"]
    assert asked == [(str(tmp_path), "beta")]


async def test_the_shell_lets_an_ordinary_push_through(tmp_path):
    async def guard(cwd, spec):
        return None
    res = await _shell("git push origin feature", tmp_path, push_guard=guard)
    assert not res.get("denied")                     # reaches the (stubbed) git


async def test_the_engine_push_guard_asks_the_repo_manager(tmp_path, monkeypatch):
    """The guard the engine wires: the registered repo that CONTAINS the push's directory, asked the
    same `pr_merged_around` question the tool's push asks."""
    from glyph.agent.github_gate import make_push_guard

    class Db:
        async def list_github_repos(self):
            return [{"slug": "o__r", "local_path": str(tmp_path / "clone")}]

    class Mgr:
        db = Db()
        asked = []

        async def pr_merged_around(self, slug, branch=None):
            self.asked.append((slug, branch))
            return {"number": 147, "head": "fix/x", "base": "beta"} if branch == "beta" else None
    (tmp_path / "clone" / "src").mkdir(parents=True)
    mgr = Mgr()
    guard = make_push_guard(lambda: mgr)
    said = await guard(str(tmp_path / "clone" / "src"), "beta")
    assert said and "#147" in said and "merge_pr" in said
    assert await guard(str(tmp_path / "clone"), "feature") is None
    assert await guard(str(tmp_path / "elsewhere"), "beta") is None      # not a registered repo
    assert mgr.asked == [("o__r", "beta"), ("o__r", "feature")]


def test_the_engine_wires_the_push_guard_into_every_shell():
    import inspect

    from glyph.agent import engine
    src = inspect.getsource(engine)
    assert src.count(".push_guard = ") >= 2           # the run's shell and every sub-agent's
