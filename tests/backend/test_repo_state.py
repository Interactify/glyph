"""What a run leaves behind in its repositories, answered by git rather than claimed in prose.

On 2026-09-20 a five-hour session reported 13/13 tasks complete. `acme-socket-redis` was
left with the change that makes the socket reach Redis uncommitted, and its one commit unpushed —
after a "done" message. The same session had left the other repo the same way earlier in the day,
and both times it took a person looking to find it.

`verification.py` already talks about uncommitted work — as an instruction to the model to go and
look. This is the same question put to git.
"""
import subprocess

import pytest

from glyph.agent.repo_state import outstanding_work, unversioned, describe


def _git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _repo(path, with_origin=False):
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "user.name", "T")
    (path / "a.txt").write_text("one\n")
    _git(path, "add", "a.txt")
    _git(path, "commit", "-qm", "first")
    if with_origin:
        bare = path.parent / (path.name + ".git")
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True,
                       stdout=subprocess.DEVNULL)
        _git(path, "remote", "add", "origin", str(bare))
        _git(path, "push", "-q", "-u", "origin", "main")
    return path


def test_a_clean_repo_has_nothing_to_report(tmp_path):
    r = _repo(tmp_path / "clean", with_origin=True)
    assert outstanding_work([str(r)]) == []


def test_an_uncommitted_change_is_reported_with_its_file(tmp_path):
    r = _repo(tmp_path / "dirty", with_origin=True)
    (r / "a.txt").write_text("two\n")
    rows = outstanding_work([str(r)])
    assert len(rows) == 1
    assert rows[0]["uncommitted"] == ["a.txt"]
    assert rows[0]["unpushed"] == 0


def test_an_untracked_file_counts_as_uncommitted(tmp_path):
    r = _repo(tmp_path / "untracked", with_origin=True)
    (r / "new.txt").write_text("hello\n")
    assert outstanding_work([str(r)])[0]["uncommitted"] == ["new.txt"]


def test_a_commit_that_was_never_pushed_is_reported(tmp_path):
    r = _repo(tmp_path / "ahead", with_origin=True)
    (r / "a.txt").write_text("two\n")
    _git(r, "commit", "-qam", "second")
    rows = outstanding_work([str(r)])
    assert rows[0]["unpushed"] == 1
    assert rows[0]["uncommitted"] == []


def test_a_branch_with_no_upstream_is_reported_as_such(tmp_path):
    """The socket repo's `beta` tracked `origin/main`, so `git status` compared with the wrong
    branch. A branch with nowhere to push is worth saying out loud, not counting as clean."""
    r = _repo(tmp_path / "noupstream")
    rows = outstanding_work([str(r)])
    assert rows and rows[0]["upstream"] is None


def test_every_repository_is_checked_not_just_the_first(tmp_path):
    """The failure was always in the SECOND repo — the one the run had stopped thinking about."""
    a = _repo(tmp_path / "a", with_origin=True)
    b = _repo(tmp_path / "b", with_origin=True)
    (b / "a.txt").write_text("changed\n")
    rows = outstanding_work([str(a), str(b)])
    assert [r["root"] for r in rows] == [str(b)]


def test_a_path_that_is_not_a_repository_is_skipped_quietly(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert outstanding_work([str(plain), str(tmp_path / "missing")]) == []


def test_files_written_outside_every_repository_are_named(tmp_path):
    """`deploy-beta/` held the whole stack definition and sat in no repository at all, so none of
    it could be recovered from a clone."""
    r = _repo(tmp_path / "repo")
    inside = r / "a.txt"
    outside = tmp_path / "loose" / "docker-compose.beta.yml"
    outside.parent.mkdir(parents=True)
    outside.write_text("services: {}\n")
    assert unversioned([str(inside), str(outside)]) == [str(outside)]


def test_a_path_inside_the_git_dir_is_never_left_work(tmp_path):
    """A read-only review of Acme (2026-10-09) listed `.git/refs/heads`, `.git/packed-refs`
    and `.git/refs/heads/backup` as "in no repository, so a clone cannot recover it". They are the
    repository's own bookkeeping: `--show-toplevel` fails inside a git dir, which read as "no
    repository". A path that no longer exists (`packed-refs` was never there) counts the same."""
    r = _repo(tmp_path / "repo")
    git_dir = r / ".git"
    paths = [str(git_dir / "refs" / "heads"), str(git_dir / "packed-refs"),
             str(git_dir / "HEAD"), str(git_dir)]
    assert unversioned(paths) == []


def test_nothing_outstanding_describes_as_nothing(tmp_path):
    assert describe([], []) == ""


def test_the_description_names_the_repo_the_files_and_the_count(tmp_path):
    text = describe([{"root": "/p/socket", "branch": "beta", "upstream": "origin/beta",
                      "uncommitted": ["functions/redis-client/redis-client.js"], "unpushed": 1}],
                    ["/p/deploy-beta/docker-compose.beta.yml"])
    assert "socket" in text
    assert "redis-client.js" in text
    assert "1" in text
    assert "docker-compose.beta.yml" in text


# --- What THIS run changed, not what the repositories happened to hold when it ended -----------
#
# On 2026-09-23 a benchmark run ended with "this run left: 3 uncommitted" for three files changed
# three days earlier by nobody in the run. The report read the repositories' state at the END and
# called all of it the run's. `snapshot` is taken when the run starts and `difference` keeps only
# what moved since then.

from glyph.agent.repo_state import snapshot, difference  # noqa: E402


def test_a_file_dirty_before_the_run_and_untouched_by_it_is_not_the_runs(tmp_path):
    r = _repo(tmp_path / "old_dirt", with_origin=True)
    (r / "a.txt").write_text("changed three days ago\n")
    before = snapshot([str(r)])
    after = snapshot([str(r)])            # the run touched nothing
    rows, already = difference(before, after)
    assert rows == []
    assert describe(rows, []) == ""
    # ...but it is not hidden either: it is said to have been there already
    assert already == [{"root": str(r), "files": 1}]


def test_a_file_the_run_created_is_reported(tmp_path):
    r = _repo(tmp_path / "created", with_origin=True)
    (r / "old.txt").write_text("already here\n")
    before = snapshot([str(r)])
    (r / "new.txt").write_text("written by the run\n")
    rows, _ = difference(before, snapshot([str(r)]))
    assert len(rows) == 1
    assert rows[0]["uncommitted"] == ["new.txt"]
    assert rows[0]["unpushed"] == 0


def test_a_file_created_inside_an_already_untracked_folder_is_reported(tmp_path):
    """git collapses an untracked folder to `dir/`; the entry is the same before and after, so the
    new file inside it would hide unless the folder's own contents are looked at (a bounded walk)."""
    r = _repo(tmp_path / "folder", with_origin=True)
    (r / "scratch").mkdir()
    (r / "scratch" / "old.txt").write_text("before\n")
    before = snapshot([str(r)])
    (r / "scratch" / "new.txt").write_text("the run's\n")
    rows, _ = difference(before, snapshot([str(r)]))
    assert rows and rows[0]["uncommitted"] == ["scratch/"]


def test_a_dirty_file_the_run_changed_further_is_reported(tmp_path):
    r = _repo(tmp_path / "further", with_origin=True)
    (r / "a.txt").write_text("someone else's edit\n")
    before = snapshot([str(r)])
    (r / "a.txt").write_text("someone else's edit\nand the run's\n")
    rows, already = difference(before, snapshot([str(r)]))
    assert rows and rows[0]["uncommitted"] == ["a.txt"]
    assert already == []                  # the file is the run's now; not also "already there"


def test_one_new_commit_on_two_unpushed_is_one_unpushed(tmp_path):
    r = _repo(tmp_path / "ahead", with_origin=True)
    for n in ("two", "three"):
        (r / "a.txt").write_text(n + "\n")
        _git(r, "commit", "-qam", n)
    before = snapshot([str(r)])
    (r / "a.txt").write_text("four\n")
    _git(r, "commit", "-qam", "four")
    rows, _ = difference(before, snapshot([str(r)]))
    assert rows and rows[0]["unpushed"] == 1
    assert "1 unpushed" in describe(rows, [])


def test_a_branch_without_upstream_that_already_had_none_is_not_the_runs(tmp_path):
    r = _repo(tmp_path / "local_only")
    before = snapshot([str(r)])
    rows, _ = difference(before, snapshot([str(r)]))
    assert rows == []


def test_a_new_branch_without_upstream_is_the_runs(tmp_path):
    r = _repo(tmp_path / "newbranch", with_origin=True)
    before = snapshot([str(r)])
    _git(r, "checkout", "-qb", "feature")
    rows, _ = difference(before, snapshot([str(r)]))
    assert rows and rows[0]["upstream"] is None and rows[0]["branch"] == "feature"


def test_a_run_with_no_git_says_nothing_and_does_not_fail(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "x.txt").write_text("x\n")
    before = snapshot([str(plain), str(tmp_path / "missing")])
    (plain / "y.txt").write_text("y\n")
    rows, already = difference(before, snapshot([str(plain), str(tmp_path / "missing")]))
    assert rows == [] and already == []


def test_a_repository_that_appeared_during_the_run_is_all_the_runs(tmp_path):
    """Nothing is known about it at the start, so nothing in it predates the run."""
    before = snapshot([str(tmp_path / "later")])
    r = _repo(tmp_path / "later")
    (r / "b.txt").write_text("new\n")
    rows, _ = difference(before, snapshot([str(r)]))
    assert rows and rows[0]["uncommitted"] == ["b.txt"]


def test_a_rename_by_the_run_is_reported_by_its_new_name_only(tmp_path):
    r = _repo(tmp_path / "renamed", with_origin=True)
    before = snapshot([str(r)])
    _git(r, "mv", "a.txt", "b.txt")
    rows, _ = difference(before, snapshot([str(r)]))
    assert rows and rows[0]["uncommitted"] == ["b.txt"]


# --- The snapshot runs before the model's first turn, so its cost must be bounded -------------

import time  # noqa: E402

from glyph.agent import repo_state  # noqa: E402

#: Measured 2026-09-24 on this machine, 5 runs each: 3,000 untracked files 0.083 s max, 1,999
#: (just under the cap, every one statted) 0.091 s, one folder of 3,000 0.076 s. The budget is
#: ~20x that, so a loaded `-n auto` run cannot flake it; hashing every file is what it rules out.
SNAPSHOT_BUDGET_S = 2.0


def test_the_snapshot_reads_no_file_contents(tmp_path, monkeypatch):
    """Size and modification time say "the run changed this" as well as a hash does, for the cost
    of a stat. (A `touch` with no edit now reads as changed — accepted.)"""
    r = _repo(tmp_path / "nocontent", with_origin=True)
    (r / "a.txt").write_text("dirty\n")
    (r / "new.txt").write_text("untracked\n")

    def no_reading(*a, **kw):
        raise AssertionError("the snapshot opened a file")
    monkeypatch.setattr("builtins.open", no_reading)
    state = snapshot([str(r)])
    assert set(state[str(r)]["files"]) == {"a.txt", "new.txt"}


def test_thousands_of_untracked_files_stay_cheap_and_are_compared_coarsely(tmp_path):
    """Past the cap nothing is statted: only git's own lines are compared, and the note says so."""
    r = _repo(tmp_path / "many", with_origin=True)
    for i in range(3000):
        (r / f"f{i:04}.tmp").write_text("x")
    t0 = time.monotonic()
    before = snapshot([str(r)])
    took = time.monotonic() - t0
    assert took < SNAPSHOT_BUDGET_S, took
    assert before[str(r)]["coarse"] is True
    assert len(before[str(r)]["files"]) == 3000
    (r / "made_by_the_run.tmp").write_text("y")
    rows, _ = difference(before, snapshot([str(r)]))
    assert rows and rows[0]["uncommitted"] == ["made_by_the_run.tmp"]
    assert "coarse" in describe(rows, [])


def test_a_huge_untracked_folder_is_walked_only_so_far(tmp_path):
    """git lists a new folder as one entry; the walk that fingerprints it stops early, and past
    that only the folder's line is compared."""
    r = _repo(tmp_path / "bigdir", with_origin=True)
    (r / "node_modules_like").mkdir()
    for i in range(3000):
        (r / "node_modules_like" / f"m{i:04}.js").write_text("x")
    t0 = time.monotonic()
    state = snapshot([str(r)])
    took = time.monotonic() - t0
    assert took < SNAPSHOT_BUDGET_S, took
    assert state[str(r)]["files"]["node_modules_like/"][1] is None
    assert state[str(r)]["coarse"] is True


def test_the_cap_is_the_number_of_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(repo_state, "_ENTRY_CAP", 5)
    r = _repo(tmp_path / "capped", with_origin=True)
    for i in range(6):
        (r / f"g{i}.tmp").write_text("x")
    assert snapshot([str(r)])[str(r)]["coarse"] is True
    for i in range(6):
        (r / f"g{i}.tmp").unlink()
    for i in range(4):
        (r / f"g{i}.tmp").write_text("x")
    assert snapshot([str(r)])[str(r)]["coarse"] is False


def test_git_is_asked_without_taking_optional_locks(monkeypatch):
    """A review's picture of git is now taken around each of its commands, beside the other agents'
    own git commands; a `git status` that refreshes the index takes index.lock and makes theirs fail."""
    import glyph.agent.repo_state as rs
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw.get("env") or {})
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(rs.subprocess, "run", fake_run)
    rs._git(".", "status")
    assert seen.get("GIT_OPTIONAL_LOCKS") == "0"
