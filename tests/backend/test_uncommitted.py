"""Offering to commit what blocks a shift, instead of refusing and stopping there.

Observed: a shift was refused at 10:00 over one modified `package-lock.json`, and nothing ran for
the next six hours — the person who could have committed it had gone out. The refusal was correct;
being a dead end was not."""
import pytest

from glyph.improve.uncommitted import (commit_uncommitted, describe_uncommitted, parse_porcelain,
                                       suggest_message)


def test_it_reads_the_status_lines_git_actually_prints():
    files = parse_porcelain(" M package-lock.json\n?? notes.txt\nA  src/new.ts\n")
    assert files == [{"code": "M", "path": "package-lock.json"},
                     {"code": "??", "path": "notes.txt"},
                     {"code": "A", "path": "src/new.ts"}]


def test_a_rename_is_the_path_that_exists_now():
    """The left-hand side is gone; staging it or showing it to a person would both be wrong."""
    assert parse_porcelain('R  old/a.ts -> new/a.ts\n') == [{"code": "R", "path": "new/a.ts"}]


def test_a_quoted_path_is_unquoted():
    assert parse_porcelain(' M "src/my file.ts"\n') == [{"code": "M", "path": "src/my file.ts"}]


def test_blank_and_short_lines_are_ignored():
    assert parse_porcelain("\n  \n M a.ts\n") == [{"code": "M", "path": "a.ts"}]


def test_a_lone_lockfile_is_described_as_a_dependency_update():
    """The exact real case: the tail of an `npm audit fix`, left uncommitted."""
    assert suggest_message([{"code": "M", "path": "package-lock.json"}]) == \
        "chore(deps): update package-lock.json"


def test_several_lockfiles_across_a_repo_still_read_as_dependencies():
    msg = suggest_message([{"code": "M", "path": "package-lock.json"},
                           {"code": "M", "path": "web/pnpm-lock.yaml"}])
    assert msg.startswith("chore(deps): update 2 lockfiles")
    assert "web/pnpm-lock.yaml" in msg          # the body still names them


def test_one_ordinary_file_is_named_in_the_subject():
    assert suggest_message([{"code": "M", "path": "src/App.tsx"}]) == "chore: update src/App.tsx"


def test_a_mixed_change_says_how_many_and_lists_them():
    msg = suggest_message([{"code": "M", "path": "src/App.tsx"},
                           {"code": "M", "path": "package-lock.json"}])
    assert msg.splitlines()[0] == "chore: update 2 files"
    assert "- M src/App.tsx" in msg and "- M package-lock.json" in msg


def test_nothing_uncommitted_suggests_nothing():
    assert suggest_message([]) == ""


class FakeGit:
    def __init__(self, dirty=" M package-lock.json\n", *, dirty_after=""):
        self.calls = []
        self._dirty = dirty
        self._after = dirty_after
        self._committed = False

    async def __call__(self, argv, cwd):
        self.calls.append(list(argv))
        if argv[:3] == ["git", "status", "--porcelain"]:
            return self._after if self._committed else self._dirty
        if argv[:3] == ["git", "diff", "--cached"]:
            return "package-lock.json\n" if not self._committed else ""
        if argv[:2] == ["git", "commit"]:
            self._committed = True
            return ""
        if argv[:2] == ["git", "rev-parse"]:
            return "abc1234\n" if self._committed else "0000000\n"
        return ""


async def test_it_describes_what_is_uncommitted():
    git = FakeGit()
    found = await describe_uncommitted("/repo", run_command=git)
    assert found["files"] == [{"code": "M", "path": "package-lock.json"}]
    assert found["message"] == "chore(deps): update package-lock.json"


async def test_it_stages_exactly_the_paths_it_showed(tmp_path):
    """Not `git add -A`: a file that appeared between the screen being drawn and the button being
    pressed must not be swept into a commit nobody decided on."""
    git = FakeGit()
    res = await commit_uncommitted("/repo", "chore(deps): update package-lock.json", run_command=git)
    assert res["ok"] is True and res["sha"] == "abc1234"
    add = next(c for c in git.calls if c[:2] == ["git", "add"])
    assert add == ["git", "add", "--", "package-lock.json"]


async def test_it_commits_as_the_user_without_skipping_hooks():
    """This is their commit on their branch — not the autopilot recovering its own leftover, which
    is the case that legitimately forces an identity and `--no-verify`."""
    git = FakeGit()
    await commit_uncommitted("/repo", "m", run_command=git)
    commit = next(c for c in git.calls if c[:2] == ["git", "commit"])
    assert "--no-verify" not in commit
    assert not any(a == "user.name=glyph-autopilot" for a in commit)


async def test_an_empty_message_is_refused_before_anything_is_staged():
    git = FakeGit()
    res = await commit_uncommitted("/repo", "   ", run_command=git)
    assert res["ok"] is False and "message" in res["error"]
    assert git.calls == []


async def test_a_clean_tree_has_nothing_to_commit():
    git = FakeGit(dirty="")
    res = await commit_uncommitted("/repo", "m", run_command=git)
    assert res["ok"] is False and "nothing uncommitted" in res["error"]


async def test_a_hook_that_refuses_the_commit_is_reported_not_assumed_away():
    """`run_command` swallows exit codes, so a refused commit would otherwise read as success and
    the shift would be refused again seconds later with no explanation. HEAD not moving is the
    thing that says so — see `test_a_hook_that_reformats_a_file_is_not_read_as_a_refusal` for why
    a still-dirty tree does not."""
    class _Refuses(FakeGit):
        async def __call__(self, argv, cwd):
            if argv[:2] == ["git", "commit"]:
                return ""                          # the hook rejected it; HEAD stays put
            if argv[:2] == ["git", "rev-parse"]:
                return "aaaaaaa\n"
            return await super().__call__(argv, cwd)

    res = await commit_uncommitted("/repo", "m", run_command=_Refuses())
    assert res["ok"] is False
    assert "hook" in res["error"] and "package-lock.json" in res["error"]


async def test_paths_that_cannot_be_staged_are_reported():
    class NothingStages(FakeGit):
        async def __call__(self, argv, cwd):
            if argv[:3] == ["git", "diff", "--cached"]:
                return ""
            return await super().__call__(argv, cwd)

    res = await commit_uncommitted("/repo", "m", run_command=NothingStages())
    assert res["ok"] is False and "staged" in res["error"]


# ---------------------------------------------------------------------------
# The commit must be of what the user SAW, in the repository they were looking at.
#
# Both halves were claimed by the docstrings and implemented by neither: the endpoint re-ran
# `git status` at press time and staged whatever it then found, and it resolved the repository by
# part name against whatever project the request happened to name.
# ---------------------------------------------------------------------------

async def test_only_the_paths_the_user_saw_are_staged():
    """A file that appears between the card being drawn and the button being pressed must not be
    committed under a subject that names only the file they approved."""
    staged = []

    committed = []

    async def git(argv, cwd):
        if argv[:2] == ["git", "add"]:
            staged.append(argv[3:])
            return ""
        if argv[:2] == ["git", "commit"]:
            committed.append(argv)
            return ""
        if argv[:3] == ["git", "status", "--porcelain"]:
            # the tree has moved on since the card was drawn
            return " M package-lock.json\n M app.js\n?? scratch.txt\n" if not staged else ""
        if argv[:3] == ["git", "diff", "--cached"]:
            return "package-lock.json\n"
        return "abc1234\n" if committed else "0000000\n"

    res = await commit_uncommitted("/repo", "chore(deps): update package-lock.json",
                                   run_command=git, paths=["package-lock.json"])
    assert res["ok"] is True
    assert staged == [["package-lock.json"]]


async def test_the_commit_names_its_paths_so_the_users_own_index_is_left_alone():
    """`git commit -m` commits the WHOLE INDEX. Anything the user had staged themselves before
    pressing the button went in too, under a subject naming only what the card showed."""
    committed = []

    async def git(argv, cwd):
        if argv[:2] == ["git", "commit"]:
            committed.append(list(argv))
            return ""
        if argv[:3] == ["git", "status", "--porcelain"]:
            return " M package-lock.json\n" if not committed else ""
        if argv[:3] == ["git", "diff", "--cached"]:
            return "package-lock.json\n"
        return "abc1234\n" if committed else "0000000\n"

    await commit_uncommitted("/repo", "m", run_command=git, paths=["package-lock.json"])
    assert committed == [["git", "commit", "-m", "m", "--", "package-lock.json"]]


async def test_a_path_that_is_no_longer_dirty_is_reported_not_committed_blindly():
    """The user pressed Commit on a list that has since been dealt with elsewhere."""
    async def git(argv, cwd):
        if argv[:3] == ["git", "status", "--porcelain"]:
            return ""                              # clean now
        if argv[:3] == ["git", "diff", "--cached"]:
            return ""
        return ""
    res = await commit_uncommitted("/repo", "m", run_command=git, paths=["package-lock.json"])
    assert res["ok"] is False and "staged" in res["error"]


def test_a_non_ascii_filename_is_decoded_not_left_as_octal():
    """`core.quotepath` defaults to true, so git prints a Danish name as octal escapes of its UTF-8
    bytes. Left undecoded, `git add` dies with "pathspec did not match any files", nothing is
    staged, and the card blames .gitignore for a file that is not there — every retry the same."""
    assert parse_porcelain('?? "h\\303\\246ndelse.md"\n') == \
        [{"code": "??", "path": "hændelse.md"}]


def test_a_backslash_and_a_tab_in_a_name_survive_the_round_trip():
    assert parse_porcelain('?? "a\\\\b.txt"\n') == [{"code": "??", "path": "a\\b.txt"}]
    assert parse_porcelain('?? "a\\tb.txt"\n') == [{"code": "??", "path": "a\tb.txt"}]


async def test_an_untracked_directory_is_listed_as_the_files_it_contains():
    """git collapses it to one line with a trailing slash, and `git add -- dir/` then commits
    everything beneath it — a card naming no file inside, and a commit containing several."""
    asked = []

    async def git(argv, cwd):
        asked.append(list(argv))
        return "?? scratch/secrets.txt\n?? scratch/draft.ts\n"

    found = await describe_uncommitted("/repo", run_command=git)
    assert asked[0] == ["git", "status", "--porcelain", "-uall"]
    assert [f["path"] for f in found["files"]] == ["scratch/secrets.txt", "scratch/draft.ts"]
    assert "scratch/secrets.txt" in found["message"] and "scratch/draft.ts" in found["message"]


def test_a_rename_arrow_inside_a_quoted_filename_is_not_a_separator():
    """git C-quotes any path containing a space, so a file called `a -> b.txt` prints as ONE quoted
    path holding the arrow. Splitting on it first yielded `b.txt"` — a name matching nothing, so
    the commit staged nothing and the user was sent to read .gitignore for a file that exists."""
    assert parse_porcelain('?? "a -> b.txt"\n') == [{"code": "??", "path": "a -> b.txt"}]


def test_a_real_rename_of_quoted_paths_still_takes_the_new_one():
    assert parse_porcelain('R  "old name.txt" -> "new name.txt"\n') == \
        [{"code": "R", "path": "new name.txt"}]


async def test_a_hook_that_reformats_a_file_is_not_read_as_a_refusal():
    """A pre-commit hook that rewrites a file leaves it dirty again straight after a perfectly good
    commit. Reading that as a refusal told the user nothing was committed while the commit sat on
    their branch — and since the card stays up on failure, each press added another duplicate."""
    heads = ["aaaaaaa"]

    async def git(argv, cwd):
        if argv[:2] == ["git", "commit"]:
            heads.append("bbbbbbb")
            return ""
        if argv[:3] == ["git", "status", "--porcelain"]:
            return " M app.js\n"                  # the hook reformatted it — still dirty
        if argv[:3] == ["git", "diff", "--cached"]:
            return "app.js\n"
        if argv[:2] == ["git", "rev-parse"]:
            return heads[-1] + "\n"
        return ""

    res = await commit_uncommitted("/repo", "chore: update app.js", run_command=git,
                                   paths=["app.js"])
    assert res["ok"] is True and res["sha"] == "bbbbbbb"


async def test_a_hook_that_actually_refuses_is_still_reported():
    async def git(argv, cwd):
        if argv[:3] == ["git", "status", "--porcelain"]:
            return " M app.js\n"
        if argv[:3] == ["git", "diff", "--cached"]:
            return "app.js\n"
        if argv[:2] == ["git", "rev-parse"]:
            return "aaaaaaa\n"                    # HEAD never moved
        return ""

    res = await commit_uncommitted("/repo", "m", run_command=git, paths=["app.js"])
    assert res["ok"] is False and "hook" in res["error"]


@pytest.mark.asyncio
async def test_a_leftover_atlas_file_can_be_committed_from_the_app():
    """`docs/atlas/` was hidden from this list while Glyph generated it — which meant the source-
    control bar never showed those files and they could not be committed from the app at all. The
    atlas is deleted; a file there is the person's own and is offered like any other."""
    async def rc(argv, root):
        return " M docs/atlas/manifest.json\n M src/app.py\n"

    got = await describe_uncommitted("/repo", run_command=rc)
    assert [f["path"] for f in got["files"]] == ["docs/atlas/manifest.json", "src/app.py"]
    assert got["message"]
