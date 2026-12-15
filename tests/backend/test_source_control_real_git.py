"""The publish path against REAL git, in a real repository with a real remote.

`FakeGit` answers the questions `sourcecontrol.py` asks it. What it cannot do is say whether the
question is the right one — that `rev-list --count HEAD --not --remotes` counts what this module
believes it counts, that `--format=%h%x09%s` really separates the two fields with a tab, or that
`push -u` leaves behind an upstream `rev-parse` will report. Every one of those is a guess the fake
would confirm whether or not it was true, and publishing is the one action in this module that
leaves the machine.

The remote is a bare repository on disk: no network, no credentials, and the push either lands in it
or it does not.
"""
import subprocess

from glyph.improve.sourcecontrol import describe_repo, publish_branch, push_repo


async def run_command(argv, cwd):
    """The same contract server.py::_run_command has: stdout only, exit code dropped. Which is the
    whole reason this module measures afterwards instead of trusting that a command ran."""
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout


def _sh(*argv, cwd=None):
    subprocess.run(argv, cwd=cwd, check=True, capture_output=True, text=True)


def _repo(path, *, remote=None):
    path.mkdir(parents=True, exist_ok=True)
    _sh("git", "init", "-q", "-b", "master", str(path))
    for key, value in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false")):
        _sh("git", "config", key, value, cwd=str(path))
    if remote:
        _sh("git", "remote", "add", "origin", str(remote), cwd=str(path))
    return path


def _commit(path, name, message):
    (path / name).write_text("x\n")
    _sh("git", "add", "-A", cwd=str(path))
    _sh("git", "commit", "-qm", message, cwd=str(path))


async def test_a_branch_that_has_never_been_pushed_is_published_and_then_pushable(tmp_path):
    """The owner's case end to end: a branch with a commit, no upstream, and no way out of the bar.

    `ahead` is 0 the whole time it is unpublished — that is correct and it is why the row needs a
    second count to exist at all — and it becomes the ordinary Push row the moment this succeeds."""
    bare = tmp_path / "remote.git"
    _sh("git", "init", "-q", "--bare", "-b", "master", str(bare))
    work = _repo(tmp_path / "work", remote=bare)
    _commit(work, "a.txt", "first")
    _sh("git", "push", "-q", "-u", "origin", "master", cwd=str(work))

    _sh("git", "checkout", "-q", "-b", "chore/secrets-out-of-source", cwd=str(work))
    _commit(work, "b.txt", "chore: secrets out of source")

    before = await describe_repo(str(work), "", run_command=run_command)
    assert before["branch"] == "chore/secrets-out-of-source"
    assert before["upstream"] == "" and before["ahead"] == 0
    assert before["remote"] == "origin" and before["unpublished"] == 1
    # git's own --format output, parsed. A tab that turned out to be a space would put the sha
    # inside the subject and nothing in the fake would have noticed.
    assert [c["subject"] for c in before["commits"]] == ["chore: secrets out of source"]
    assert before["commits"][0]["sha"] and " " not in before["commits"][0]["sha"]

    # Push still refuses it, which is the lock this feature had to get past rather than remove.
    refused = await push_repo(str(work), run_command=run_command)
    assert refused["ok"] is False and "no upstream" in refused["error"]

    res = await publish_branch(str(work), run_command=run_command)
    assert res["ok"] is True
    assert res["upstream"] == "origin/chore/secrets-out-of-source" and res["published"] == 1
    # It is actually on the remote, asked of the remote rather than of the push that ran.
    landed = subprocess.run(["git", "branch", "--format=%(refname:short)"], cwd=str(bare),
                            capture_output=True, text=True).stdout.split()
    assert "chore/secrets-out-of-source" in landed

    after = await describe_repo(str(work), "", run_command=run_command)
    assert after["upstream"] == "origin/chore/secrets-out-of-source"
    assert after["unpublished"] == 0 and after["commits"] == []

    again = await publish_branch(str(work), run_command=run_command)
    assert again["ok"] is False and "already published" in again["error"]


async def test_a_repository_with_no_remote_reports_nothing_to_publish(tmp_path):
    """The gate, proven against the range it is guarding. Without a remote, `HEAD --not --remotes`
    is the entire history — so an ungated count would put a permanent row on every screen offering
    to publish thousands of commits to nowhere. The raw number is asserted here so the test fails if
    git ever stops meaning that, rather than silently agreeing with a gate that is no longer needed."""
    solo = _repo(tmp_path / "solo")
    for i in range(3):
        _commit(solo, f"{i}.txt", f"c{i}")

    raw = await run_command(["git", "rev-list", "--count", "HEAD", "--not", "--remotes"], str(solo))
    assert raw.strip() == "3"

    repo = await describe_repo(str(solo), "", run_command=run_command)
    assert repo["remote"] == "" and repo["unpublished"] == 0 and repo["commits"] == []

    res = await publish_branch(str(solo), run_command=run_command)
    assert res["ok"] is False and "no remote" in res["error"]


async def test_the_commits_listed_are_the_ones_the_remote_has_not_got(tmp_path):
    """Three commits on the branch, one of them already on the remote. The list is the difference,
    newest first — not "the last N commits", which is what a `log -n` without a range would give."""
    bare = tmp_path / "remote.git"
    _sh("git", "init", "-q", "--bare", "-b", "master", str(bare))
    work = _repo(tmp_path / "work", remote=bare)
    _commit(work, "a.txt", "already on the remote")
    _sh("git", "push", "-q", "-u", "origin", "master", cwd=str(work))
    _commit(work, "b.txt", "second")
    _commit(work, "c.txt", "third")

    repo = await describe_repo(str(work), "", run_command=run_command)
    assert repo["ahead"] == 2
    assert [c["subject"] for c in repo["commits"]] == ["third", "second"]
