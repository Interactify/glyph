# tests/backend/test_github_coauthor.py
"""Glyph's commits name the bot account as co-author — the way GitHub shows "Claude" on a commit —
so it is visible on GitHub what Glyph did. The address is the bot's noreply one (GitHub links it to
the account by its id), and with no bot configured there is no line at all."""
import os
import subprocess

import pytest

from glyph.github import coauthor


@pytest.fixture(autouse=True)
def _reset():
    coauthor.configure(None, None)
    yield
    coauthor.configure(None, None)


def test_no_bot_means_no_trailer():
    assert coauthor.trailer() == ""
    assert coauthor.with_trailer("fix: x") == "fix: x"
    assert coauthor.hook_env({}) == {}


def test_trailer_uses_the_bots_noreply_address():
    coauthor.configure("glyphy-bot", 32930355)
    assert coauthor.trailer() == (
        "Co-Authored-By: Glyph <32930355+glyphy-bot@users.noreply.github.com>")


@pytest.mark.parametrize("login,user_id", [("glyphy-bot", None), (None, 5), ("", 5),
                                           ("bad name", 5), ("x", "not-a-number")])
def test_half_an_identity_is_no_identity(login, user_id):
    # A noreply address without the id is not linked to the account, and one built from a login
    # that is not a GitHub login is not an address: neither may be written into a commit.
    coauthor.configure(login, user_id)
    assert coauthor.trailer() == ""


def test_with_trailer_appends_once_as_its_own_paragraph():
    coauthor.configure("glyphy-bot", 7)
    line = coauthor.trailer()
    assert coauthor.with_trailer("fix: x") == f"fix: x\n\n{line}"
    # an existing trailer block is extended, not split by a blank line
    assert coauthor.with_trailer("fix: x\n\nGlyph-Subagent: a1") == (
        f"fix: x\n\nGlyph-Subagent: a1\n{line}")
    once = coauthor.with_trailer("fix: x")
    assert coauthor.with_trailer(once) == once


def test_hook_env_appends_after_config_the_environment_already_carries():
    coauthor.configure("glyphy-bot", 7)
    env = coauthor.hook_env({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "a.b",
                             "GIT_CONFIG_VALUE_0": "c"})
    assert env["GIT_CONFIG_COUNT"] == "3"
    assert env["GIT_CONFIG_KEY_1"] == "hook.glyph-coauthor.event"
    assert env["GIT_CONFIG_VALUE_1"] == "prepare-commit-msg"
    assert env["GIT_CONFIG_KEY_2"] == "hook.glyph-coauthor.command"
    assert "GIT_CONFIG_KEY_0" not in env          # the existing entry is left as it is


def test_hook_env_ignores_a_count_that_is_not_a_number():
    coauthor.configure("glyphy-bot", 7)
    env = coauthor.hook_env({"GIT_CONFIG_COUNT": "nonsense"})
    assert env["GIT_CONFIG_COUNT"] == "2"
    assert env["GIT_CONFIG_KEY_0"] == "hook.glyph-coauthor.event"


# --- the hook itself, run by a real git -----------------------------------------------------------

def _git(cwd, *args, env=None):
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True,
                          check=True).stdout


def _repo(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Person")
    _git(repo, "config", "user.email", "person@example.com")
    return repo


def _agent_env():
    base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_")}
    return {**base, **coauthor.hook_env(base)}


def _commit(repo, name, msg, env=None, *extra):
    (repo / name).write_text(name)
    _git(repo, "add", name, env=env)
    _git(repo, "commit", "-q", "-m", msg, *extra, env=env)
    return _git(repo, "log", "-1", "--format=%B").strip()


def test_an_agent_commit_gets_the_line_even_with_no_verify_and_hooks_off(tmp_path):
    coauthor.configure("glyphy-bot", 7)
    repo = _repo(tmp_path)
    env = _agent_env()
    line = coauthor.trailer()
    assert _commit(repo, "a", "one", env).endswith(line)
    assert _commit(repo, "b", "two", env, "--no-verify").endswith(line)
    msg = _commit(repo, "c", "three\n\n" + line, env)
    assert msg.count(line) == 1                   # a model that wrote it itself gets no second one


def test_the_persons_own_hook_still_runs(tmp_path):
    coauthor.configure("glyphy-bot", 7)
    repo = _repo(tmp_path)
    hook = repo / ".git" / "hooks" / "prepare-commit-msg"
    hook.write_text('#!/bin/sh\necho "Own-Hook: ran" >> "$1"\n')
    hook.chmod(0o755)
    msg = _commit(repo, "a", "one", _agent_env())
    assert "Own-Hook: ran" in msg and coauthor.trailer() in msg


def test_replaying_the_persons_commit_does_not_claim_it(tmp_path):
    # A rebase or cherry-pick by the agent re-commits work somebody else wrote. Naming Glyph on it
    # would say Glyph wrote it — the line has to be true, so a replay is left alone.
    coauthor.configure("glyphy-bot", 7)
    repo = _repo(tmp_path)
    _commit(repo, "base", "base")
    _git(repo, "checkout", "-q", "-b", "side")
    _commit(repo, "theirs", "the person's commit")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "other", "other work")
    env = _agent_env()
    _git(repo, "cherry-pick", "side", env=env)
    assert coauthor.trailer() not in _git(repo, "log", "-1", "--format=%B")
    _git(repo, "checkout", "-q", "side", env=env)
    _git(repo, "rebase", "-q", "main", env=env)
    assert coauthor.trailer() not in _git(repo, "log", "-1", "--format=%B")


def test_a_failing_hook_never_blocks_the_commit(tmp_path):
    coauthor.configure("glyphy-bot", 7)
    repo = _repo(tmp_path)
    # A `git` whose interpret-trailers fails, and which is real git for all else. Through
    # GIT_EXEC_PATH, because git puts its exec path first on PATH for the hooks it runs.
    real = subprocess.run(["which", "git"], capture_output=True, text=True).stdout.strip()
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "git").write_text(f'#!/bin/sh\n[ "$1" = interpret-trailers ] && exit 3\n'
                              f'exec {real} "$@"\n')
    (shim / "git").chmod(0o755)
    env = _agent_env()
    env["GIT_EXEC_PATH"] = str(shim)
    msg = _commit(repo, "a", "one", env)
    assert msg == "one"                           # committed, without the line


def test_bot_login_with_suffix_is_accepted():
    from glyph.github import coauthor
    coauthor.configure("glyph-x[bot]", 123)
    try:
        assert coauthor.trailer() == "Co-Authored-By: Glyph <123+glyph-x[bot]@users.noreply.github.com>"
    finally:
        coauthor.configure(None, None)
