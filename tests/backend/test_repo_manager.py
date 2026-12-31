import pytest
import pytest_asyncio
from glyph.persistence.db import Database
from glyph.github.manager import RepoManager, parse_repo_url


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class FakeRunner:
    """Records (program, args, cwd) calls; returns scripted (rc, out, err)."""
    def __init__(self):
        self.calls = []
        self.script = {}     # (program, first_arg) -> (rc, out, err)
    async def __call__(self, program, args, cwd, env):
        self.calls.append((program, list(args), cwd, dict(env or {})))
        return self.script.get((program, args[0] if args else ""), (0, "", ""))


def test_parse_repo_url():
    assert parse_repo_url("https://github.com/Octo/Hello.git") == ("Octo", "Hello", "Octo__Hello")
    assert parse_repo_url("https://github.com/a/b") == ("a", "b", "a__b")
    import pytest
    with pytest.raises(ValueError):
        parse_repo_url("https://gitlab.com/a/b")


async def test_add_and_clone_registers_row_and_never_writes_token(db, tmp_path):
    r = FakeRunner()
    r.script[("git", "symbolic-ref")] = (0, "refs/remotes/origin/main\n", "")
    mgr = RepoManager(db, token_getter=lambda: "secrettoken",
                      workspace=str(tmp_path / "ws"), runner=r)
    row = await mgr.add_and_clone("https://github.com/octo/hello")
    assert row["slug"] == "octo__hello"
    assert row["local_path"].endswith("/repos/octo__hello")
    assert row["default_branch"] == "main"
    # the clone remote URL passed to git must be the plain URL (no token embedded)
    # NOTE: -c must be a *global* option (before the subcommand), not `clone -c ...`:
    # `git clone -c http.extraheader=...` persists the header into the new repo's
    # .git/config (verified empirically) which would write the token to disk —
    # violating the "never on disk" requirement. So "clone" is not args[0].
    clone = next(c for c in r.calls if c[0] == "git" and "clone" in c[1])
    assert "secrettoken" not in " ".join(clone[1])
    assert "https://github.com/octo/hello" in " ".join(clone[1])
    # auth rides in GIT_CONFIG_* environment entries — not the URL, not argv, never persisted by clone
    assert clone[3].get("GIT_CONFIG_KEY_0") == "http.extraheader"
    assert not any("extraheader" in a for a in clone[1])


async def test_push_gated_result_shape(db, tmp_path):
    r = FakeRunner()
    r.script[("git", "rev-parse")] = (0, "feature-x\n", "")
    mgr = RepoManager(db, token_getter=lambda: "pushsecrettoken", workspace=str(tmp_path / "ws"), runner=r)
    await db.add_github_repo("a__b", "https://github.com/a/b",
                             str(tmp_path / "ws/repos/a__b"), "main")
    out = await mgr.push("a__b")
    assert out["ok"] is True
    # same reasoning as above: `git push -c ...` is a git usage error (push has no
    # -c of its own), so -c must precede "push" as a global option -> not args[0].
    push = next(c for c in r.calls if c[0] == "git" and "push" in c[1])
    assert "pushsecrettoken" not in " ".join(push[1])   # raw token not in argv
    assert push[3].get("GIT_CONFIG_KEY_0") == "http.extraheader"


@pytest.mark.parametrize("method,args", [
    ("push", ("o__r", "--mirror")),
    ("push_and_open_pr", ("o__r", "--mirror", "title", "body")),
])
async def test_push_entry_points_reject_option_like_refspecs_before_git(db, tmp_path, method, args):
    r = FakeRunner()
    mgr = RepoManager(db, token_getter=lambda: "t", workspace=str(tmp_path / "ws"), runner=r)
    await db.add_github_repo("o__r", "https://github.com/o/r", "/tmp/x", "main")

    out = await getattr(mgr, method)(*args)

    assert out["ok"] is False
    assert "invalid" in out["error"].lower()
    assert r.calls == [], "an invalid refspec must never reach git"


async def test_push_accepts_branch_and_refspec_forms(db, tmp_path):
    r = FakeRunner()
    mgr = RepoManager(db, token_getter=lambda: "t", workspace=str(tmp_path / "ws"), runner=r)
    await db.add_github_repo("o__r", "https://github.com/o/r", "/tmp/x", "main")

    for branch in ("feature/x", "HEAD", "+local-merge:beta", ":old-branch"):
        out = await mgr.push("o__r", branch)
        assert out["ok"] is True, (branch, out)
        push = next(c for c in reversed(r.calls) if c[0] == "git" and "push" in c[1])
        assert push[1][-1] == branch


async def test_status_reports_git_failure(db, tmp_path):
    r = FakeRunner()
    r.script[("git", "status")] = (128, "", "fatal: not a git repository")
    mgr = RepoManager(db, token_getter=lambda: "t", workspace=str(tmp_path / "ws"), runner=r)
    await db.add_github_repo("a__b", "https://github.com/a/b",
                             str(tmp_path / "ws/repos/a__b"), "main")
    out = await mgr.status("a__b")
    assert out["ok"] is False and "not a git" in out["error"]


async def test_status_reports_branch_and_clean(db, tmp_path):
    r = FakeRunner()
    r.script[("git", "rev-parse")] = (0, "main\n", "")   # _current_branch
    mgr = RepoManager(db, token_getter=lambda: "t", workspace=str(tmp_path / "ws"), runner=r)
    await db.add_github_repo("a__b", "https://github.com/a/b",
                             str(tmp_path / "ws/repos/a__b"), "main")
    out = await mgr.status("a__b")
    assert out["ok"] is True and out["branch"] == "main" and out["dirty"] is False


# --- issue surface (Slice 1) ---
async def _mgr_with_repo(db, tmp_path, out):
    r = FakeRunner()
    r.script[("gh", "issue")] = (0, out, "")
    r.script[("gh", "pr")] = (0, out, "")
    mgr = RepoManager(db, token_getter=lambda: "t", workspace=str(tmp_path / "ws"), runner=r)
    await db.add_github_repo("o__r", "https://github.com/o/r", "/tmp/x", "main")
    return mgr, r


async def test_list_issues_calls_gh_and_parses_json(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    mgr, r = await _mgr_with_repo(db, tmp_path, '[{"number":4,"title":"bug","state":"OPEN"}]')
    res = await mgr.list_issues("o__r", state="open")
    assert res["ok"] is True and res["issues"][0]["number"] == 4
    prog, argv, _cwd, _env = r.calls[-1]
    assert prog == "gh" and argv[:2] == ["issue", "list"]
    assert "--state" in argv and "open" in argv


async def test_read_issue_requests_comments(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    mgr, r = await _mgr_with_repo(db, tmp_path, '{"number":4,"title":"bug","body":"x","comments":[]}')
    res = await mgr.read_issue("o__r", 4)
    assert res["ok"] is True and res["issue"]["number"] == 4
    assert r.calls[-1][1][:2] == ["issue", "view"]
    assert "--comments" in r.calls[-1][1]


async def test_comment_issue_posts_body(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    mgr, r = await _mgr_with_repo(db, tmp_path, "https://github.com/o/r/issues/4#c1")
    res = await mgr.comment_issue("o__r", 4, "looks good")
    assert res["ok"] is True
    assert r.calls[-1][1][:2] == ["issue", "comment"]
    assert "looks good" in r.calls[-1][1]


async def test_create_issue_returns_url(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    mgr, r = await _mgr_with_repo(db, tmp_path, "https://github.com/o/r/issues/9")
    res = await mgr.create_issue("o__r", "Race in fetch", "body", labels=["bug"])
    assert res["ok"] is True and res["issue_url"].endswith("/issues/9")
    assert r.calls[-1][1][:2] == ["issue", "create"]
    assert "--label" in r.calls[-1][1] and "bug" in r.calls[-1][1]


# --- PR review surface (Slice 3) ---
async def test_list_prs_calls_gh(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    mgr, r = await _mgr_with_repo(db, tmp_path, '[{"number":7,"title":"feat","state":"OPEN"}]')
    res = await mgr.list_prs("o__r", state="open")
    assert res["ok"] is True and res["pulls"][0]["number"] == 7
    assert r.calls[-1][1][:2] == ["pr", "list"]


# --- find_pr_for_branch (session delivery status) ---
async def test_find_pr_for_branch_reports_the_open_pr(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    mgr, r = await _mgr_with_repo(
        db, tmp_path, '[{"number":9,"url":"https://github.com/o/r/pull/9","state":"OPEN"}]')
    res = await mgr.find_pr_for_branch("o__r", "fix/x")
    assert res["ok"] is True and res["pulls"][0]["number"] == 9
    argv = r.calls[-1][1]
    assert argv[:2] == ["pr", "list"]
    assert "--head" in argv and "fix/x" in argv
    assert "--state" in argv and "open" in argv


async def test_find_pr_for_branch_reports_none(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    mgr, r = await _mgr_with_repo(db, tmp_path, "[]")
    res = await mgr.find_pr_for_branch("o__r", "fix/x")
    assert res["ok"] is True and res["pulls"] == []


async def test_find_pr_for_branch_needs_gh(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: False)
    mgr, _r = await _mgr_with_repo(db, tmp_path, "[]")
    res = await mgr.find_pr_for_branch("o__r", "fix/x")
    assert res["ok"] is False and "gh" in res["error"]


async def test_read_pr_includes_diff(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    # first gh call returns json, second returns the diff text — script both under ("gh","pr")
    r = FakeRunner()
    r.script[("gh", "pr")] = (0, '{"number":7,"title":"feat","body":"b","comments":[]}', "")
    mgr = RepoManager(db, token_getter=lambda: "t", workspace=str(tmp_path / "ws"), runner=r)
    await db.add_github_repo("o__r", "https://github.com/o/r", "/tmp/x", "main")
    res = await mgr.read_pr("o__r", 7)
    assert res["ok"] is True and res["pr"]["number"] == 7
    assert any(c[1][:2] == ["pr", "view"] for c in r.calls)
    assert any(c[1][:2] == ["pr", "diff"] for c in r.calls)


async def test_comment_pr_posts_body(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    mgr, r = await _mgr_with_repo(db, tmp_path, "https://github.com/o/r/pull/7#c1")
    res = await mgr.comment_pr("o__r", 7, "nice")
    assert res["ok"] is True and r.calls[-1][1][:2] == ["pr", "comment"]
    assert "nice" in r.calls[-1][1]


async def test_review_pr_maps_event(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    mgr, r = await _mgr_with_repo(db, tmp_path, "")
    await mgr.review_pr("o__r", 7, "approve", "LGTM")
    argv = r.calls[-1][1]
    assert argv[:2] == ["pr", "review"] and "--approve" in argv and "LGTM" in argv
    await mgr.review_pr("o__r", 7, "request_changes", "fix")
    assert "--request-changes" in r.calls[-1][1]


# --- two-way sync + push-and-open-PR (GitHub sync feature) ---
class SyncRunner:
    """Keys scripted results on the git subcommand found anywhere in args (auth-wrapped calls
    prepend `-c http.extraheader=...`, so keying on args[0] would collide fetch with push)."""
    _SUBCMDS = ("status", "rev-parse", "fetch", "rebase", "push", "ls-remote")

    def __init__(self):
        self.calls = []
        self.script = {}     # subcommand -> (rc, out, err)
        #: subcommand -> callable(args) -> (rc, out, err), for a program whose answer depends on
        #: WHICH call it is (merge_pr asks gh twice: the merge, then why it was refused).
        self.fn = {}

    def _subcmd(self, args):
        for a in args:
            if a in self._SUBCMDS:
                return a
        return ""

    async def __call__(self, program, args, cwd, env):
        self.calls.append((program, list(args), cwd, dict(env or {})))
        sub = self._subcmd(args)
        if sub and sub in self.fn:
            return self.fn[sub](list(args))
        if program == "gh":
            if "gh" in self.fn:
                return self.fn["gh"](list(args))
            return self.script.get("gh", (0, "", ""))
        return self.script.get(self._subcmd(args), (0, "", ""))


async def _sync_mgr(db, tmp_path, r):
    mgr = RepoManager(db, token_getter=lambda: "synctoken", workspace=str(tmp_path / "ws"), runner=r)
    await db.add_github_repo("o__r", "https://github.com/o/r", str(tmp_path / "ws/repos/o__r"), "main")
    return mgr


async def test_sync_pulls_then_pushes(db, tmp_path):
    r = SyncRunner()
    r.script["status"] = (0, "", "")            # clean tree
    r.script["rev-parse"] = (0, "main\n", "")   # current branch
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.sync("o__r")
    assert out["ok"] is True and out["branch"] == "main" and out["pushed"] is True
    # fetch + push are auth'd (raw token never in argv, auth rides in GIT_CONFIG_* env entries)
    fetch = next(c for c in r.calls if "fetch" in c[1])
    push = next(c for c in r.calls if "push" in c[1])
    for c in (fetch, push):
        assert "synctoken" not in " ".join(c[1])
        assert c[3].get("GIT_CONFIG_KEY_0") == "http.extraheader"
    # rebase replays local commits onto origin/<branch>
    assert any("origin/main" in c[1] for c in r.calls if "rebase" in c[1])


async def test_sync_refuses_dirty_tree(db, tmp_path):
    r = SyncRunner()
    r.script["status"] = (0, " M app.py\n", "")   # uncommitted changes
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.sync("o__r")
    assert out["ok"] is False and "uncommitted" in out["error"]
    assert not any("fetch" in c[1] for c in r.calls)   # never touched the network


async def test_sync_surfaces_push_error_without_failing_pull(db, tmp_path):
    r = SyncRunner()
    r.script["status"] = (0, "", "")
    r.script["rev-parse"] = (0, "main\n", "")
    r.script["push"] = (1, "", "remote: Write access not granted")
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.sync("o__r")
    assert out["ok"] is True and out["pushed"] is False
    assert "Write access not granted" in out["push_error"]


async def test_sync_aborts_on_rebase_conflict(db, tmp_path):
    r = SyncRunner()
    r.script["status"] = (0, "", "")
    r.script["rev-parse"] = (0, "main\n", "")
    r.script["rebase"] = (1, "", "CONFLICT (content): Merge conflict in src/app.ts")
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.sync("o__r")
    # The error carries git's own reason now, rather than asserting "diverged" for every failure —
    # see test_sync_reports_gits_own_reason_when_the_rebase_fails.
    assert out["ok"] is False and "Merge conflict in src/app.ts" in out["error"]
    assert any(c[1][-1] == "--abort" for c in r.calls if "rebase" in c[1])   # aborted, not left half-applied
    assert not any("push" in c[1] for c in r.calls)                          # never pushed a broken rebase


async def test_push_and_open_pr_pushes_then_creates_pr(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = SyncRunner()
    r.script["gh"] = (0, "https://github.com/o/r/pull/12\n", "")
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.push_and_open_pr("o__r", "improve/autopilot", "Autopilot improvements", "body")
    assert out["ok"] is True and out["pr_url"].endswith("/pull/12")
    push = next(c for c in r.calls if "push" in c[1])
    assert "synctoken" not in " ".join(push[1]) and "improve/autopilot" in push[1]
    gh = next(c for c in r.calls if c[0] == "gh")
    assert gh[1][:2] == ["pr", "create"] and "--head" in gh[1] and "improve/autopilot" in gh[1]


async def test_push_and_open_pr_reports_push_failure(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = SyncRunner()
    r.script["push"] = (1, "", "remote: Write access not granted")
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.push_and_open_pr("o__r", "improve/autopilot", "t", "b")
    assert out["ok"] is False and "Write access" in out["error"]
    assert not any(c[0] == "gh" for c in r.calls)   # no PR attempted after a failed push


# --- labels on a PR, and merging one from inside Glyph -------------------------------------------

async def test_open_pr_passes_labels_through(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = SyncRunner()
    r.script["gh"] = (0, "https://github.com/o/r/pull/12\n", "")
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.open_pr("o__r", "t", "b", labels=["glyph", "severity:high"])
    assert out["ok"] is True
    gh = next(c for c in r.calls if c[0] == "gh")
    assert gh[1].count("--label") == 2
    assert "glyph" in gh[1] and "severity:high" in gh[1]


async def test_open_pr_without_labels_is_unchanged(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = SyncRunner()
    r.script["gh"] = (0, "https://github.com/o/r/pull/12\n", "")
    mgr = await _sync_mgr(db, tmp_path, r)
    await mgr.open_pr("o__r", "t", "b")
    gh = next(c for c in r.calls if c[0] == "gh")
    assert "--label" not in gh[1]


async def test_merge_pr_squashes_and_deletes_the_branch_by_default(db, tmp_path, monkeypatch):
    """Squash keeps the default branch readable — one fix, one commit — and the fix branch has no
    further use once it is in."""
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = SyncRunner()
    r.script["gh"] = (0, "", "")
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.merge_pr("o__r", 72)
    assert out["ok"] is True and out["number"] == 72
    gh = next(c for c in r.calls if c[0] == "gh")
    assert gh[1][:3] == ["pr", "merge", "72"]
    assert "--squash" in gh[1] and "--delete-branch" in gh[1]


async def test_merge_pr_honours_another_strategy(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = SyncRunner()
    r.script["gh"] = (0, "", "")
    mgr = await _sync_mgr(db, tmp_path, r)
    await mgr.merge_pr("o__r", 5, strategy="rebase")
    gh = next(c for c in r.calls if c[0] == "gh")
    assert "--rebase" in gh[1] and "--squash" not in gh[1]


async def test_merge_pr_refuses_an_unknown_strategy(db, tmp_path, monkeypatch):
    """The strategy reaches gh as a flag — it is never interpolated from unvalidated input."""
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = SyncRunner()
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.merge_pr("o__r", 5, strategy="--admin")
    assert out["ok"] is False and "strategy" in out["error"]
    assert not any(c[0] == "gh" for c in r.calls)


async def test_merge_pr_never_waits_on_external_ci(db, tmp_path, monkeypatch):
    """Glyph's gate already ran the suite and the build on this exact commit, locally. `--auto` would
    hand the decision to GitHub Actions and merge later, out of sight."""
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = SyncRunner()
    r.script["gh"] = (0, "", "")
    mgr = await _sync_mgr(db, tmp_path, r)
    await mgr.merge_pr("o__r", 72)
    gh = next(c for c in r.calls if c[0] == "gh")
    assert "--auto" not in gh[1]


async def test_merge_pr_surfaces_a_refusal(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = SyncRunner()
    r.script["gh"] = (1, "", "Pull request is not mergeable: the merge commit cannot be cleanly created")
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.merge_pr("o__r", 72)
    assert out["ok"] is False and "not mergeable" in out["error"]


async def test_merge_pr_needs_the_gh_cli(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: False)
    r = SyncRunner()
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.merge_pr("o__r", 72)
    assert out["ok"] is False and "gh" in out["error"]


async def test_sync_refuses_an_atlas_only_dirty_tree_like_any_other(db, tmp_path):
    """`sync` used to wave a leftover `docs/atlas/` through its own clean-tree guard — but `git
    rebase` has its own rule and refuses any dirty tree, so the exemption held right up to the point
    it mattered and the pull silently never landed: after merging PR #72 from Glyph, the clone sat
    one commit behind with `docs/atlas` modified. The atlas is deleted and a change there is the
    person's own uncommitted work, so the guard now says so instead of rebasing over it."""
    r = SyncRunner()
    r.script["status"] = (0, " M docs/atlas/manifest.json\n", "")   # atlas-only dirt
    r.script["rev-parse"] = (0, "main\n", "")
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.sync("o__r")
    assert out["ok"] is False and "uncommitted changes" in out["error"]
    assert not any("rebase" in c[1] for c in r.calls), "nothing should have been rebased over"


async def test_sync_still_autostashes_as_belt_and_braces(db, tmp_path):
    """The guard above is what closes the gap now, but a tree that turns dirty between the status
    call and the rebase would reopen it. The flag stays, before the verb (it is a global option)."""
    r = SyncRunner()
    r.script["status"] = (0, "", "")
    r.script["rev-parse"] = (0, "main\n", "")
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.sync("o__r")
    assert out["ok"] is True
    rebase = next(c for c in r.calls if "rebase" in c[1])
    assert "-c" in rebase[1] and "rebase.autoStash=true" in rebase[1]
    assert rebase[1].index("-c") < rebase[1].index("rebase")        # global option, before the verb


async def test_status_reports_a_leftover_atlas_as_dirt(db, tmp_path):
    """`status` answered `dirty: false` on a tree whose only change was under `docs/atlas/`, so the
    person was told their repository was clean while their edit sat uncommitted in it."""
    r = SyncRunner()
    r.script["status"] = (0, "## main...origin/main\n M docs/atlas/manifest.json\n", "")
    r.script["rev-parse"] = (0, "main\n", "")
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.status("o__r")
    assert out["ok"] is True and out["dirty"] is True


async def test_sync_reports_gits_own_reason_when_the_rebase_fails(db, tmp_path):
    """"diverged from origin with conflicts" was asserted for every failure, including a dirty tree —
    which sent you looking for a conflict that was not there."""
    r = SyncRunner()
    r.script["status"] = (0, "", "")
    r.script["rev-parse"] = (0, "main\n", "")
    r.script["rebase"] = (1, "", "error: cannot rebase: You have unstaged changes.")
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.sync("o__r")
    assert out["ok"] is False
    assert "unstaged changes" in out["error"]                      # what git actually said
    assert any(c[1][-1] == "--abort" for c in r.calls if "rebase" in c[1])


def test_an_ssh_remote_is_a_github_repo_too():
    """Every remote on a four-repo solution a developer actually works in was SSH — `git clone git@`
    is what you get from GitHub's own clone button, and it is what `git remote -v` shows. Reading
    only the HTTPS form meant a repository already checked out on disk could not be recognised as a
    GitHub repository at all.

    The slug is identical either way, so a repo adopted from an SSH remote and one cloned over HTTPS
    are the same registered repo, not two."""
    from glyph.github.manager import parse_repo_url

    assert parse_repo_url("git@github.com:example/acme-api.git") == (
        "example", "acme-api", "example__acme-api")
    # A name containing dots must survive: only a trailing `.git` is the suffix.
    assert parse_repo_url("git@github.com:example/acme.example.git") == (
        "example", "acme.example", "example__acme.example")
    assert parse_repo_url("ssh://git@github.com/example/acme.example") == (
        "example", "acme.example", "example__acme.example")
    # The HTTPS form is untouched, and both spellings yield the SAME slug.
    assert (parse_repo_url("https://github.com/example/acme-api")[2]
            == parse_repo_url("git@github.com:example/acme-api.git")[2])
    # Somebody else's host is still refused.
    for bad in ("git@gitlab.com:acme/thing.git", "git@github.com.evil.net:acme/thing.git", "", "nope"):
        with pytest.raises(ValueError):
            parse_repo_url(bad)


async def test_adopt_local_registers_the_folder_you_already_work_in(db, tmp_path):
    """A multi-repo project's parts are folders the user already has checked out. Cloning them again
    into Glyph's workspace would leave two copies of every repository — the scan pointing at one and
    Glyph committing in the other — so adoption registers the folder as it stands.

    Everything else in RepoManager already reads `local_path` off the row for each operation; only
    `add_and_clone` forces a workspace path. So this is the whole difference: no clone, and the URL
    is read from the folder's own remote rather than typed."""
    work = tmp_path / "acme-api"
    work.mkdir()
    r = FakeRunner()
    r.script[("git", "remote")] = (0, "git@github.com:example/acme-api.git\n", "")
    r.script[("git", "symbolic-ref")] = (0, "refs/remotes/origin/main\n", "")
    mgr = RepoManager(db, token_getter=lambda: "secrettoken",
                      workspace=str(tmp_path / "ws"), runner=r)

    row = await mgr.adopt_local(str(work), project_id="proj1")
    assert row["slug"] == "example__acme-api"
    assert row["local_path"] == str(work)          # the user's folder, not the workspace
    assert row["project_id"] == "proj1"
    assert row["default_branch"] == "main"
    # Registered from an SSH remote, stored as the canonical https URL.
    assert row["url"] == "https://github.com/example/acme-api"
    # Nothing was cloned.
    assert not any(a[:2] == ("git", ["clone"]) or (a[0] == "git" and "clone" in a[1]) for a in r.calls)
    # The token never reaches a recorded argument.
    assert "secrettoken" not in repr(r.calls)


async def test_adopting_a_folder_with_no_github_remote_says_so(db, tmp_path):
    """A part can be a plain directory — no git, or a remote somewhere else. That is not an error
    the user needs to fix, it is simply a part with no GitHub side, so it must be reported rather
    than raised at whatever is doing the adopting in bulk."""
    work = tmp_path / "local-only"
    work.mkdir()
    r = FakeRunner()
    r.script[("git", "remote")] = (1, "", "fatal: No such remote 'origin'\n")
    mgr = RepoManager(db, token_getter=lambda: "t", workspace=str(tmp_path / "ws"), runner=r)
    assert await mgr.adopt_local(str(work), project_id="proj1") is None

    r.script[("git", "remote")] = (0, "git@gitlab.com:acme/thing.git\n", "")
    assert await mgr.adopt_local(str(work), project_id="proj1") is None


async def test_linking_a_project_adopts_every_part_that_has_a_github_remote(db, tmp_path):
    """One project, several repositories — the shape this exists for. Each part is adopted from its
    OWN remote, so `create_issue`, `open_pr` and the rest act on the right repository per part
    without the user ever typing a slug.

    A part with no GitHub side is reported, not skipped silently and not treated as a failure: on a
    real solution one part is a marketing site nobody has pushed anywhere, and the user needs to see
    which parts got linked rather than infer it."""
    from glyph.github.link import link_project_parts

    await db.create_project("proj1", "Acme")
    roots = {}
    for name in ("api", "render", "site"):
        d = tmp_path / name
        d.mkdir()
        roots[name] = str(d)
        await db.create_part("proj1", name, str(d))

    class PerFolderRunner(FakeRunner):
        async def __call__(self, program, args, cwd, env):
            self.calls.append((program, list(args), cwd, dict(env or {})))
            if args[:1] == ["remote"]:
                if cwd == roots["site"]:
                    return (1, "", "fatal: No such remote 'origin'\n")
                who = "acme-api" if cwd == roots["api"] else "acme-render-v2"
                return (0, f"git@github.com:example/{who}.git\n", "")
            if args[:1] == ["symbolic-ref"]:
                return (0, "refs/remotes/origin/main\n", "")
            return (0, "", "")

    mgr = RepoManager(db, token_getter=lambda: "t", workspace=str(tmp_path / "ws"),
                      runner=PerFolderRunner())
    res = await link_project_parts(db, mgr, "proj1")

    assert res["linked"] == {"api": "example__acme-api",
                             "render": "example__acme-render-v2"}
    assert res["no_remote"] == ["site"]
    by_name = {p["name"]: p for p in await db.list_parts("proj1")}
    assert by_name["api"]["repo_slug"] == "example__acme-api"
    assert by_name["site"]["repo_slug"] in (None, "")
    # Each adopted repo points at the part's OWN folder, and belongs to this project.
    row = await db.get_github_repo("example__acme-api")
    assert row["local_path"] == roots["api"] and row["project_id"] == "proj1"

    # Idempotent: running it again links nothing new and changes nothing.
    again = await link_project_parts(db, mgr, "proj1")
    assert again["linked"] == {} and again["already"] == ["api", "render"]


async def test_the_default_branch_is_read_when_origin_head_is_not_set(db, tmp_path):
    """`git symbolic-ref refs/remotes/origin/HEAD` is empty in most working clones — it is only
    written by `clone` or an explicit `remote set-head`, so an ADOPTED repository nearly always
    misses it. The old fallback answered "main" outright, which is a guess about somebody's
    repository, and a wrong one opens pull requests against a branch that does not exist.

    When exactly one remote branch exists, that IS the answer and it can be read. Only a genuinely
    ambiguous repository falls back."""
    r = FakeRunner()
    mgr = RepoManager(db, token_getter=lambda: "t", workspace=str(tmp_path / "ws"), runner=r)

    r.script[("git", "symbolic-ref")] = (1, "", "")
    r.script[("git", "branch")] = (0, "  origin/main\n", "")
    assert await mgr._detect_default_branch(str(tmp_path)) == "main"

    r.script[("git", "branch")] = (0, "  origin/develop\n", "")
    assert await mgr._detect_default_branch(str(tmp_path)) == "develop"

    # `origin/HEAD -> origin/x` is a pointer, not a branch, and must not be counted as one.
    r.script[("git", "branch")] = (0, "  origin/HEAD -> origin/trunk\n  origin/trunk\n", "")
    assert await mgr._detect_default_branch(str(tmp_path)) == "trunk"

    # Genuinely ambiguous: nothing here says which one is default, so the old fallback stands.
    r.script[("git", "branch")] = (0, "  origin/main\n  origin/develop\n", "")
    assert await mgr._detect_default_branch(str(tmp_path)) == "main"

    # And symbolic-ref still wins outright when it is set.
    r.script[("git", "symbolic-ref")] = (0, "refs/remotes/origin/release\n", "")
    assert await mgr._detect_default_branch(str(tmp_path)) == "release"


async def test_push_uses_glyphs_own_credentials_even_when_your_remote_is_ssh(db, tmp_path):
    """Granting Glyph's bot access to a repository on GitHub covers everything that goes through
    the API — issues, pull requests, comments, reviews, merges — because those run through `gh`
    with GH_TOKEN. `git push` is the exception: it authenticates through `http.extraheader`, which
    is an HTTPS mechanism and has no effect on an `origin` that is `git@github.com:...`. There it
    would silently fall through to whatever SSH key the server process happens to have.

    An adopted repository is the user's own working copy, so rewriting its `origin` to HTTPS would
    change how THEY push for the rest of the repository's life. Instead the push names the HTTPS URL
    explicitly for this one invocation and leaves the remote alone.

    `-u` is dropped in that case on purpose: setting an upstream to a bare URL is not a tracking
    branch, and the cloned-repo path keeps `-u origin` exactly as it was."""
    r = FakeRunner()
    mgr = RepoManager(db, token_getter=lambda: "secrettoken",
                      workspace=str(tmp_path / "ws"), runner=r)
    await db.add_github_repo("acme__thing", "https://github.com/acme/thing",
                             str(tmp_path / "thing"), "main")

    # A clone Glyph made itself: origin is already HTTPS, so nothing changes.
    r.script[("git", "remote")] = (0, "https://github.com/acme/thing\n", "")
    r.script[("git", "rev-parse")] = (0, "feature\n", "")
    assert (await mgr.push("acme__thing"))["ok"] is True
    pushes = [c for c in r.calls if c[0] == "git" and "push" in c[1]]
    assert pushes[-1][1][-3:] == ["-u", "origin", "feature"]

    # The user's own checkout: SSH origin, so the push names the HTTPS URL for this call only.
    r.calls.clear()
    r.script[("git", "remote")] = (0, "git@github.com:acme/thing.git\n", "")
    assert (await mgr.push("acme__thing"))["ok"] is True
    pushes = [c for c in r.calls if c[0] == "git" and "push" in c[1]]
    assert pushes[-1][1][-2:] == ["https://github.com/acme/thing", "feature"]
    assert "-u" not in pushes[-1][1]
    # The remote itself is untouched — the user still pushes over SSH as they always did.
    assert not any(c[0] == "git" and "set-url" in c[1] for c in r.calls)
    # And the token is never a command-line argument.
    assert "secrettoken" not in repr(r.calls)


async def test_a_refused_merge_says_what_is_wrong_with_the_pr(db, tmp_path, monkeypatch):
    """`gh pr merge` answers a conflicting PR with "Pull request is not mergeable", which names
    neither the cause nor anything to do about it. Live case: two dependency fixes both edited
    package.json's overrides, the second was cut before the first landed on the line, and the board
    could only say it did not work. Ask GitHub what it thinks and put that in the reason."""
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = SyncRunner()
    seen = []

    def gh(argv):
        seen.append(argv)
        if argv[:2] == ["pr", "view"]:
            return (0, '{"mergeable":"CONFLICTING","mergeStateStatus":"DIRTY",'
                       '"baseRefName":"beta","headRefName":"improve/fix-x"}', "")
        return (1, "", "Pull request is not mergeable")
    r.fn["gh"] = gh
    mgr = await _sync_mgr(db, tmp_path, r)

    out = await mgr.merge_pr("o__r", 61)
    assert out["ok"] is False
    assert "conflict" in out["error"].lower()
    assert "beta" in out["error"]                 # the branch it conflicts WITH
    assert "improve/fix-x" in out["error"]        # and the branch to bring up to date


async def test_sync_skips_a_branch_the_remote_does_not_have(db, tmp_path, monkeypatch):
    """`sync` rebases the CURRENT branch onto `origin/<branch>`. That was always the default branch,
    which by construction has an upstream — a working line need not: `set_autopilot_work_branch`
    reports a failed push as a problem and stores the line anyway, so a project can be configured
    with a line that exists only in the clone. The pre-shift sync then failed with "invalid
    upstream 'origin/beta'" and took the whole shift with it. Nothing to sync is not a failure."""
    r = SyncRunner()
    r.script["status"] = (0, "", "")
    r.script["rev-parse"] = (0, "beta\n", "")      # on the line
    r.script["fetch"] = (0, "", "")
    r.script["rebase"] = (1, "", "fatal: invalid upstream 'origin/beta'")
    mgr = await _sync_mgr(db, tmp_path, r)

    async def no_upstream(lp, branch):
        return False
    monkeypatch.setattr(mgr, "_has_upstream", no_upstream, raising=False)
    out = await mgr.sync("o__r")
    assert out["ok"] is True
    assert not any("rebase" in c[1] for c in r.calls), "nothing to rebase onto"


async def test_push_and_open_pr_refuses_a_base_the_remote_does_not_have(db, tmp_path, monkeypatch):
    """`open_fix_pr` grew this guard when a local-only working line produced GitHub's "Base ref must
    be a branch" AFTER the head branch had been pushed. The two callers that now hand this function
    a working line — the autopilot branch's PR and an accepted initiative — never got it."""
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = SyncRunner()
    r.script["push"] = (0, "", "")
    r.script["ls-remote"] = (0, "", "")            # origin has no such branch
    mgr = await _sync_mgr(db, tmp_path, r)
    out = await mgr.push_and_open_pr("o__r", "improve/autopilot", "t", "b", base="beta")
    assert out["ok"] is False
    assert "beta" in out["error"] and "remote" in out["error"].lower()


async def test_a_redone_fix_replaces_its_own_branch_on_the_remote(db, tmp_path, monkeypatch):
    """A fix branch carries exactly one proposal, and redoing that proposal resets it: dispatch's
    `branch -f` cuts it again from the current base, so the new commit is not a descendant of the
    old one. If the first attempt had already been pushed — a PR that failed to open, or one the
    user closed — the next push is a genuine non-fast-forward and git refuses it. The shift then
    reported "Remote moved" on work that had just passed the gate.

    Only Glyph's own single-proposal branches, and only after a rejection: anything else keeps the
    old behaviour, because "the remote moved" is real news for a shared branch."""
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = SyncRunner()
    pushes = []

    def push(argv):
        pushes.append(argv)
        # A bare `--force-with-lease` has nothing to lease against here: Glyph pushes to a URL, not
        # to `origin`, so git never wrote a remote-tracking ref — it refuses with "stale info".
        if any(a.startswith("--force-with-lease=") for a in argv):
            return (0, "", "")
        if "--force-with-lease" in argv:
            return (1, "", "! [rejected] improve/fix-p1 (stale info)")
        return (1, "", "! [rejected] improve/fix-p1 -> improve/fix-p1 (non-fast-forward)")
    r.fn["push"] = push
    r.fn["ls-remote"] = lambda argv: (0, "abc123\trefs/heads/improve/fix-p1\n", "")
    mgr = await _sync_mgr(db, tmp_path, r)

    out = await mgr.push("o__r", "improve/fix-p1")
    assert out["ok"] is True and out.get("forced") is True
    # leased against the sha the remote ACTUALLY has, read a moment before — so a branch that moved
    # in between is still refused, which a bare --force would not be.
    assert any(a == "--force-with-lease=improve/fix-p1:abc123" for a in pushes[-1])


async def test_a_shared_branch_that_was_rejected_still_says_the_remote_moved(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = SyncRunner()
    pushes = []

    def push(argv):
        pushes.append(argv)
        return (1, "", "! [rejected] main -> main (non-fast-forward)")
    r.fn["push"] = push
    mgr = await _sync_mgr(db, tmp_path, r)

    out = await mgr.push("o__r", "main")
    assert out["ok"] is False and "Remote moved" in out["error"]
    assert len(pushes) == 1, "a shared branch is never force-pushed"


# --- a token per repository (GitHub App design §"Resolving a token per call") ---
class _StubAuth:
    def __init__(self, tokens):
        self.tokens = tokens
    async def token_for(self, url_or_slug):
        from glyph.github.app_auth import owner_repo
        return self.tokens.get("/".join(owner_repo(url_or_slug)), "")
    def identity_for(self, url_or_slug):
        return ("glyph-a[bot]", 5)
    def pat(self):
        return "pat-only"


async def test_each_call_carries_its_own_repos_token(db, tmp_path, monkeypatch):
    import base64
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = FakeRunner()
    r.script[("gh", "api")] = (0, "[[]]", "")
    r.script[("git", "rev-parse")] = (0, "feature-x\n", "")
    mgr = RepoManager(db, token_getter=_StubAuth({"a/x": "tok-a", "b/y": "tok-b"}),
                      workspace=str(tmp_path / "ws"), runner=r)
    await db.add_github_repo("a__x", "https://github.com/a/x", str(tmp_path / "ws/repos/a__x"), "main")
    await db.add_github_repo("b__y", "https://github.com/b/y", str(tmp_path / "ws/repos/b__y"), "main")
    assert (await mgr.issue_comments("a__x", 1))["ok"]
    gh = next(c for c in r.calls if c[0] == "gh")
    assert gh[3]["GH_TOKEN"] == "tok-a"
    await mgr.push("b__y")
    push = next(c for c in r.calls if c[0] == "git" and "push" in c[1])
    header = push[3]["GIT_CONFIG_VALUE_0"]
    assert base64.b64decode(header.rsplit(" ", 1)[1]).decode() == "x-access-token:tok-b"
    assert mgr.identity_for("a__x") == ("glyph-a[bot]", 5)


async def test_old_token_getter_still_works(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = FakeRunner()
    r.script[("gh", "api")] = (0, "[[]]", "")
    mgr = RepoManager(db, token_getter=lambda: "pat", workspace=str(tmp_path / "ws"), runner=r)
    await db.add_github_repo("a__x", "https://github.com/a/x", "/tmp/x", "main")
    await mgr.issue_comments("a__x", 1)
    assert r.calls[-1][3]["GH_TOKEN"] == "pat"
    assert mgr.identity_for("a__x") is None


async def test_git_auth_and_gh_require_url(db, tmp_path):
    mgr = RepoManager(db, token_getter=lambda: "pat", workspace=str(tmp_path / "ws"), runner=FakeRunner())
    with pytest.raises(TypeError):
        await mgr._git_auth("/tmp", "fetch")
    with pytest.raises(TypeError):
        await mgr._gh("/tmp", "issue", "list")


def test_gh_subcommands_used_with_app_tokens():
    """Pins every `gh` subcommand RepoManager runs. An installation token is not a user: a command
    that resolves the viewer (`gh pr status`) fails with one — a new such call must be seen here."""
    # A regex, not ast.parse: CPython 3.11's parser can raise "AST constructor recursion depth
    # mismatch" on a big module under a parallel run.
    import inspect
    import re
    from glyph.github import manager
    used = set(re.findall(r'self\._gh\(\s*[^,()]+(?:\[[^\]]*\])?,\s*"([a-z]+)",\s*"([a-z]+)"',
                          inspect.getsource(manager)))
    assert used == {("pr", "list"), ("pr", "view"), ("pr", "status"), ("pr", "diff"), ("pr", "comment"),
                    ("issue", "list"), ("issue", "view"), ("issue", "comment"), ("repo", "view"),
                    ("label", "create")}
    assert manager.NEEDS_USER == {("pr", "status")}


async def test_pr_status_on_an_app_token_says_why(db, tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.github.manager.gh_available", lambda: True)
    r = FakeRunner()
    mgr = RepoManager(db, token_getter=_StubAuth({"a/x": "ghs_app"}), workspace=str(tmp_path / "ws"), runner=r)
    await db.add_github_repo("a__x", "https://github.com/a/x", "/tmp/x", "main")
    out = await mgr.pr_status("a__x")
    assert out == {"ok": False, "error": "pr status needs a user account; use pr view"}
    assert not any(c[0] == "gh" for c in r.calls)


async def test_the_token_never_reaches_gits_argv(db, tmp_path):
    """The auth header rides in GIT_CONFIG_* environment entries: argv is readable by every process
    on the machine (`ps`), the environment of a running git is not."""
    import base64
    r = FakeRunner()
    r.script[("git", "rev-parse")] = (0, "feature-x\n", "")
    mgr = RepoManager(db, token_getter=lambda: "pushsecrettoken", workspace=str(tmp_path / "ws"), runner=r)
    await db.add_github_repo("a__b", "https://github.com/a/b", str(tmp_path / "ws/repos/a__b"), "main")
    await mgr.push("a__b")
    push = next(c for c in r.calls if c[0] == "git" and "push" in c[1])
    assert not any("extraheader" in a or "Basic" in a for a in push[1])
    env = push[3]
    n = int(env["GIT_CONFIG_COUNT"]) - 1
    assert env[f"GIT_CONFIG_KEY_{n}"] == "http.extraheader"
    value = env[f"GIT_CONFIG_VALUE_{n}"]
    assert base64.b64decode(value.rsplit(" ", 1)[1]).decode() == "x-access-token:pushsecrettoken"
