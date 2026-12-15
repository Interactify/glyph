"""A shift must start from the default branch, not from wherever the checkout was left.

Found live: `acme.example` was sitting on `improve/fix-068c47e5f66a12d0` — yesterday's fix
branch, clean. `_autopilot_recover_tree` returned ok on sight of a clean tree without ever asking
which branch that was, so the shift would have started there. `dispatch_fix_run` bases a fix on
`improve/autopilot`'s tip when it exists and otherwise on HEAD, so every new fix in that repository
would have been stacked on yesterday's unmerged commit — and in ship mode, its PR opened from a
branch carrying it."""
import pytest


def _git(seen, *, branch, dirty=""):
    async def run(argv, cwd):
        seen.append((tuple(argv), cwd))
        if argv[:3] == ["git", "status", "--porcelain"]:
            return dirty
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"] and argv[3] == "HEAD":
            return branch + "\n"
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:      # origin/HEAD
            return "origin/main\n"
        if argv[:2] == ["git", "checkout"]:
            nonlocal_branch[0] = argv[2]
            return ""
        return ""
    nonlocal_branch = [branch]
    return run, nonlocal_branch


@pytest.mark.asyncio
async def test_a_clean_tree_left_on_a_fix_branch_is_returned_to_the_default(tmp_path, monkeypatch):
    from glyph import server
    seen = []
    checked_out = []

    async def run(argv, cwd):
        seen.append(tuple(argv))
        if argv[:3] == ["git", "status", "--porcelain"]:
            return ""                                     # clean
        if argv == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return ("main\n" if checked_out else "improve/fix-068c47e5\n")
        if argv == ["git", "rev-parse", "--abbrev-ref", "origin/HEAD"]:
            return "origin/main\n"
        if argv[:2] == ["git", "checkout"]:
            checked_out.append(argv[2])
            return ""
        return ""
    monkeypatch.setattr(server, "_run_command", run)

    res = await server._autopilot_recover_tree("/repo")
    assert res["ok"] is True
    assert checked_out == ["main"]
    assert ("git", "commit") != tuple(seen[0][:2])         # nothing was committed — it was clean


@pytest.mark.asyncio
async def test_a_clean_tree_already_on_the_default_is_left_alone(monkeypatch):
    from glyph import server

    async def run(argv, cwd):
        if argv[:3] == ["git", "status", "--porcelain"]:
            return ""
        if argv == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return "main\n"
        if argv == ["git", "rev-parse", "--abbrev-ref", "origin/HEAD"]:
            return "origin/main\n"
        if argv[:2] == ["git", "checkout"]:
            raise AssertionError("switched branch on a checkout that was already correct")
        return ""
    monkeypatch.setattr(server, "_run_command", run)
    assert (await server._autopilot_recover_tree("/repo"))["ok"] is True


@pytest.mark.asyncio
async def test_it_refuses_to_start_on_the_users_own_branch(monkeypatch):
    """Clean, but parked on someone's feature branch. Basing every fix of an unattended shift on it
    — and in ship mode opening PRs from it — is not a decision to make silently."""
    from glyph import server

    async def run(argv, cwd):
        if argv[:3] == ["git", "status", "--porcelain"]:
            return ""
        if argv == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return "feat/new-editor\n"
        if argv == ["git", "rev-parse", "--abbrev-ref", "origin/HEAD"]:
            return "origin/main\n"
        if argv[:2] == ["git", "checkout"]:
            raise AssertionError("moved the user off their own branch")
        return ""
    monkeypatch.setattr(server, "_run_command", run)

    res = await server._autopilot_recover_tree("/repo")
    assert res["ok"] is False
    assert "feat/new-editor" in res["error"] and "main" in res["error"]


@pytest.mark.asyncio
async def test_a_dirty_tree_on_the_users_branch_still_refuses_as_before(monkeypatch):
    from glyph import server

    async def run(argv, cwd):
        if argv[:3] == ["git", "status", "--porcelain"]:
            return " M package-lock.json\n"
        if argv == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return "main\n"
        return ""
    monkeypatch.setattr(server, "_run_command", run)

    res = await server._autopilot_recover_tree("/repo")
    assert res["ok"] is False
    assert "uncommitted changes on 'main'" in res["error"]


@pytest.mark.asyncio
async def test_a_folder_that_is_not_a_git_repo_starts_as_it_always_did(monkeypatch):
    """`git rev-parse` prints nothing there. An absence is not evidence of being on the wrong
    branch — inventing a refusal out of it would stop every non-git project from ever starting."""
    from glyph import server

    async def run(argv, cwd):
        return ""                                        # every git call comes back empty
    monkeypatch.setattr(server, "_run_command", run)
    assert (await server._autopilot_recover_tree("/not-a-repo"))["ok"] is True


@pytest.mark.asyncio
async def test_a_detached_head_is_restored_rather_than_refused(monkeypatch):
    from glyph import server
    checked_out = []

    async def run(argv, cwd):
        if argv[:3] == ["git", "status", "--porcelain"]:
            return ""
        if argv == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return ("main\n" if checked_out else "HEAD\n")
        if argv == ["git", "rev-parse", "--abbrev-ref", "origin/HEAD"]:
            return "origin/main\n"
        if argv[:2] == ["git", "checkout"]:
            checked_out.append(argv[2])
            return ""
        return ""
    monkeypatch.setattr(server, "_run_command", run)

    assert (await server._autopilot_recover_tree("/repo"))["ok"] is True
    assert checked_out == ["main"]


@pytest.mark.asyncio
async def test_a_repo_with_no_origin_head_still_starts(monkeypatch):
    """`refs/remotes/origin/HEAD` is written by `clone` or an explicit `remote set-head`, so a repo
    created locally and pushed has none — including the user's own `acme.example`. The old form
    printed the literal `origin/HEAD` there, which split to the string "HEAD", so a clean checkout
    on `main` was refused with "switch back to 'HEAD' first" and the whole shift stopped."""
    from glyph import server

    async def run(argv, cwd):
        if argv[:3] == ["git", "status", "--porcelain"]:
            return ""
        if argv == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return "main\n"
        if argv[:2] == ["git", "symbolic-ref"]:
            return ""                                    # no origin/HEAD in this repo
        if argv[:2] == ["git", "checkout"]:
            raise AssertionError("moved a checkout that was already on the default branch")
        return ""
    monkeypatch.setattr(server, "_run_command", run)
    assert (await server._autopilot_recover_tree("/repo"))["ok"] is True


@pytest.mark.asyncio
async def test_the_literal_origin_head_string_is_not_read_as_a_branch(monkeypatch):
    """Belt and braces: the older `rev-parse --abbrev-ref` form is what produced it, and any command
    that answers `origin/HEAD` must not be read as a branch called HEAD."""
    from glyph import server

    async def run(argv, cwd):
        return "origin/HEAD\n" if argv[:2] == ["git", "symbolic-ref"] else ""
    monkeypatch.setattr(server, "_run_command", run)
    assert await server._default_branch("/repo") in ("main", "master")


# A project can nominate a WORKING LINE — a branch autopilot works on instead of the repository's
# default. This guard was written when "where a shift starts" and "the default branch" were the same
# thing. With a line set, `ensure_on_work_branch` puts the checkout on it at dispatch and the run
# restores it there — so the next shift found `beta` and refused to start: "the checkout is on
# 'beta', not 'main' — every fix would be based on it". Two of today's features, contradicting.

@pytest.mark.asyncio
async def test_the_working_line_is_where_a_shift_starts_when_one_is_set(tmp_path, monkeypatch):
    from glyph import server

    async def run(argv, cwd):
        if argv[:3] == ["git", "status", "--porcelain"]:
            return ""
        if argv == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return "beta\n"
        if argv == ["git", "rev-parse", "--abbrev-ref", "origin/HEAD"]:
            return "origin/main\n"
        return ""
    monkeypatch.setattr(server, "_run_command", run)

    assert (await server._autopilot_recover_tree("/repo", "beta"))["ok"] is True
    # and without a line, that same checkout is still refused — the old rule is intact
    refused = await server._autopilot_recover_tree("/repo")
    assert refused["ok"] is False and "beta" in refused["error"]


@pytest.mark.asyncio
async def test_a_leftover_fix_branch_is_returned_to_the_working_line_not_the_default(tmp_path, monkeypatch):
    """Restoring to `main` would put the next fix's base back on the wrong line — the whole point of
    nominating one is that the work is cut from it."""
    from glyph import server
    checked_out = []

    async def run(argv, cwd):
        if argv[:3] == ["git", "status", "--porcelain"]:
            return ""
        if argv == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return (checked_out[-1] + "\n") if checked_out else "improve/fix-abc\n"
        if argv == ["git", "rev-parse", "--abbrev-ref", "origin/HEAD"]:
            return "origin/main\n"
        if argv[:2] == ["git", "checkout"]:
            checked_out.append(argv[2])
            return ""
        return ""
    monkeypatch.setattr(server, "_run_command", run)

    res = await server._autopilot_recover_tree("/repo", "beta")
    assert res["ok"] is True and checked_out == ["beta"]


@pytest.mark.asyncio
async def test_the_users_own_branch_is_still_refused_even_with_a_line_set(tmp_path, monkeypatch):
    from glyph import server

    async def run(argv, cwd):
        if argv[:3] == ["git", "status", "--porcelain"]:
            return ""
        if argv == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return "feature/my-work\n"
        if argv == ["git", "rev-parse", "--abbrev-ref", "origin/HEAD"]:
            return "origin/main\n"
        return ""
    monkeypatch.setattr(server, "_run_command", run)

    res = await server._autopilot_recover_tree("/repo", "beta")
    assert res["ok"] is False
    assert "beta" in res["error"], "the refusal must name the branch a shift actually starts from"


@pytest.mark.asyncio
async def test_a_clean_default_branch_is_moved_onto_the_line_not_refused(tmp_path, monkeypatch):
    """Nominating a line does not check it out anywhere — `create_work_branch` only makes the ref —
    so every repository stays clean on `main`. Refusing that is refusing the FIRST shift after the
    line is set, in every repository at once, before any of them is even looked at. `main` is not
    someone's working branch here; it is where the line was cut from, and a clean tree loses nothing
    by moving. Only a branch that is neither is still refused."""
    from glyph import server
    checked_out = []

    async def run(argv, cwd):
        if argv[:3] == ["git", "status", "--porcelain"]:
            return ""
        if argv == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return (checked_out[-1] + "\n") if checked_out else "main\n"
        if argv == ["git", "rev-parse", "--abbrev-ref", "origin/HEAD"]:
            return "origin/main\n"
        if argv[:2] == ["git", "checkout"]:
            checked_out.append(argv[2])
            return ""
        return ""
    monkeypatch.setattr(server, "_run_command", run)

    res = await server._autopilot_recover_tree("/repo", "beta")
    assert res["ok"] is True and checked_out == ["beta"]


@pytest.mark.asyncio
async def test_an_atlas_only_dirty_tree_is_dirt_like_any_other(monkeypatch):
    """A tree whose only change was under `docs/atlas/` read as CLEAN here, so the person's edit
    was carried onto another branch by the `git checkout` below instead of being left where they
    could commit it — while the source-control bar, which no longer hides that file, was offering
    them exactly that. Same tree, two answers."""
    from glyph import server

    async def run(argv, cwd):
        if argv[:3] == ["git", "status", "--porcelain"]:
            return " M docs/atlas/manifest.json\n"
        if argv == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return "main\n"
        if argv[:2] == ["git", "checkout"]:
            raise AssertionError("carried the person's edit onto another branch")
        return ""
    monkeypatch.setattr(server, "_run_command", run)

    res = await server._autopilot_recover_tree("/repo")
    assert res["ok"] is False
    assert "uncommitted changes on 'main'" in res["error"]
