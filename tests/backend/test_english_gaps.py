"""The English check's second round: Glyph's own GitHub text, commits through the python tool,
`git merge -m`, `git tag -m/-a`, and an unreadable `-F` file.

`gh` and `git` are stubs on PATH (memory red-first-guard-tests-run-the-attack); the RepoManager
tests drive a recording runner and never reach a real binary.
"""
from __future__ import annotations

import os

import pytest
import pytest_asyncio

from glyph.github import manager as manager_mod
from glyph.github.manager import RepoManager
from glyph.persistence.db import Database
from glyph.tools.english_check import ENGLISH_REFUSAL, commit_messages, english_refusal

DANISH = ("Jeg har kigget på fejlen, og den skyldes at datoen tolkes som UTC, så datoer nær "
          "midnat bliver forskudt en dag. Jeg retter det i parseren.")
DANISH_TITLE = "Datoer nær midnat bliver forskudt en dag"
ENGLISH = ("The date is parsed as UTC, so dates near midnight shift by a day. The fix makes the "
           "parser use the configured time zone and adds a regression test.")


@pytest.fixture(scope="module")
def _net_shims(tmp_path_factory):
    shims = tmp_path_factory.mktemp("gaps-shims")
    for name in ("gh", "git"):
        stub = shims / name
        stub.write_text(f"#!/bin/sh\necho 'test net: {name} is blocked here' >&2\nexit 97\n")
        stub.chmod(0o755)
    return str(shims)


@pytest.fixture(autouse=True)
def _never_real(monkeypatch, _net_shims):
    monkeypatch.setenv("PATH", f"{_net_shims}{os.pathsep}{os.environ.get('PATH', '')}")

    async def _refuse(program, args, cwd, env):
        raise AssertionError(f"a test reached the real runner: {program} {args!r}")
    monkeypatch.setattr(manager_mod, "_default_runner", _refuse)
    monkeypatch.setattr(manager_mod, "gh_available", lambda: True)


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class Runner:
    def __init__(self):
        self.calls = []

    async def __call__(self, program, args, cwd, env):
        self.calls.append((program, list(args)))
        return 0, "https://github.com/o/r/issues/1\n", ""

    def gh(self, *prefix):
        return [a for p, a in self.calls if p == "gh" and a[: len(prefix)] == list(prefix)]


async def _mgr(db, tmp_path, runner):
    await db.add_github_repo("o__r", "https://github.com/o/r", str(tmp_path), "main")
    return RepoManager(db, token_getter=lambda: "t", workspace=str(tmp_path / "ws"), runner=runner)


def _flag(argv, flag):
    return argv[argv.index(flag) + 1]


# --- Glyph's own GitHub text ------------------------------------------------------------------

async def test_an_issue_glyph_files_is_english(db, tmp_path):
    r = Runner()
    mgr = await _mgr(db, tmp_path, r)
    body = f"## Finding\n\n{DANISH}\n\n```\nfejl: dato forskudt\n```\n\nFiled by Glyph's autopilot."
    await mgr.create_issue("o__r", DANISH_TITLE, body, labels=["glyph"])
    [argv] = r.gh("issue", "create")
    title, sent = _flag(argv, "--title"), _flag(argv, "--body")
    assert title != DANISH_TITLE and english_refusal(title) is None
    assert DANISH not in sent and "Filed by Glyph's autopilot." in sent
    assert "fejl: dato forskudt" in sent                 # code is evidence, kept as it was
    assert "## Finding" in sent


async def test_a_pr_glyph_opens_is_english(db, tmp_path):
    r = Runner()
    mgr = await _mgr(db, tmp_path, r)
    await mgr.open_pr("o__r", DANISH_TITLE, DANISH, base="main", head="improve/fix-1")
    [argv] = r.gh("pr", "create")
    assert _flag(argv, "--title") != DANISH_TITLE and DANISH not in _flag(argv, "--body")


async def test_glyphs_comments_are_english(db, tmp_path):
    r = Runner()
    mgr = await _mgr(db, tmp_path, r)
    await mgr.comment_issue("o__r", 3, DANISH)
    await mgr.close_issue("o__r", 3, comment=DANISH)
    assert DANISH not in _flag(r.gh("issue", "comment")[0], "--body")
    assert DANISH not in _flag(r.gh("issue", "close")[0], "--comment")


async def test_english_text_is_sent_unchanged(db, tmp_path):
    r = Runner()
    mgr = await _mgr(db, tmp_path, r)
    await mgr.create_issue("o__r", "Dates shift by a day near midnight", ENGLISH)
    [argv] = r.gh("issue", "create")
    assert _flag(argv, "--title") == "Dates shift by a day near midnight"
    assert _flag(argv, "--body") == ENGLISH


# --- git merge -m, git tag -m/-a --------------------------------------------------------------

@pytest.mark.parametrize("command,expected", [
    ('git merge --no-ff -m "Merge the login fix" fix/x', ["Merge the login fix"]),
    ("git merge fix/x", []),
    ('git tag -a v1.2 -m "Release with the login fix"', ["Release with the login fix"]),
    ("git tag -am 'Release notes' v1", ["Release notes"]),
    ("git tag v1.2", []),
    ("git tag -F notes.txt v1", None),                     # unreadable: marked, below
])
def test_merge_and_tag_messages_are_found(command, expected, tmp_path):
    from glyph.tools.english_check import is_unreadable
    got = commit_messages(command, str(tmp_path))
    if expected is None:
        assert len(got) == 1 and is_unreadable(got[0])
    else:
        assert got == expected


async def _shell(command, cwd):
    from glyph.tools.shell import ShellArgs, ShellTool
    sh = ShellTool()
    sh.cwd = str(cwd)
    return await sh.run(ShellArgs(command=command))


@pytest.mark.parametrize("command", [
    f'git merge --no-ff -m "{DANISH}" fix/x',
    f'git tag -a v1 -m "{DANISH}"',
])
async def test_the_shell_refuses_merge_and_tag_messages_not_in_english(command, tmp_path):
    res = await _shell(command, tmp_path)
    assert res["ok"] is False and res.get("denied") and ENGLISH_REFUSAL in res["stderr"]


# --- an unreadable -F file is refused, never passed unread ------------------------------------

@pytest.mark.parametrize("command", ["git commit -F missing.txt", "git commit --file=nowhere/m.txt",
                                     "printf 'x' | git commit -F -"])
async def test_an_unreadable_message_file_is_refused(command, tmp_path):
    res = await _shell(command, tmp_path)
    assert res["ok"] is False and res.get("denied") is True
    assert "could not read" in res["stderr"]


# --- commits through the python tool ----------------------------------------------------------

@pytest.mark.parametrize("code", [
    f'import subprocess\nsubprocess.run(["git", "commit", "-m", "{DANISH}"])',
    f"import os\nos.system('git commit -am \"{DANISH}\"')",
    f'import subprocess\nsubprocess.run(["git", "merge", "-m", "{DANISH}", "fix/x"])',
])
async def test_the_python_tool_refuses_a_commit_not_in_english(code, tmp_path):
    from glyph.builtin.tools import PythonArgs, PythonTool
    py = PythonTool()
    py.cwd = str(tmp_path)
    res = await py.run(PythonArgs(code=code))
    assert res["ok"] is False and ENGLISH_REFUSAL in res["error"]


async def test_the_python_tool_lets_an_english_commit_through_the_check(tmp_path):
    from glyph.builtin.tools import PythonArgs, PythonTool
    py = PythonTool()
    py.cwd = str(tmp_path)
    code = f'print(["git", "commit", "-m", "{ENGLISH}"])'      # prints; runs no git
    res = await py.run(PythonArgs(code=code))
    assert res["ok"] is True
