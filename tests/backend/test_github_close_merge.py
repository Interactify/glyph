"""The `github` tool closes/reopens issues and merges PRs through Glyph's bot — under the same gate
as every other outward write — and never lets the agent claim a close/merge GitHub has not made.

Every test here talks to a FAKE GitHub: a runner that records argv and answers from a script. The
real `gh` and `git` must never be reached — a red run of a guard test runs the very command the
guard exists to stop (memory red-first-guard-tests-run-the-attack) — so the module shadows both on
PATH with stubs that refuse, and replaces the manager's real subprocess runner with one that raises.
"""
from __future__ import annotations

import json
import os

import pytest
import pytest_asyncio

from glyph.github import manager as manager_mod
from glyph.github.manager import RepoManager
from glyph.persistence.db import Database
from glyph.tools.github import GithubArgs, GithubTool
from tests.backend.route_listing import app_routes


@pytest.fixture(scope="module")
def _net_shims(tmp_path_factory):
    shims = tmp_path_factory.mktemp("gh-shims")
    for name in ("gh", "git"):
        stub = shims / name
        stub.write_text(f"#!/bin/sh\necho 'test net: {name} is blocked here' >&2\nexit 97\n")
        stub.chmod(0o755)
    return str(shims)


@pytest.fixture(autouse=True)
def _never_real_github(monkeypatch, _net_shims):
    monkeypatch.setenv("PATH", f"{_net_shims}{os.pathsep}{os.environ.get('PATH', '')}")

    async def _refuse(program, args, cwd, env):
        raise AssertionError(f"a test reached the real runner: {program} {args!r}")
    monkeypatch.setattr(manager_mod, "_default_runner", _refuse)
    monkeypatch.setattr(manager_mod, "gh_available", lambda: True)


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class FakeGitHub:
    """A scripted `gh`/`git`. `answer(prefix, rc, out, err)` answers any call whose argv starts
    with `prefix` (the longest matching prefix wins); everything is recorded in `calls`."""

    def __init__(self):
        self.calls: list[tuple[str, list[str]]] = []
        self._answers: list[tuple[tuple, tuple]] = []

    def answer(self, prefix, rc=0, out="", err=""):
        self._answers.append((tuple(prefix), (rc, out, err)))

    async def __call__(self, program, args, cwd, env):
        args = list(args)
        # git network calls carry `-c http.extraheader=…` first — match on what follows it
        bare = args[2:] if args[:1] == ["-c"] else args
        self.calls.append((program, bare))
        best = None
        for prefix, reply in self._answers:
            if prefix[0] == program and tuple(bare[: len(prefix) - 1]) == prefix[1:]:
                if best is None or len(prefix) > len(best[0]):
                    best = (prefix, reply)
        return best[1] if best else (0, "", "")

    def ran(self, *prefix) -> list[list[str]]:
        return [a for p, a in self.calls if p == prefix[0] and a[: len(prefix) - 1] == list(prefix[1:])]


async def _mgr(db, tmp_path, fake, *, level="auto", slug="o__r"):
    await db.add_github_repo(slug, "https://github.com/o/r", str(tmp_path / "clone"), "main")
    await db.set_github_repo_autonomy(slug, level)
    return RepoManager(db, token_getter=lambda: "tok", workspace=str(tmp_path / "ws"), runner=fake)


def _tool(mgr, approver=None):
    t = GithubTool()
    t.manager = mgr
    t.approver = approver
    return t


def _gate(db, *, approve=None):
    """The REAL per-run gate, wired as the engine wires it: `approve` is what a human answers when
    asked (None → nobody to ask)."""
    from glyph.agent.github_gate import make_github_approver

    class _Approvals:
        def __init__(self):
            self.asked = 0

        async def request(self, _aid):
            self.asked += 1
            return approve
    approvals = _Approvals() if approve is not None else None
    gate = make_github_approver(db=db, approvals=approvals, emit=lambda e: None,
                                is_auto_approved=lambda: False)
    gate.approvals = approvals
    return gate


def _pr_view(**over):
    base = {"number": 7, "state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN", "baseRefName": "beta", "headRefName": "fix/x",
            "headRefOid": "abc123", "mergedAt": None, "mergeCommit": None,
            "statusCheckRollup": []}
    base.update(over)
    return json.dumps(base)


def _repo_view(merge=True, squash=True, rebase=True):
    return json.dumps({"mergeCommitAllowed": merge, "squashMergeAllowed": squash,
                       "rebaseMergeAllowed": rebase})


# ============================== close_issue / reopen_issue ======================================

async def test_close_issue_sends_the_reason_and_comment_and_reports_githubs_state(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "issue", "view"), 0, json.dumps({"state": "CLOSED", "stateReason": "NOT_PLANNED"}))
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="close_issue", slug="o__r", number=12,
                                 reason="not_planned", comment="Out of scope."))
    assert res["ok"] is True, res
    close = fake.ran("gh", "issue", "close")
    assert close == [["issue", "close", "12", "--reason", "not planned", "--comment", "Out of scope."]]
    assert res["state"] == "CLOSED" and res["state_reason"] == "NOT_PLANNED"


async def test_close_issue_defaults_to_completed(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "issue", "view"), 0, json.dumps({"state": "CLOSED", "stateReason": "COMPLETED"}))
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="close_issue", slug="o__r", number=12))
    assert res["ok"] is True
    assert fake.ran("gh", "issue", "close") == [["issue", "close", "12", "--reason", "completed"]]


async def test_close_issue_refuses_an_unknown_reason_before_any_write(db, tmp_path):
    fake = FakeGitHub()
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="close_issue", slug="o__r", number=12, reason="wontfix"))
    assert res["ok"] is False and "completed" in res["error"] and "not_planned" in res["error"]
    assert fake.ran("gh", "issue", "close") == []


async def test_close_issue_reports_when_github_still_says_open(db, tmp_path):
    """The result is GitHub's answer, not ours: a close gh accepted but GitHub still reports OPEN is
    not a success."""
    fake = FakeGitHub()
    fake.answer(("gh", "issue", "view"), 0, json.dumps({"state": "OPEN", "stateReason": None}))
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="close_issue", slug="o__r", number=12))
    assert res["ok"] is False and "OPEN" in res["error"]


async def test_close_issue_passes_githubs_refusal_through(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "issue", "close"), 1, "", "GraphQL: Resource not accessible by integration")
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="close_issue", slug="o__r", number=12))
    assert res["ok"] is False and "not accessible" in res["error"]


async def test_reopen_issue_sends_the_request_and_reports_state(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "issue", "view"), 0, json.dumps({"state": "OPEN", "stateReason": "REOPENED"}))
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="reopen_issue", slug="o__r", number=12, comment="Still broken."))
    assert res["ok"] is True and res["state"] == "OPEN"
    assert fake.ran("gh", "issue", "reopen") == [["issue", "reopen", "12", "--comment", "Still broken."]]


@pytest.mark.parametrize("action,extra", [
    ("close_issue", {}), ("reopen_issue", {}), ("merge_pr", {}),
])
async def test_each_new_write_is_refused_without_the_repos_permission(db, tmp_path, action, extra):
    """`propose` repo, the human says no → nothing is written; the SAME gate as comment/push."""
    fake = FakeGitHub()
    fake.answer(("gh", "pr", "view"), 0, _pr_view())
    fake.answer(("gh", "repo", "view"), 0, _repo_view())
    fake.answer(("gh", "issue", "view"), 0, json.dumps({"state": "OPEN"}))
    gate = _gate(db, approve=False)
    t = _tool(await _mgr(db, tmp_path, fake, level="propose"), gate)
    res = await t.run(GithubArgs(action=action, slug="o__r", number=12, **extra))
    assert res["ok"] is False and "not approved" in res["error"]
    assert gate.approvals.asked == 1
    assert fake.ran("gh", "issue", "close") == [] and fake.ran("gh", "issue", "reopen") == []
    assert fake.ran("gh", "pr", "merge") == []


@pytest.mark.parametrize("action", ["close_issue", "reopen_issue", "merge_pr"])
async def test_each_new_write_fails_closed_with_no_approver(db, tmp_path, action):
    fake = FakeGitHub()
    fake.answer(("gh", "pr", "view"), 0, _pr_view())
    fake.answer(("gh", "repo", "view"), 0, _repo_view())
    fake.answer(("gh", "issue", "view"), 0, json.dumps({"state": "OPEN"}))
    t = _tool(await _mgr(db, tmp_path, fake, level="auto"), None)
    res = await t.run(GithubArgs(action=action, slug="o__r", number=12))
    assert res["ok"] is False
    assert fake.ran("gh", "issue", "close") == [] and fake.ran("gh", "pr", "merge") == []


async def test_a_propose_repo_writes_once_the_human_approves(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "issue", "view"), 0, json.dumps({"state": "CLOSED", "stateReason": "COMPLETED"}))
    gate = _gate(db, approve=True)
    t = _tool(await _mgr(db, tmp_path, fake, level="propose"), gate)
    res = await t.run(GithubArgs(action="close_issue", slug="o__r", number=12))
    assert res["ok"] is True and gate.approvals.asked == 1
    assert len(fake.ran("gh", "issue", "close")) == 1


# ============================== merge_pr ========================================================

async def test_merge_pr_prefers_a_merge_commit_and_reports_the_merged_sha(db, tmp_path):
    fake = FakeGitHub()
    views = iter([_pr_view(), _pr_view(state="MERGED", mergedAt="2026-09-26T10:00:00Z",
                                       mergeCommit={"oid": "deadbeef"})])

    async def runner(program, args, cwd, env):
        if program == "gh" and args[:2] == ["pr", "view"]:
            fake.calls.append((program, list(args)))
            return 0, next(views), ""
        return await fake(program, args, cwd, env)
    fake.answer(("gh", "repo", "view"), 0, _repo_view())
    mgr = await _mgr(db, tmp_path, runner)
    t = _tool(mgr, _gate(db))
    res = await t.run(GithubArgs(action="merge_pr", slug="o__r", number=7))
    assert res["ok"] is True, res
    merge = fake.ran("gh", "pr", "merge")
    assert merge == [["pr", "merge", "7", "--merge"]]     # no --delete-branch, no --auto
    assert res["method"] == "merge" and res["merge_sha"] == "deadbeef" and res["state"] == "MERGED"


@pytest.mark.parametrize("allowed,expected", [
    ((True, True, True), "merge"),
    ((False, True, True), "squash"),
    ((False, False, True), "rebase"),
])
async def test_merge_pr_default_method_follows_the_repos_settings(db, tmp_path, allowed, expected):
    fake = FakeGitHub()
    fake.answer(("gh", "pr", "view"), 0, _pr_view())
    fake.answer(("gh", "repo", "view"), 0, _repo_view(*allowed))
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    await t.run(GithubArgs(action="merge_pr", slug="o__r", number=7))
    assert fake.ran("gh", "pr", "merge")[0][3] == f"--{expected}"


async def test_merge_pr_refuses_a_method_the_repo_does_not_allow(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "pr", "view"), 0, _pr_view())
    fake.answer(("gh", "repo", "view"), 0, _repo_view(merge=False, squash=True, rebase=False))
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="merge_pr", slug="o__r", number=7, method="rebase"))
    assert res["ok"] is False and "squash" in res["error"]
    assert fake.ran("gh", "pr", "merge") == []


@pytest.mark.parametrize("view,words", [
    (dict(state="MERGED", mergedAt="2026-09-01T00:00:00Z"), "already merged"),
    (dict(state="CLOSED"), "closed"),
    (dict(isDraft=True), "draft"),
    (dict(mergeable="CONFLICTING", mergeStateStatus="DIRTY"), "conflict"),
    (dict(mergeable="UNKNOWN", mergeStateStatus="UNKNOWN"), "not finished"),
])
async def test_merge_pr_refuses_what_github_says_cannot_merge(db, tmp_path, view, words):
    fake = FakeGitHub()
    fake.answer(("gh", "pr", "view"), 0, _pr_view(**view))
    fake.answer(("gh", "repo", "view"), 0, _repo_view())
    gate = _gate(db, approve=True)
    t = _tool(await _mgr(db, tmp_path, fake, level="propose"), gate)
    res = await t.run(GithubArgs(action="merge_pr", slug="o__r", number=7))
    assert res["ok"] is False and words in res["error"].lower(), res
    assert fake.ran("gh", "pr", "merge") == []
    assert gate.approvals.asked == 0          # nobody is asked to approve an impossible merge


async def test_merge_pr_reports_checks_but_never_waits_for_them(db, tmp_path):
    """Local verification is the standard (memory verification-must-be-local): a failing or pending
    check is reported in the result, never a reason to refuse or wait."""
    fake = FakeGitHub()
    rollup = [{"__typename": "CheckRun", "name": "ci", "status": "COMPLETED", "conclusion": "FAILURE"},
              {"__typename": "CheckRun", "name": "lint", "status": "IN_PROGRESS", "conclusion": ""},
              {"__typename": "StatusContext", "context": "x", "state": "SUCCESS"}]
    fake.answer(("gh", "pr", "view"), 0, _pr_view(mergeStateStatus="UNSTABLE", statusCheckRollup=rollup))
    fake.answer(("gh", "repo", "view"), 0, _repo_view())
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="merge_pr", slug="o__r", number=7))
    assert len(fake.ran("gh", "pr", "merge")) == 1
    assert res["checks"] == {"passing": 1, "failing": 1, "pending": 1}
    assert not any(a[:2] == ["pr", "checks"] for _p, a in fake.calls)   # never waited on


async def test_merge_pr_that_github_did_not_mark_merged_is_not_a_success(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "pr", "view"), 0, _pr_view())       # still OPEN after the merge call
    fake.answer(("gh", "repo", "view"), 0, _repo_view())
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="merge_pr", slug="o__r", number=7))
    assert res["ok"] is False and "OPEN" in res["error"]


async def test_merge_pr_passes_githubs_refusal_through(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "pr", "view"), 0, _pr_view())
    fake.answer(("gh", "repo", "view"), 0, _repo_view())
    fake.answer(("gh", "pr", "merge"), 1, "", "Required status check \"ci\" is expected.")
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="merge_pr", slug="o__r", number=7))
    assert res["ok"] is False and "Required status check" in res["error"]


async def test_merge_pr_needs_a_number(db, tmp_path):
    fake = FakeGitHub()
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="merge_pr", slug="o__r"))
    assert res["ok"] is False and "number" in res["error"]
    assert fake.calls == []


# ============================== push must not merge around a PR =================================

def _pr_into(base="beta", head="fix/x", oid="abc123", number=147):
    return json.dumps([{"number": number, "headRefName": head, "headRefOid": oid,
                        "baseRefName": base}])


def _around(fake, *, local_has=True, remote_has=False, src="beta", base="beta", oid="abc123"):
    fake.answer(("gh", "pr", "list"), 0, _pr_into(base=base, oid=oid))
    fake.answer(("git", "merge-base", "--is-ancestor", oid, src), 0 if local_has else 1)
    fake.answer(("git", "merge-base", "--is-ancestor", oid, f"origin/{base}"), 0 if remote_has else 1)


def _pushes(fake):
    return fake.ran("git", "push")


async def test_push_of_a_base_branch_containing_an_open_prs_head_is_refused(db, tmp_path):
    """The session that motivated this: the PR branch merged LOCALLY into `beta`, then `beta`
    pushed — around PR #147, which stayed open while the agent said it was done."""
    fake = FakeGitHub()
    _around(fake)
    gate = _gate(db, approve=True)
    t = _tool(await _mgr(db, tmp_path, fake, level="propose"), gate)
    res = await t.run(GithubArgs(action="push", slug="o__r", branch="beta"))
    assert res["ok"] is False
    assert "merge_pr" in res["error"] and "#147" in res["error"]
    assert _pushes(fake) == [] and gate.approvals.asked == 0
    assert fake.ran("gh", "pr", "list")[0][:6] == ["pr", "list", "--base", "beta", "--state", "open"]


async def test_push_with_a_refspec_onto_the_base_is_refused_too(db, tmp_path):
    fake = FakeGitHub()
    _around(fake, src="local-merge")
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="push", slug="o__r", branch="+local-merge:beta"))
    assert res["ok"] is False and "merge_pr" in res["error"]
    assert _pushes(fake) == []


async def test_push_of_the_current_branch_is_checked_as_that_branch(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("git", "rev-parse", "--abbrev-ref", "HEAD"), 0, "beta\n")
    _around(fake)
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="push", slug="o__r"))
    assert res["ok"] is False and "merge_pr" in res["error"]
    assert _pushes(fake) == []


@pytest.mark.parametrize("setup", [
    "no_pr",            # nothing targets the branch — an ordinary push
    "not_contained",    # a PR targets it, but this push does not carry its head
    "already_remote",   # the base on GitHub already holds the head (GitHub merged it) — nothing new
    "lookup_fails",     # gh cannot list PRs — ordinary pushes must keep working
])
async def test_ordinary_pushes_still_go_through(db, tmp_path, setup):
    fake = FakeGitHub()
    if setup == "no_pr":
        fake.answer(("gh", "pr", "list"), 0, "[]")
    elif setup == "not_contained":
        _around(fake, local_has=False)
    elif setup == "already_remote":
        _around(fake, remote_has=True)
    else:
        fake.answer(("gh", "pr", "list"), 1, "", "gh: not logged in")
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="push", slug="o__r", branch="beta"))
    assert res["ok"] is True, res
    assert len(_pushes(fake)) == 1


async def test_pushing_the_prs_own_head_branch_is_ordinary(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "pr", "list"), 0, "[]")          # no PR has fix/x as its BASE
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="push", slug="o__r", branch="fix/x"))
    assert res["ok"] is True and len(_pushes(fake)) == 1


# ============================== no closing claim before the fact ===============================

CLAIMS = [
    # the session that motivated this (Acme, issue still OPEN)
    ("Lukket — rettet i PR #147", {"closed"}),
    ("issuet er lukket", {"closed"}),
    ("Closed — fixed in PR #147", {"closed"}),
    ("Closing this as fixed.", {"closed"}),
    ("This issue is now closed.", {"closed"}),
    ("Fixed in #147 and closed.", {"closed"}),
    ("Resolved in #147.", {"closed"}),
    ("This issue is resolved.", {"closed"}),
    ("Issuet er løst.", {"closed"}),
    ("Lukker issuet, da fejlen er rettet i beta.", {"closed"}),
    ("Lukket via PR #147.", {"closed"}),
    ("Merged in #147.", {"merged"}),
    ("The PR was merged.", {"merged"}),
    ("This has been merged into beta.", {"merged"}),
    ("PR #147 er merget ind i beta.", {"merged"}),
    ("Mergen er gennemført, alt ligger på beta.", {"merged"}),
    ("Done — merged and closed.", {"merged", "closed"}),
    ("It's merged.", {"merged"}),
    ("/close", {"slash"}),
    ("  /merge  ", {"slash"}),
]

PROGRESS = [
    "Working on this now; PR #147 is open for review.",
    "Once #147 is merged, this can be closed.",
    "Will close this after the PR is merged.",
    "The modal isn't closing when you press Escape.",
    "Found the cause: the file handle is closed too early in reader.py.",
    "Resolved the merge conflict in `main.py`, pushing again.",
    "Fixed the typo; tests pass locally.",
    "Jeg arbejder på det — PR #147 venter på review.",
    "Når PR #147 er merget, kan issuet lukkes.",
    "Dialogen lukker ikke, når man trykker Escape.",
    "`git merge --no-ff` fails with a conflict here, see `closed.log`.",
    "This should be closed once the fix ships.",
    "Not merged yet — waiting for review.",
    "I'll merge the PR after review.",
    "Is this merged?",
    "Closed tabs are not restored after a reload.",
    "```\nstate: closed\nmerged: true\n```\nThe output above is from the API.",
    "Opened #148 to track the follow-up; the change is not merged.",
    "Skal den lukkes, eller er der mere at gøre?",
]


@pytest.mark.parametrize("text,kinds", CLAIMS)
def test_closing_claims_are_recognised(text, kinds):
    from glyph.github.guards import closing_claims
    assert closing_claims(text) == kinds


@pytest.mark.parametrize("text", PROGRESS)
def test_progress_comments_are_not_claims(text):
    from glyph.github.guards import closing_claims
    assert closing_claims(text) == set()


async def test_comment_claiming_closed_on_an_open_issue_is_refused(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "issue", "view"), 0, json.dumps({"state": "OPEN", "stateReason": None}))
    gate = _gate(db, approve=True)
    t = _tool(await _mgr(db, tmp_path, fake, level="propose"), gate)
    res = await t.run(GithubArgs(action="comment_issue", slug="o__r", number=12,
                                 body="Lukket — rettet i PR #147"))
    assert res["ok"] is False and "close_issue" in res["error"] and "OPEN" in res["error"]
    assert fake.ran("gh", "issue", "comment") == [] and gate.approvals.asked == 0


async def test_comment_claiming_closed_passes_once_github_says_closed(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "issue", "view"), 0, json.dumps({"state": "CLOSED", "stateReason": "COMPLETED"}))
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="comment_issue", slug="o__r", number=12,
                                 body="Closed — fixed in PR #147"))
    assert res["ok"] is True and len(fake.ran("gh", "issue", "comment")) == 1


async def test_comment_claiming_a_merge_checks_the_referenced_pr(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "pr", "view", "147"), 0, json.dumps({"state": "OPEN", "mergedAt": None}))
    fake.answer(("gh", "issue", "view"), 0, json.dumps({"state": "OPEN"}))
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="comment_issue", slug="o__r", number=12,
                                 body="Merged in #147."))
    assert res["ok"] is False and "merge_pr" in res["error"] and "#147" in res["error"]
    assert fake.ran("gh", "issue", "comment") == []

    fake2 = FakeGitHub()
    fake2.answer(("gh", "pr", "view", "147"), 0,
                 json.dumps({"state": "MERGED", "mergedAt": "2026-09-26T10:00:00Z"}))
    fake2.answer(("gh", "issue", "view"), 0, json.dumps({"state": "OPEN"}))
    t2 = _tool(RepoManager(db, token_getter=lambda: "t", workspace=str(tmp_path / "ws"),
                           runner=fake2), _gate(db))
    res = await t2.run(GithubArgs(action="comment_issue", slug="o__r", number=12,
                                  body="Merged in #147."))
    assert res["ok"] is True and len(fake2.ran("gh", "issue", "comment")) == 1


async def test_slash_close_is_refused_with_the_real_action(db, tmp_path):
    fake = FakeGitHub()
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="comment_issue", slug="o__r", number=12, body="/close"))
    assert res["ok"] is False and "close_issue" in res["error"]
    assert fake.ran("gh", "issue", "comment") == []


async def test_comment_pr_claiming_merged_is_refused_until_github_says_so(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "pr", "view", "7"), 0, json.dumps({"state": "OPEN", "mergedAt": None}))
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="comment_pr", slug="o__r", number=7,
                                 body="This has been merged into beta."))
    assert res["ok"] is False and "merge_pr" in res["error"]
    assert fake.ran("gh", "pr", "comment") == []


async def test_comment_pr_claiming_merged_passes_on_a_merged_pr(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "pr", "view", "7"), 0,
                json.dumps({"state": "MERGED", "mergedAt": "2026-09-26T10:00:00Z"}))
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="comment_pr", slug="o__r", number=7,
                                 body="Merged — thanks for the review."))
    assert res["ok"] is True and len(fake.ran("gh", "pr", "comment")) == 1


async def test_a_claim_that_cannot_be_checked_is_refused(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "issue", "view"), 1, "", "HTTP 502")
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="comment_issue", slug="o__r", number=12,
                                 body="This issue is now closed."))
    assert res["ok"] is False and fake.ran("gh", "issue", "comment") == []


async def test_progress_comments_are_posted_without_reading_state(db, tmp_path):
    fake = FakeGitHub()
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    for text in PROGRESS[:5]:
        res = await t.run(GithubArgs(action="comment_issue", slug="o__r", number=12, body=text))
        assert res["ok"] is True, (text, res)
    assert fake.ran("gh", "issue", "view") == []
    assert len(fake.ran("gh", "issue", "comment")) == 5


async def test_close_comment_may_not_claim_an_unmerged_pr_merged(db, tmp_path):
    fake = FakeGitHub()
    fake.answer(("gh", "pr", "view", "147"), 0, json.dumps({"state": "OPEN", "mergedAt": None}))
    fake.answer(("gh", "issue", "view"), 0, json.dumps({"state": "CLOSED", "stateReason": "COMPLETED"}))
    t = _tool(await _mgr(db, tmp_path, fake), _gate(db))
    res = await t.run(GithubArgs(action="close_issue", slug="o__r", number=12,
                                 comment="Fixed in #147 and merged."))
    assert res["ok"] is False and "merge_pr" in res["error"]
    assert fake.ran("gh", "issue", "close") == []
    # the same close, saying only that it is closed, is fine — the close makes it true
    res = await t.run(GithubArgs(action="close_issue", slug="o__r", number=12,
                                 comment="Closed — fixed in PR #147."))
    assert res["ok"] is True and len(fake.ran("gh", "issue", "close")) == 1


# ============================== a model finds the new actions ===================================

def test_the_tool_description_names_the_new_actions():
    desc = GithubTool().description
    for action in ("close_issue", "reopen_issue", "merge_pr"):
        assert action in desc


@pytest.mark.parametrize("query", [
    "luk issue", "luk issuet", "close issue", "close the issue", "close issue #12",
    "reopen issue", "merge pull request", "merge the PR", "merge pr", "luk issue på github",
])
def test_find_tool_ranks_github_first_for_closing_and_merging(monkeypatch, query):
    from glyph import server
    from glyph.agent.engine import TOP_LEVEL_CORE, expose_core
    from glyph.builtin.tools import _rank_tools
    monkeypatch.setattr(server, "mcp_manager", None)
    reg = expose_core(server.build_registry(None), TOP_LEVEL_CORE)
    ranked = [t.name for t in _rank_tools(query, reg.hidden())]
    assert ranked and ranked[0] == "github", (query, ranked[:4])


# ============================== CLI/web parity =================================================

async def test_the_agents_merge_reuses_the_improve_boards_backend_path(db, tmp_path, monkeypatch):
    """No new route: the Improve board's merge-pr route and the agent's merge_pr both merge through
    RepoManager.merge_pr, and close_issue through the RepoManager.close_issue the issue queue uses —
    one backend path per write, so the CLI/web parity table has nothing new to classify."""
    fake = FakeGitHub()
    views = iter([_pr_view(), _pr_view(state="MERGED", mergeCommit={"oid": "f00"})])
    fake.answer(("gh", "repo", "view"), 0, _repo_view())

    async def runner(program, args, cwd, env):
        if program == "gh" and list(args[:2]) == ["pr", "view"]:
            return 0, next(views), ""
        return await fake(program, args, cwd, env)
    mgr = await _mgr(db, tmp_path, runner)
    seen = []
    real_merge, real_close = RepoManager.merge_pr, RepoManager.close_issue

    async def spy_merge(self, *a, **k):
        seen.append(("merge_pr", a, k))
        return await real_merge(self, *a, **k)

    async def spy_close(self, *a, **k):
        seen.append(("close_issue", a, k))
        return await real_close(self, *a, **k)
    monkeypatch.setattr(RepoManager, "merge_pr", spy_merge)
    monkeypatch.setattr(RepoManager, "close_issue", spy_close)
    t = _tool(mgr, _gate(db))
    assert (await t.run(GithubArgs(action="merge_pr", slug="o__r", number=7)))["ok"] is True
    assert seen[0][0] == "merge_pr" and seen[0][2]["delete_branch"] is False
    fake.answer(("gh", "issue", "view"), 0, json.dumps({"state": "CLOSED"}))
    assert (await t.run(GithubArgs(action="close_issue", slug="o__r", number=3)))["ok"] is True
    assert seen[1][0] == "close_issue"

    from glyph import server
    paths = {r.path for r in app_routes(server.app)}
    assert not any(p.endswith(("/close", "/reopen")) and "github" in p for p in paths)
