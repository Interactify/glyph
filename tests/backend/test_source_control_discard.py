"""Discard from the Changes tab, against REAL git: it takes only the files named, it can be undone
from the bar, and a path the browser made up discards nothing.

A Discard is a Set aside of just those files (`sourcecontrol.discard_files`), so the work survives a
wrong press. Each test checks the tree and the stash list git itself reports, not what the function
said it did."""
import subprocess

from glyph.improve.sourcecontrol import describe_repo, discard_files, file_diff, put_back


async def run_command(argv, cwd):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout


def _sh(*argv, cwd=None):
    return subprocess.run(argv, cwd=cwd, check=True, capture_output=True, text=True).stdout


def _repo(path):
    path.mkdir(parents=True, exist_ok=True)
    _sh("git", "init", "-q", "-b", "master", str(path))
    for key, value in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false")):
        _sh("git", "config", key, value, cwd=str(path))
    (path / "a.txt").write_text("one\ntwo\nthree\n")
    (path / "b.txt").write_text("keep\n")
    _sh("git", "add", "-A", cwd=str(path))
    _sh("git", "commit", "-qm", "init", cwd=str(path))
    return path


def _status(path):
    return _sh("git", "status", "--porcelain", "-uall", cwd=str(path))


async def test_discard_takes_only_the_named_file_and_put_back_returns_it(tmp_path):
    repo = _repo(tmp_path / "r")
    (repo / "a.txt").write_text("one\nTWO\nthree\n")
    (repo / "b.txt").write_text("mine, still being written\n")

    res = await discard_files(str(repo), ["a.txt"], run_command=run_command)
    assert res["ok"] is True and res["discarded"] == ["a.txt"]
    assert (repo / "a.txt").read_text() == "one\ntwo\nthree\n"              # back to what HEAD has
    assert (repo / "b.txt").read_text() == "mine, still being written\n"    # not this call's to take
    assert _status(repo).strip() == "M b.txt"

    # The bar lists it as a discard, by the files it took, with the token Put back needs.
    aside = (await describe_repo(str(repo), "", run_command=run_command))["set_aside"]
    assert [a["discarded"] for a in aside] == ["a.txt"]
    back = await put_back(str(repo), res["token"], run_command=run_command)
    assert back["ok"] is True
    assert (repo / "a.txt").read_text() == "one\nTWO\nthree\n"
    assert _sh("git", "stash", "list", cwd=str(repo)) == ""


async def test_a_new_file_is_discarded_too_and_comes_back(tmp_path):
    repo = _repo(tmp_path / "r")
    (repo / "new.txt").write_text("fresh\n")
    res = await discard_files(str(repo), ["new.txt"], run_command=run_command)
    assert res["ok"] is True
    assert not (repo / "new.txt").exists()
    await put_back(str(repo), res["token"], run_command=run_command)
    assert (repo / "new.txt").read_text() == "fresh\n"


async def test_a_path_with_no_change_discards_nothing(tmp_path):
    repo = _repo(tmp_path / "r")
    (repo / "a.txt").write_text("changed\n")
    res = await discard_files(str(repo), ["a.txt", "../../etc/passwd"], run_command=run_command)
    assert res["ok"] is False
    assert (repo / "a.txt").read_text() == "changed\n"
    assert _sh("git", "stash", "list", cwd=str(repo)) == ""
    assert (await discard_files(str(repo), [], run_command=run_command))["ok"] is False


async def test_a_plain_set_aside_is_not_read_as_a_discard(tmp_path):
    from glyph.improve.sourcecontrol import set_work_aside
    repo = _repo(tmp_path / "r")
    (repo / "a.txt").write_text("changed\n")
    assert (await set_work_aside(str(repo), run_command=run_command))["ok"] is True
    aside = (await describe_repo(str(repo), "", run_command=run_command))["set_aside"]
    assert [a["discarded"] for a in aside] == [""]


async def test_the_whole_file_comes_with_the_change_when_asked(tmp_path):
    repo = _repo(tmp_path / "r")
    (repo / "a.txt").write_text("".join(f"line {i}\n" for i in range(40)))
    _sh("git", "commit", "-qam", "forty", cwd=str(repo))
    (repo / "a.txt").write_text("".join(f"line {i}\n" if i != 20 else "CHANGED\n" for i in range(40)))
    short = await file_diff(str(repo), "a.txt", run_command=run_command)
    whole = await file_diff(str(repo), "a.txt", run_command=run_command, whole=True)
    assert " line 0\n" not in short["diff"]          # git's usual three lines of context
    assert " line 0\n" in whole["diff"] and " line 39\n" in whole["diff"]
    assert "-line 20\n" in whole["diff"] and "+CHANGED\n" in whole["diff"]
