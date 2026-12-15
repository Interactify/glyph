"""The project's working line: which branch autopilot works on.

A shift that merges each fix straight into the default branch gives the user no place to test the
accumulated work before it reaches production. Nominating a line — `beta` — moves only where the
fixes land: they are still cut one at a time, still gated, still reviewed as their own PR.

The line is one name across a project that may be several repositories, so two things have to be
visible per repository: whether the branch is even there, and how far it has run ahead of the
default branch. A release line nobody merges back is the failure mode this feature invites, and it
is invisible unless something counts it.
"""
from glyph.improve.work_branch import create_work_branch, work_branch_status

PARTS = [("api", "/repo/api"), ("web", "/repo/web")]


def _rc(*, has_line=("api", "web"), ahead=None, default="main"):
    ahead = ahead or {}
    calls = []
    made = set()          # a branch this fake was asked to create now exists, as git's would

    async def run(argv, cwd):
        calls.append((argv, cwd))
        part = cwd.rsplit("/", 1)[-1]
        if argv[:2] == ["git", "branch"]:
            made.add((part, argv[2]))
            return ""
        if argv[:2] == ["git", "rev-parse"] and "--verify" in argv:
            return "abc\n" if (part in has_line or (part, argv[-1]) in made) else ""
        if argv[:3] == ["git", "rev-list", "--count"]:
            return f"{ahead.get(part, 0)}\n"
        if argv[:2] == ["git", "symbolic-ref"]:
            return f"refs/remotes/origin/{default}\n"
        return ""
    run.calls = calls
    return run


async def test_status_reports_each_repository_separately():
    rows = await work_branch_status(PARTS, "beta", run_command=_rc(has_line=("api",),
                                                                   ahead={"api": 3}))
    by = {r["part"]: r for r in rows}
    assert by["api"]["exists"] is True and by["api"]["ahead"] == 3
    assert by["web"]["exists"] is False and by["web"]["ahead"] == 0


async def test_no_line_reports_nothing_rather_than_guessing():
    assert await work_branch_status(PARTS, "", run_command=_rc()) == []


async def test_creating_the_line_branches_it_off_the_default():
    run = _rc(has_line=())
    res = await create_work_branch("/repo/api", "beta", run_command=run)
    assert res["ok"] is True
    assert (["git", "branch", "beta", "origin/main"], "/repo/api") in run.calls


async def test_creating_a_line_that_already_exists_is_not_an_error():
    run = _rc(has_line=("api",))
    res = await create_work_branch("/repo/api", "beta", run_command=run)
    assert res["ok"] is True and res["created"] is False
    assert not any(a[:2] == ["git", "branch"] for a, _ in run.calls)


# A line that exists only in the local clone is useless: the PR targets a base GitHub has never
# heard of, and `gh` answers "Base ref must be a branch". Observed live — four repositories had a
# local `beta`, origin had none, and the first fix to reach delivery could not open its PR.

async def test_status_says_whether_the_line_reached_the_remote():
    async def run(argv, cwd):
        if argv[:2] == ["git", "symbolic-ref"]:
            return "refs/remotes/origin/main\n"
        if argv[:2] == ["git", "rev-parse"] and "--verify" in argv:
            return "" if argv[-1] == "origin/beta" else "abc\n"   # local yes, remote no
        if argv[:3] == ["git", "rev-list", "--count"]:
            return "0\n"
        return ""
    rows = await work_branch_status([("api", "/repo/api")], "beta", run_command=run)
    assert rows[0]["exists"] is True
    assert rows[0]["on_remote"] is False


# Glyph pushes over an HTTPS URL rather than the named remote, deliberately, so a user's own SSH
# `origin` is left untouched (github/manager.py `_push_target`). git only writes a remote-tracking
# ref when you push to a REMOTE, so that path never creates `refs/remotes/origin/<line>` — and a
# status that reads only the tracking ref calls a branch missing that is sitting on GitHub. Observed
# live: four repositories pushed, local sha == remote sha in every one, and the panel still said
# "not on GitHub" with a Push it button that could not change its mind.

async def test_a_missing_tracking_ref_falls_back_to_asking_the_remote():
    asked = []

    async def run(argv, cwd):
        if argv[:2] == ["git", "symbolic-ref"]:
            return "refs/remotes/origin/main\n"
        if argv[:2] == ["git", "ls-remote"]:
            asked.append(argv[-1])
            return "781fe374\trefs/heads/beta\n"
        if argv[:2] == ["git", "rev-parse"] and "--verify" in argv:
            return "" if argv[-1] == "origin/beta" else "abc\n"
        if argv[:3] == ["git", "rev-list", "--count"]:
            return "0\n"
        return ""
    rows = await work_branch_status([("api", "/repo/api")], "beta", run_command=run)
    assert rows[0]["on_remote"] is True
    assert asked == ["beta"]


async def test_the_remote_is_not_asked_when_the_tracking_ref_answers():
    asked = []

    async def run(argv, cwd):
        if argv[:2] == ["git", "symbolic-ref"]:
            return "refs/remotes/origin/main\n"
        if argv[:2] == ["git", "ls-remote"]:
            asked.append(argv[-1])
            return ""
        if argv[:2] == ["git", "rev-parse"] and "--verify" in argv:
            return "abc\n"                       # both the line and its tracking ref exist
        if argv[:3] == ["git", "rev-list", "--count"]:
            return "0\n"
        return ""
    rows = await work_branch_status([("api", "/repo/api")], "beta", run_command=run)
    assert rows[0]["on_remote"] is True
    assert asked == [], "no network call when the clone already knows"


# `ahead` is the whole reason the counter exists — a release line nobody merges back is invisible
# otherwise. Counting local refs makes it lie: the checkout drifts back to whatever branch the last
# fix recorded as its origin, so a local `beta` can sit at the sha it was created with while the
# real one has collected merged PRs. The remote-tracking refs are the ones the merges land on, and
# ship's `sync` fetches after every merge, so they are current without an extra network call.

async def test_ahead_counts_what_the_remote_line_carries_not_the_stale_local_one():
    counted = []

    async def run(argv, cwd):
        if argv[:2] == ["git", "symbolic-ref"]:
            return "refs/remotes/origin/main\n"
        if argv[:2] == ["git", "rev-parse"] and "--verify" in argv:
            return "abc\n"                      # everything exists, local and tracking
        if argv[:3] == ["git", "rev-list", "--count"]:
            counted.append(argv[3])
            return "4\n"
        return ""
    rows = await work_branch_status([("api", "/repo/api")], "beta", run_command=run)
    assert rows[0]["ahead"] == 4
    assert counted == ["origin/main..origin/beta"]


async def test_ahead_falls_back_to_the_local_refs_when_the_remote_ones_are_missing():
    counted = []

    async def run(argv, cwd):
        if argv[:2] == ["git", "symbolic-ref"]:
            return "refs/remotes/origin/main\n"
        if argv[:2] == ["git", "rev-parse"] and "--verify" in argv:
            return "" if argv[-1].startswith("origin/") else "abc\n"
        if argv[:2] == ["git", "ls-remote"]:
            return ""
        if argv[:3] == ["git", "rev-list", "--count"]:
            counted.append(argv[3])
            return "2\n"
        return ""
    rows = await work_branch_status([("api", "/repo/api")], "beta", run_command=run)
    assert rows[0]["ahead"] == 2
    assert counted == ["main..beta"]
