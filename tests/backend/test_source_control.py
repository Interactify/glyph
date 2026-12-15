"""The source-control bar's backend: what a repository has waiting, and the three things a person
can do about it from inside Glyph.

The bar exists because uncommitted changes in Glyph are not like uncommitted changes in an editor:
the AGENT may have made them, possibly while the person was out. So every answer here is measured
from git afterwards rather than assumed from a command that ran — `run_command` returns stdout and
drops the exit code, so "the push ran" and "the branch moved" are different claims.
"""
import pytest

from glyph.improve.setaside import BY_HAND_TAG, entries, orphans
from glyph.improve.sourcecontrol import (BY_HAND, commit_here, describe_repo, publish_branch,
                                         push_repo, put_back, set_work_aside)


class FakeGit:
    """A repository that answers the questions this module asks it.

    `dirty` is porcelain text; `head` is what `rev-parse --abbrev-ref HEAD` prints (git prints the
    literal "HEAD" on a detached checkout); `upstream` "" means no tracking branch.

    `remotes` defaults to EMPTY rather than ("origin",) so that every test written before publishing
    existed keeps describing the repository it described then: with no remote there is nothing to
    publish to, so `describe_repo` asks git nothing about it. The publish tests opt in."""

    def __init__(self, *, dirty=" M src/App.tsx\n", head="master",
                 upstream="origin/master", ahead=0, stash=(), push_moves=True,
                 pop_fails=False, remotes=(), unpublished=0, log="", publish_takes=True):
        self.calls: list[list[str]] = []
        self.dirty = dirty
        self.head = head
        self.upstream = upstream
        self.ahead = ahead
        self.stash = list(stash)
        self.push_moves = push_moves
        self.pop_fails = pop_fails
        self.committed = False
        self.remotes = list(remotes)
        self.unpublished = unpublished
        self.log = log
        #: Whether `push -u` actually gives the branch an upstream. False models the whole family of
        #: pushes that fail with the same empty stdout a good one returns — a protected branch, no
        #: credentials, a remote that rejected the ref.
        self.publish_takes = publish_takes

    async def __call__(self, argv, cwd):
        self.calls.append(list(argv))
        a = argv[1:]
        if a[:2] == ["status", "--porcelain"]:
            return self.dirty
        if a[:1] == ["rev-parse"] and "--symbolic-full-name" in a:
            return self.upstream
        if a == ["rev-parse", "--abbrev-ref", "HEAD"]:
            return self.head
        if a == ["remote"]:
            return "\n".join(self.remotes)
        if a[:1] == ["log"]:
            return self.log
        # The two ranges are different questions and must not answer each other: "ahead of the
        # upstream" and "on no remote at all" are what tell Push and Publish apart.
        if a[:2] == ["rev-list", "--count"] and a[2:] == ["HEAD", "--not", "--remotes"]:
            return str(self.unpublished)
        if a[:2] == ["rev-list", "--count"]:
            return str(self.ahead)
        if a[:2] == ["push", "-u"]:
            if self.publish_takes:
                self.upstream = f"{a[2]}/{a[3]}"
                self.unpublished = 0
            return ""
        if a[:1] == ["push"]:
            if self.push_moves:
                self.ahead = 0
            return ""
        if a[:2] == ["stash", "list"]:
            return "\n".join(self.stash)
        if a[:2] == ["stash", "push"]:
            self.stash.insert(0, f"stash@{{0}}: On master: {self._stash_subject(a)}")
            self.dirty = ""
            return ""
        if a[:2] == ["stash", "pop"]:
            # git drops the entry on a clean pop and keeps it on a failed one — which is the only
            # oracle `give_back` has, so the fake has to model it rather than just print something.
            ref = a[2] if len(a) > 2 else "stash@{0}"
            if not self.pop_fails:
                self.stash = [e for e in self.stash if not e.startswith(f"{ref}:")]
                self.dirty = " M src/App.tsx\n"
            return ""
        if a[:2] == ["diff", "--cached"]:
            return "" if self.committed else "src/App.tsx\n"
        if a[:1] == ["commit"]:
            self.committed = True
            return ""
        if a[:1] == ["rev-parse"]:
            return "cafe123\n" if self.committed else "0000000\n"
        if a[:1] == ["add"]:
            return ""
        return ""

    @staticmethod
    def _stash_subject(a):
        return a[a.index("-m") + 1] if "-m" in a else ""


# --- what the bar is drawn from ------------------------------------------------------------------

async def test_a_clean_repository_with_nothing_ahead_has_nothing_to_show():
    """The whole premise: the bar does not exist when there is nothing to do. That has to be
    readable off this answer alone, because the bar's own presence test reads nothing else."""
    git = FakeGit(dirty="", ahead=0)
    repo = await describe_repo("/repo", "web", run_command=git)
    assert repo["files"] == [] and repo["ahead"] == 0


async def test_it_names_the_branch_a_commit_would_land_on():
    """A secrets cleanup left sitting on an unrelated feature branch is what this prevents: the
    person is told which branch before they press, not after."""
    git = FakeGit(head="feat/palette-and-git-bar")
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["branch"] == "feat/palette-and-git-bar" and repo["detached"] is False
    assert repo["files"] == [{"code": "M", "path": "src/App.tsx"}]
    assert repo["message"] == "chore: update src/App.tsx"


async def test_it_counts_what_is_waiting_to_be_pushed():
    git = FakeGit(dirty="", ahead=3)
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["ahead"] == 3 and repo["upstream"] == "origin/master"


async def test_without_a_tracking_branch_there_is_nothing_to_push():
    """`rev-list --count @{u}..HEAD` on a branch with no upstream is an ERROR, and `run_command`
    hands back an empty string for it — counting that as "0 ahead" is right, offering a Push
    button for a remote that does not exist is not."""
    git = FakeGit(dirty="", upstream="", ahead=7)
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["upstream"] == "" and repo["ahead"] == 0
    assert not any(c[1:3] == ["rev-list", "--count"] for c in git.calls)


async def test_a_detached_head_reads_as_detached():
    repo = await describe_repo("/repo", "", run_command=FakeGit(head="HEAD"))
    assert repo["detached"] is True and repo["branch"] == ""


# --- a branch that has never been pushed ----------------------------------------------------------
#
# Measured on the product owner's machine: `acme-render-v2` sat on `chore/secrets-out-of-source`
# with no upstream, holding a commit. `ahead` is 0 there — correctly, there is no upstream to be ahead
# OF — so the row was not merely un-pushable, it was not in the bar at all. The bar could commit onto
# a branch and then neither show nor publish it: one lock removed and another installed downstream.


async def test_a_branch_with_no_upstream_still_says_what_is_waiting_on_it():
    """`ahead` cannot answer this. The count that can is "commits no remote has", and it is what
    puts the row on screen at all — a branch committed to from the bar and never pushed is the
    exact case that used to vanish."""
    git = FakeGit(dirty="", upstream="", remotes=["origin"], unpublished=1)
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["upstream"] == "" and repo["ahead"] == 0
    assert repo["unpublished"] == 1 and repo["remote"] == "origin"


async def test_a_repository_with_no_remote_is_not_offered_a_publish():
    """The plausible wrong version counts `HEAD --not --remotes` unconditionally. In a repository
    with no remote that range is the WHOLE HISTORY, so a local-only checkout would report thousands
    of "unpublished" commits and park the bar on every screen for something nobody can act on."""
    git = FakeGit(dirty="", upstream="", remotes=[], unpublished=4021)
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["remote"] == "" and repo["unpublished"] == 0
    assert not any(c[1:3] == ["rev-list", "--count"] for c in git.calls)


async def test_two_remotes_and_no_origin_is_not_guessed_at():
    """Publishing puts a branch on a named remote for the first time. With `upstream` and `origin`
    both present and neither obviously right, choosing one for the person is how work ends up on
    the wrong server."""
    git = FakeGit(dirty="", upstream="", remotes=["backup", "upstream"], unpublished=2)
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["remote"] == "" and repo["unpublished"] == 0


async def test_a_single_remote_not_called_origin_is_still_where_it_goes():
    git = FakeGit(dirty="", upstream="", remotes=["bitbucket"], unpublished=2)
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["remote"] == "bitbucket" and repo["unpublished"] == 2


async def test_a_detached_head_has_no_branch_to_publish():
    git = FakeGit(dirty="", head="HEAD", upstream="", remotes=["origin"], unpublished=3)
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["unpublished"] == 0 and repo["remote"] == ""


# --- what the expanded row shows -----------------------------------------------------------------


async def test_it_lists_the_commits_waiting_to_be_pushed():
    """Fix 4's half of this: a row held open by commits rather than files had nothing to show when
    it was expanded. What is actually there is the commits."""
    git = FakeGit(dirty="", ahead=2,
                  log="9f2ab31\tfix(bar): the row expands\n4c81d0e\tchore: bump deps")
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["commits"] == [
        {"sha": "9f2ab31", "subject": "fix(bar): the row expands"},
        {"sha": "4c81d0e", "subject": "chore: bump deps"},
    ]
    log = next(c for c in git.calls if c[1] == "log")
    assert log[-1] == "origin/master..HEAD"


async def test_the_commits_on_an_unpublished_branch_are_the_ones_no_remote_has():
    """Same list, different range — `@{u}..HEAD` does not exist without an upstream."""
    git = FakeGit(dirty="", upstream="", remotes=["origin"], unpublished=1,
                  log="a11ce55\tchore: secrets out of source")
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["commits"] == [{"sha": "a11ce55", "subject": "chore: secrets out of source"}]
    log = next(c for c in git.calls if c[1] == "log")
    assert log[-3:] == ["HEAD", "--not", "--remotes"]


async def test_a_commit_with_no_subject_does_not_break_the_list():
    git = FakeGit(dirty="", ahead=1, log="9f2ab31\t")
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["commits"] == [{"sha": "9f2ab31", "subject": ""}]


async def test_nothing_ahead_means_no_commit_list_and_no_log_call():
    git = FakeGit(ahead=0)
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["commits"] == []
    assert not any(c[1] == "log" for c in git.calls)


# --- publishing ----------------------------------------------------------------------------------


async def test_publishing_creates_the_branch_on_the_remote_and_tracks_it():
    git = FakeGit(dirty="", upstream="", head="chore/secrets-out-of-source",
                  remotes=["origin"], unpublished=1)
    res = await publish_branch("/repo", run_command=git)
    assert res["ok"] is True
    assert res["branch"] == "chore/secrets-out-of-source"
    assert res["upstream"] == "origin/chore/secrets-out-of-source"
    assert res["published"] == 1
    assert ["git", "push", "-u", "origin", "chore/secrets-out-of-source"] in git.calls


async def test_a_publish_that_did_not_take_is_reported_not_assumed():
    """The same oracle `push_repo` uses, for the same reason: `run_command` drops the exit code, so
    a push refused by a protected ref or missing credentials returns the empty string a good one
    returns. Only asking git for the upstream AFTERWARDS can tell them apart."""
    git = FakeGit(dirty="", upstream="", head="chore/secrets-out-of-source",
                  remotes=["origin"], unpublished=1, publish_takes=False)
    res = await publish_branch("/repo", run_command=git)
    assert res["ok"] is False
    assert "chore/secrets-out-of-source" in res["error"]
    assert "git push -u origin chore/secrets-out-of-source" in res["error"]


async def test_a_branch_that_already_has_an_upstream_is_pushed_not_published():
    """`push -u` on a tracking branch would silently re-point it at a different remote. The two
    verbs are not interchangeable and this one refuses rather than doing the other's job."""
    git = FakeGit(dirty="", upstream="origin/master", ahead=2, remotes=["origin"])
    res = await publish_branch("/repo", run_command=git)
    assert res["ok"] is False and "origin/master" in res["error"]
    assert not any(c[1] == "push" for c in git.calls)


async def test_publishing_a_detached_head_is_refused():
    git = FakeGit(dirty="", head="HEAD", upstream="", remotes=["origin"], unpublished=2)
    res = await publish_branch("/repo", run_command=git)
    assert res["ok"] is False and "detached" in res["error"]
    assert not any(c[1] == "push" for c in git.calls)


async def test_publishing_with_no_remote_is_refused_rather_than_attempted():
    git = FakeGit(dirty="", upstream="", head="wip", remotes=[], unpublished=2)
    res = await publish_branch("/repo", run_command=git)
    assert res["ok"] is False and "remote" in res["error"]
    assert not any(c[1] == "push" for c in git.calls)


# --- committing ----------------------------------------------------------------------------------

async def test_the_message_the_person_edited_is_the_message_committed():
    """The bar prefills a suggestion and the person may rewrite it. What is committed is what was
    on their screen — the server must not re-derive it."""
    git = FakeGit()
    res = await commit_here("/repo", "fix(ui): the bar disappears on a clean tree",
                            ["src/App.tsx"], run_command=git)
    assert res["ok"] is True
    commit = next(c for c in git.calls if c[1] == "commit")
    assert commit[:3] == ["git", "commit", "-m"]
    assert commit[3] == "fix(ui): the bar disappears on a clean tree"


async def test_a_commit_says_which_branch_it_landed_on():
    res = await commit_here("/repo", "m", ["src/App.tsx"], run_command=FakeGit(head="master"))
    assert res["ok"] is True and res["branch"] == "master" and res["sha"] == "cafe123"


async def test_a_detached_head_is_refused_rather_than_committed_into_the_void():
    """A commit made here is reachable from nothing the moment the checkout moves — and Glyph's own
    runs move it. Nothing is staged: the refusal happens before git is asked to touch the index."""
    git = FakeGit(head="HEAD")
    res = await commit_here("/repo", "m", ["src/App.tsx"], run_command=git)
    assert res["ok"] is False
    assert "detached" in res["error"] and "set aside" in res["error"].lower()
    assert not any(c[1] in ("add", "commit") for c in git.calls)


# --- pushing -------------------------------------------------------------------------------------

async def test_pushing_without_an_upstream_is_refused_not_attempted():
    git = FakeGit(dirty="", upstream="", ahead=2)
    res = await push_repo("/repo", run_command=git)
    assert res["ok"] is False and "upstream" in res["error"]
    assert not any(c[1] == "push" for c in git.calls)


async def test_a_push_that_did_not_move_the_branch_is_reported_not_assumed():
    """`run_command` drops the exit code, so a rejected push (a protected branch, a stale ref,
    no credentials) returns exactly what a successful one returns: nothing. Only the count says."""
    git = FakeGit(dirty="", ahead=2, push_moves=False)
    res = await push_repo("/repo", run_command=git)
    assert res["ok"] is False
    assert "2 commit" in res["error"] and "origin/master" in res["error"]


async def test_a_push_that_moved_the_branch_says_how_much_went():
    git = FakeGit(dirty="", ahead=2)
    res = await push_repo("/repo", run_command=git)
    assert res == {"ok": True, "pushed": 2, "upstream": "origin/master", "branch": "master"}


async def test_there_is_nothing_to_push_when_the_branch_is_level():
    git = FakeGit(dirty="", ahead=0)
    res = await push_repo("/repo", run_command=git)
    assert res["ok"] is False and "nothing to push" in res["error"]
    assert not any(c[1] == "push" for c in git.calls)


# --- setting aside -------------------------------------------------------------------------------

async def test_setting_aside_names_where_the_work_went():
    """Recoverable is the entire justification for stashing instead of discarding — so the answer
    has to carry the ref and the command, or "recoverable" is a claim nobody can act on."""
    git = FakeGit()
    res = await set_work_aside("/repo", run_command=git)
    assert res["ok"] is True and res["ref"] == "stash@{0}"
    assert res["recover"] == "git stash pop stash@{0}"
    assert BY_HAND in res["stash_message"]


async def test_setting_aside_reports_when_the_tree_could_not_be_made_clean():
    """The plausible wrong version returns ok because `git stash push` ran. It did run — and
    nothing was stashed (a repository mid-merge, a git too old for `--include-untracked` with a
    pathspec, a hook that refused). Reporting success there tells a person their tree is clean
    while their work is still sitting in it."""
    class StashDoesNothing(FakeGit):
        async def __call__(self, argv, cwd):
            if argv[1:3] == ["stash", "push"]:
                self.calls.append(list(argv))
                return ""                      # ran, stashed nothing, tree still dirty
            return await super().__call__(argv, cwd)

    res = await set_work_aside("/repo", run_command=StashDoesNothing())
    assert res["ok"] is False
    assert "could not be set aside" in res["error"]
    assert not res.get("ref")


async def test_a_half_taken_stash_is_reported_with_the_ref_that_holds_it():
    """`set_aside`'s other failure: an entry EXISTS but the tree is still dirty. Silence here loses
    the ref, and a stash nobody is told about is a stash nobody recovers."""
    class LeavesSomeBehind(FakeGit):
        async def __call__(self, argv, cwd):
            out = await super().__call__(argv, cwd)
            if argv[1:3] == ["stash", "push"]:
                self.dirty = " M src/other.tsx\n"      # something did not go
            return out

    res = await set_work_aside("/repo", run_command=LeavesSomeBehind())
    assert res["ok"] is False
    assert "src/other.tsx" in res["error"] and "stash@{0}" in res["error"]


async def test_nothing_to_set_aside_says_so_instead_of_pretending():
    git = FakeGit(dirty="")
    res = await set_work_aside("/repo", run_command=git)
    assert res["ok"] is False and "nothing" in res["error"]
    assert not any(c[1:3] == ["stash", "push"] for c in git.calls)


@pytest.mark.parametrize("head", ["master", "HEAD"])
async def test_setting_aside_is_offered_on_any_checkout(head):
    """Unlike committing, this is safe on a detached HEAD — a stash entry does not belong to a
    branch, so it is exactly the way out of a checkout you should not commit on."""
    res = await set_work_aside("/repo", run_command=FakeGit(head=head))
    assert res["ok"] is True


# --- ...and getting it back on purpose -------------------------------------------------------------

# A stash Glyph made is a stash Glyph may take back, and there are two kinds of them: the bracket a
# fix run puts around its own work, and the one a PERSON pressed a button for. They look identical in
# `git stash list` and they must never be treated alike — the startup sweep pops what it believes is
# abandoned, and popping a deliberate Set aside undoes the person's action at the next restart. The
# difference has to be something code READS.

async def test_a_by_hand_set_aside_is_marked_where_the_startup_sweep_will_read_it():
    """The mark has to be structure, not the sentence. `BY_HAND` is prose for the person; nothing
    parses it, and the version that carried the distinction there alone was swept up at the next
    start with the run's own leftovers."""
    git = FakeGit()
    res = await set_work_aside("/repo", run_command=git)
    assert res["ok"] is True

    found = await entries("/repo", run_command=git)
    assert [(e["token"], e["by_hand"]) for e in found] == [(res["stash_message"].split()[1], True)]
    assert BY_HAND_TAG in res["stash_message"]
    # the whole point: the sweep sees nothing to rescue here
    assert await orphans("/repo", run_command=git) == []


async def test_a_fix_runs_own_bracket_is_still_an_orphan_the_sweep_may_rescue():
    """The other half of the same claim. A distinction that also silenced the rescue would trade one
    silent loss for another: a killed run's stash is exactly what nothing alive is coming back for."""
    git = FakeGit(stash=["stash@{0}: On master: glyph-set-aside dead1234: your uncommitted work, "
                         "set aside for the run on improve/fix-p1"])
    found = await orphans("/repo", run_command=git)
    assert [e["token"] for e in found] == ["dead1234"]
    assert found[0]["by_hand"] is False


async def test_the_bar_lists_what_the_person_set_aside_so_it_is_not_out_of_sight():
    """Setting work aside empties the tree, so the row that offered the button disappears with the
    change it took. Without this the work exists only in `git stash list` — which is the leave-the-app
    problem the bar was built to remove, and out of sight is the same harm as lost."""
    git = FakeGit()
    res = await set_work_aside("/repo", run_command=git)
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["files"] == []                                  # the tree really is clean now
    assert [e["token"] for e in repo["set_aside"]] == [res["stash_message"].split()[1]]
    assert BY_HAND in repo["set_aside"][0]["message"]


async def test_the_bar_does_not_list_a_stash_a_fix_run_is_holding():
    """A live run gives its own bracket back. Showing it here offers a Put back button for work that
    is not the person's to take, from under a fix that is standing in the tree it belongs to."""
    git = FakeGit(dirty="", stash=[
        "stash@{0}: On master: glyph-set-aside abc12345: your uncommitted work, set aside for a fix",
        "stash@{1}: On master: WIP on master: 1234567 something the person stashed themselves",
    ])
    repo = await describe_repo("/repo", "", run_command=git)
    assert repo["set_aside"] == []


async def test_putting_it_back_restores_the_work_and_leaves_no_entry_behind():
    git = FakeGit()
    token = (await set_work_aside("/repo", run_command=git))["stash_message"].split()[1]
    res = await put_back("/repo", token, run_command=git)
    assert res["ok"] is True and res["restored"] is True
    assert await entries("/repo", run_command=git) == []
    assert (await describe_repo("/repo", "", run_command=git))["files"] != []


async def test_putting_back_a_fix_runs_bracket_is_refused_rather_than_popped():
    """The dangerous press. That entry belongs to a run which will pop it itself onto the person's
    branch; taken from under it, the run's own `finalize_fix` sweeps their work into its commit and
    it goes out in someone else's PR. Nothing is attempted — the refusal happens before git is asked
    to touch the stash."""
    git = FakeGit(dirty="", stash=[
        "stash@{0}: On master: glyph-set-aside abc12345: your uncommitted work, set aside for a fix"])
    res = await put_back("/repo", "abc12345", run_command=git)
    assert res["ok"] is False and "abc12345" in res["error"]
    # ...and it says which of the two refusals this is. "It is not here" and "it is here and it is
    # not yours to take" send a person somewhere completely different.
    assert "fix run" in res["error"]
    assert not any(c[1:3] == ["stash", "pop"] for c in git.calls)


async def test_putting_back_something_that_is_no_longer_there_says_so():
    git = FakeGit(dirty="", stash=[])
    res = await put_back("/repo", "abc12345", run_command=git)
    assert res["ok"] is False and "no set-aside" in res["error"]
    assert not any(c[1:3] == ["stash", "pop"] for c in git.calls)


async def test_a_pop_that_did_not_complete_keeps_the_entry_and_names_it():
    """`run_command` drops the exit code, so a pop refused over a conflicting file returns exactly
    what a clean one returns: nothing. Reporting success would tell someone their work is back while
    it is still in the stash — and the next thing they do is stop looking for it."""
    git = FakeGit(pop_fails=True)
    token = (await set_work_aside("/repo", run_command=git))["stash_message"].split()[1]
    res = await put_back("/repo", token, run_command=git)
    assert res["ok"] is False and res["restored"] is False
    assert res["ref"] == "stash@{0}" and "stash@{0}" in res["error"]
    assert len(await entries("/repo", run_command=git)) == 1
