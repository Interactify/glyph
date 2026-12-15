"""A fix must not change a repository it was not about.

Scoping the run to its proposal's part is the right first move and is not a guarantee: a shell can
name any absolute path, and reading a command does not tell you what it will write. So measure the
siblings before and after, and refuse to deliver a fix that moved one.

The incident: a fix for `acme-api`'s `@nivo/legends` advisory branched, ran npm and
committed three times inside `acme.example`, deleting 549 lines from a lock file there. Two
earlier fixes had already been merged into that repository's `main` the same way. The gate looked
only at the session's working directory and passed."""
from glyph.improve.siblings import changed_since, fingerprint, snapshot


def _git(state):
    """`state` maps root -> (head, porcelain); a root not in it fails the way git does."""
    async def run(argv, cwd):
        if cwd not in state:
            raise RuntimeError("not a git repository")
        head, status = state[cwd]
        if argv[:2] == ["git", "rev-parse"]:
            return head + "\n"
        if argv[:3] == ["git", "status", "--porcelain"]:
            return status
        return ""
    return run


async def test_a_sibling_left_alone_is_not_reported():
    roots = {"api": "/api", "web": "/web"}
    state = {"/api": ("aaa", ""), "/web": ("bbb", "")}
    before = await snapshot(roots, run_command=_git(state))
    assert await changed_since(before, roots, run_command=_git(state), skip="api") == []


async def test_a_sibling_that_gained_a_commit_is_reported():
    roots = {"api": "/api", "web": "/web"}
    state = {"/api": ("aaa", ""), "/web": ("bbb", "")}
    before = await snapshot(roots, run_command=_git(state))
    state["/web"] = ("ccc", "")                       # three commits landed in the wrong repo
    assert await changed_since(before, roots, run_command=_git(state), skip="api") == ["web"]


async def test_a_sibling_left_dirty_is_reported_too():
    """`npm install` in the wrong repository leaves a mangled lock file without committing it."""
    roots = {"api": "/api", "web": "/web"}
    state = {"/api": ("aaa", ""), "/web": ("bbb", "")}
    before = await snapshot(roots, run_command=_git(state))
    state["/web"] = ("bbb", " M package-lock.json")
    assert await changed_since(before, roots, run_command=_git(state), skip="api") == ["web"]


async def test_the_part_the_fix_was_for_is_expected_to_change():
    roots = {"api": "/api", "web": "/web"}
    state = {"/api": ("aaa", ""), "/web": ("bbb", "")}
    before = await snapshot(roots, run_command=_git(state))
    state["/api"] = ("zzz", " M package.json")        # the fix itself
    assert await changed_since(before, roots, run_command=_git(state), skip="api") == []


async def test_a_repository_that_cannot_be_read_is_not_called_changed():
    """"Cannot tell" must never read as "changed", or a transient git failure rejects good work."""
    roots = {"api": "/api", "web": "/web"}
    before = await snapshot(roots, run_command=_git({"/api": ("aaa", ""), "/web": ("bbb", "")}))
    only_api = _git({"/api": ("aaa", "")})            # /web unreadable now
    assert await changed_since(before, roots, run_command=only_api, skip="api") == []


async def test_a_repository_never_measured_is_not_compared():
    roots = {"api": "/api", "web": "/web"}
    before = await snapshot(roots, run_command=_git({"/api": ("aaa", "")}))   # /web failed then
    assert before["web"] == ""
    after = _git({"/api": ("aaa", ""), "/web": ("bbb", "")})
    assert await changed_since(before, roots, run_command=after, skip="api") == []


async def test_a_missing_root_fingerprints_as_unknown():
    assert await fingerprint("", run_command=_git({})) == ""
