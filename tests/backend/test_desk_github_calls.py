"""The REST calls the issue desk needs: comments with numeric ids and the author's access, deleting a
comment, the repository's branches, and putting an evidence file on a branch.

Every test talks to a FAKE GitHub — a runner that records argv and answers from a script. The real
`gh` must never be reached (memory red-first-guard-tests-run-the-attack)."""
from __future__ import annotations

import base64
import json

import pytest
import pytest_asyncio

from glyph.github import manager as manager_mod
from glyph.github.manager import RepoManager
from glyph.persistence.db import Database


@pytest.fixture(autouse=True)
def _never_real_github(monkeypatch):
    async def _refuse(program, args, cwd, env):
        raise AssertionError(f"a test reached the real runner: {program} {args!r}")
    monkeypatch.setattr(manager_mod, "_default_runner", _refuse)
    monkeypatch.setattr(manager_mod, "gh_available", lambda: True)


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    await d.add_github_repo("o__r", "https://github.com/o/r", str(tmp_path), "main")
    try:
        yield d
    finally:
        await d.close()


class Fake:
    """Answers `gh api` calls by (method, path); records every call's argv."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    async def __call__(self, program, args, cwd, env):
        self.calls.append(args)
        assert program == "gh" and args[0] == "api"
        method = args[args.index("-X") + 1] if "-X" in args else "GET"
        path = next(a for a in args[1:] if a.startswith("repos/")).split("?")[0]
        got = self.answers.get((method, path), (1, ""))
        rc, out = got[0], got[1]
        err = got[2] if len(got) > 2 else ("" if rc == 0 else "HTTP 404: Not Found")
        return rc, out, err


def _mgr(db, fake):
    return RepoManager(db, lambda: "tok", "/tmp/ws", runner=fake)


def _field(args, name):
    for i, a in enumerate(args):
        if a in ("-f", "-F", "--raw-field") and args[i + 1].startswith(name + "="):
            return args[i + 1][len(name) + 1:]
    return None


async def test_issue_comments_returns_numeric_ids_and_associations(db):
    page = [{"id": 101, "user": {"login": "tas"}, "author_association": "OWNER", "body": "hi",
             "created_at": "2026-11-28T10:00:00Z"}]
    fake = Fake({("GET", "repos/o/r/issues/7/comments"): (0, json.dumps([page]))})
    res = await _mgr(db, fake).issue_comments("o__r", 7)
    assert res["ok"] is True
    assert res["comments"][0] == {"id": 101, "author": "tas", "author_association": "OWNER",
                                  "body": "hi", "created_at": "2026-11-28T10:00:00Z"}


async def test_open_issues_exclude_pull_requests(db):
    items = [{"number": 1, "title": "bug", "body": "b", "state": "open", "user": {"login": "tas"},
              "author_association": "MEMBER", "labels": [{"name": "x"}], "created_at": "t1"},
             {"number": 2, "title": "pr", "pull_request": {}, "user": {"login": "tas"},
              "author_association": "MEMBER", "labels": [], "created_at": "t2"}]
    fake = Fake({("GET", "repos/o/r/issues"): (0, json.dumps([items]))})
    res = await _mgr(db, fake).list_open_issues_rest("o__r")
    assert [i["number"] for i in res["issues"]] == [1]
    assert res["issues"][0]["author"] == "tas" and res["issues"][0]["labels"] == ["x"]
    assert res["issues"][0]["author_association"] == "MEMBER"


async def test_issue_rest_has_the_authors_access(db):
    one = {"number": 3, "title": "t", "body": "b", "state": "open", "user": {"login": "x"},
           "author_association": "CONTRIBUTOR", "labels": [], "created_at": "t"}
    fake = Fake({("GET", "repos/o/r/issues/3"): (0, json.dumps(one))})
    res = await _mgr(db, fake).issue_rest("o__r", 3)
    assert res["ok"] is True and res["author_association"] == "CONTRIBUTOR"


async def test_post_comment_goes_through_the_english_check(db, monkeypatch):
    import glyph.tools.english_check as ec
    monkeypatch.setattr(ec, "english_body", lambda text: text.replace("Hej med dig", "[not English]"))
    fake = Fake({("POST", "repos/o/r/issues/7/comments"):
                 (0, json.dumps({"id": 555, "html_url": "https://github.com/o/r/issues/7#issuecomment-555"}))})
    res = await _mgr(db, fake).post_comment("o__r", 7, "Hej med dig")
    assert res == {"ok": True, "id": 555, "url": "https://github.com/o/r/issues/7#issuecomment-555"}
    assert _field(fake.calls[0], "body") == "[not English]"


async def test_delete_comment(db):
    fake = Fake({("DELETE", "repos/o/r/issues/comments/555"): (0, "")})
    assert (await _mgr(db, fake).delete_comment("o__r", 555)) == {"ok": True}


async def test_list_branches(db):
    fake = Fake({("GET", "repos/o/r/branches"): (0, json.dumps([[{"name": "main"}, {"name": "beta"}]]))})
    assert (await _mgr(db, fake).list_branches("o__r")) == {"ok": True, "branches": ["main", "beta"]}


async def test_ensure_branch_creates_only_when_missing(db):
    fake = Fake({("GET", "repos/o/r/git/ref/heads/main"): (0, json.dumps({"object": {"sha": "base1"}})),
                 ("POST", "repos/o/r/git/refs"): (0, "{}")})
    res = await _mgr(db, fake).ensure_branch("o__r", "glyph/evidence", "main")
    assert res == {"ok": True, "created": True}
    post = next(c for c in fake.calls if "POST" in c)
    assert _field(post, "ref") == "refs/heads/glyph/evidence" and _field(post, "sha") == "base1"

    fake2 = Fake({("GET", "repos/o/r/git/ref/heads/glyph/evidence"): (0, json.dumps({"object": {"sha": "e"}}))})
    assert (await _mgr(db, fake2).ensure_branch("o__r", "glyph/evidence", "main")) == {"ok": True, "created": False}
    assert not any("POST" in c for c in fake2.calls)


async def test_put_file_base64s_the_content_and_returns_a_raw_url(db):
    path = "issue-7/round-1/a.png"
    fake = Fake({("PUT", f"repos/o/r/contents/{path}"): (0, json.dumps({"content": {"path": path}}))})
    res = await _mgr(db, fake).put_file("o__r", "glyph/evidence", path, b"PNG", "evidence for #7")
    assert res == {"ok": True,
                   "url": f"https://github.com/o/r/blob/glyph/evidence/{path}?raw=true"}
    call = fake.calls[0]
    assert _field(call, "content") == base64.b64encode(b"PNG").decode()
    assert _field(call, "branch") == "glyph/evidence"


async def test_a_failed_call_is_an_error_not_an_exception(db):
    fake = Fake({})
    res = await _mgr(db, fake).issue_comments("o__r", 9)
    assert res["ok"] is False and "404" in res["error"]


# ---- steps 3–5 -----------------------------------------------------------------------------------
async def test_permission_reads_role_name(db):
    fake = Fake({("GET", "repos/o/r/collaborators/anna/permission"):
                 (0, json.dumps({"permission": "write", "role_name": "maintain"}))})
    m = _mgr(db, fake)
    assert await m.permission("o__r", "anna") == {"ok": True, "permission": "maintain"}
    assert (await m.permission("o__r", "nobody"))["ok"] is False


async def test_create_ref_reports_exists(db):
    fake = Fake({("POST", "repos/o/r/git/refs"): (1, "", "HTTP 422: Reference already exists")})
    m = _mgr(db, fake)
    got = await m.create_ref("o__r", "refs/heads/glyph/deploy-lock", "abc")
    assert got == {"ok": False, "exists": True, "error": "HTTP 422: Reference already exists"}
    assert _field(fake.calls[0], "ref") == "refs/heads/glyph/deploy-lock" and _field(fake.calls[0], "sha") == "abc"


async def test_get_ref_with_date(db):
    fake = Fake({("GET", "repos/o/r/git/ref/heads/glyph/deploy-lock"): (0, json.dumps({"object": {"sha": "abc"}})),
                 ("GET", "repos/o/r/git/commits/abc"): (0, json.dumps({"committer": {"date": "2026-11-29T10:00:00Z"}}))})
    got = await _mgr(db, fake).get_ref("o__r", "refs/heads/glyph/deploy-lock")
    assert got["ok"] and got["sha"] == "abc" and got["date"] == 1795946400.0
    assert (await _mgr(db, Fake({})).get_ref("o__r", "refs/heads/nope"))["ok"] is False


async def test_merge_pr_rest_squashes_and_deletes_head(db):
    fake = Fake({("GET", "repos/o/r/pulls/7"): (0, json.dumps({"head": {"ref": "glyph/fix-3"}})),
                 ("PUT", "repos/o/r/pulls/7/merge"): (0, json.dumps({"sha": "m1", "merged": True})),
                 ("DELETE", "repos/o/r/git/refs/heads/glyph/fix-3"): (0, "")})
    got = await _mgr(db, fake).merge_pr_rest("o__r", 7, title="Fix #3: x (#7)")
    assert got == {"ok": True, "sha": "m1"}
    put = next(c for c in fake.calls if "PUT" in c)
    assert _field(put, "merge_method") == "squash" and _field(put, "commit_title") == "Fix #3: x (#7)"
    assert any("DELETE" in c and "repos/o/r/git/refs/heads/glyph/fix-3" in c for c in fake.calls)


async def test_pr_for_filters_head_and_base(db):
    fake = Fake({("GET", "repos/o/r/pulls"): (0, json.dumps([{"number": 9, "body": "b"}]))})
    got = await _mgr(db, fake).pr_for("o__r", "beta", "main")
    assert got == {"ok": True, "number": 9, "body": "b"}
    path = next(a for a in fake.calls[0] if a.startswith("repos/"))
    assert "head=o:beta" in path and "base=main" in path and "state=open" in path
    none = await _mgr(db, Fake({("GET", "repos/o/r/pulls"): (0, "[]")})).pr_for("o__r", "beta", "main")
    assert none == {"ok": True, "number": None, "body": ""}


async def test_compare_counts_ahead(db):
    fake = Fake({("GET", "repos/o/r/compare/main...beta"): (0, json.dumps(
        {"ahead_by": 2, "commits": [{"sha": "a", "commit": {"message": "Fix #3"}},
                                    {"sha": "b", "commit": {"message": "other"}}]}))})
    got = await _mgr(db, fake).compare("o__r", "main", "beta")
    assert got == {"ok": True, "ahead_by": 2, "commits": [{"sha": "a", "message": "Fix #3"},
                                                          {"sha": "b", "message": "other"}]}


async def test_create_pr_rest_and_issue_and_close(db):
    fake = Fake({("POST", "repos/o/r/pulls"): (0, json.dumps({"number": 7, "html_url": "u7"})),
                 ("POST", "repos/o/r/issues"): (0, json.dumps({"number": 31})),
                 ("POST", "repos/o/r/issues/3/comments"): (0, json.dumps({"id": 5, "html_url": "c"})),
                 ("PATCH", "repos/o/r/issues/3"): (0, json.dumps({"state": "closed"})),
                 ("PATCH", "repos/o/r/pulls/7"): (0, json.dumps({}))})
    m = _mgr(db, fake)
    assert await m.create_pr_rest("o__r", head="glyph/fix-3", base="beta", title="Fix #3", body="b") == \
        {"ok": True, "number": 7, "url": "u7"}
    assert await m.create_issue_rest("o__r", "t", "b", ["glyph:found"]) == {"ok": True, "number": 31}
    issue_call = next(c for c in fake.calls if "repos/o/r/issues" in c and "POST" in c)
    assert _field(issue_call, "labels[]") == "glyph:found"
    assert (await m.close_issue_rest("o__r", 3, "Fixed."))["ok"]
    assert _field(next(c for c in fake.calls if "PATCH" in c and "repos/o/r/issues/3" in c), "state") == "closed"
    assert (await m.update_pr_body("o__r", 7, "new"))["ok"]


async def test_lock_commit_makes_a_fresh_commit_on_the_default_branch_tree(db):
    fake = Fake({("GET", "repos/o/r/git/ref/heads/main"): (0, json.dumps({"object": {"sha": "head1"}})),
                 ("GET", "repos/o/r/git/commits/head1"): (0, json.dumps({"tree": {"sha": "tree1"}})),
                 ("POST", "repos/o/r/git/commits"): (0, json.dumps({"sha": "lock1"}))})
    got = await _mgr(db, fake).lock_commit("o__r", "Glyph deploy lock 1")
    assert got == {"ok": True, "sha": "lock1"}
    post = next(c for c in fake.calls if "POST" in c)
    assert _field(post, "tree") == "tree1" and _field(post, "parents[]") == "head1"
