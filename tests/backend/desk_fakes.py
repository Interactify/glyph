"""Fakes shared by the issue desk's tests: GitHub, the engine and the app. Nothing here reaches gh,
a model, git push or a dev server."""
from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from glyph.github.desk_report import parse_marker, render_claim

NOW = 1_800_000_000.0
APP = "http://127.0.0.1:5999"


class FakeGH:
    def __init__(self):
        self.issues: dict[int, dict] = {}
        self.comments: dict[int, list[dict]] = {}
        self.labels: dict[int, set[str]] = {}
        self.files: dict[str, bytes] = {}
        self.calls: list[tuple] = []
        self._next = 1000
        self.inject_claim_after_post = None    # (instance) — another Glyph claims in the same moment
        self.perms: dict[str, str] = {}         # login → GitHub permission
        self.pushes: list[tuple[str, str]] = [] # (path, refspec)
        self.prs: dict[int, dict] = {}
        self.refs: dict[str, dict] = {}         # ref → {"sha", "date"}
        self.identity: tuple[str, int] | None = None   # the bot this repository's work is done as
        self.created_issues: list[dict] = []
        self.merge_fails = False
        self.default_branch = "main"            # what GitHub says (the guard asks; the db row may be stale)
        self.default_fails = False

    def add_issue(self, n, assoc="MEMBER", created="2026-11-01", author="tas"):
        self.issues[n] = {"number": n, "title": f"bug {n}", "body": "it breaks", "state": "open",
                          "author": author, "author_association": assoc, "labels": [], "created_at": created}
        self.comments.setdefault(n, [])
        self.labels.setdefault(n, set())

    def add_comment(self, n, body, author="tas", assoc="MEMBER"):
        self._next += 1
        self.comments[n].append({"id": self._next, "author": author, "author_association": assoc,
                                 "body": body, "created_at": "t"})
        return self._next

    async def list_open_issues_rest(self, slug):
        self.calls.append(("list", slug))
        return {"ok": True, "issues": [{**i, "labels": sorted(self.labels[i["number"]])}
                                       for i in self.issues.values() if i["state"] == "open"]}

    async def list_recent_closed_issues_rest(self, slug, limit: int = 30):
        closed = [{**i, "labels": sorted(self.labels[i["number"]])}
                  for i in self.issues.values() if i["state"] == "closed"]
        return {"ok": True, "issues": closed[:limit]}

    async def issue_rest(self, slug, n):
        return {"ok": True, **self.issues[n]}

    async def issue_comments(self, slug, n):
        self.calls.append(("comments", n))
        return {"ok": True, "comments": [dict(c) for c in self.comments.get(n, [])]}

    async def post_comment(self, slug, n, body):
        self.calls.append(("post", n))
        cid = self.add_comment(n, body, author="glyph-bot", assoc="COLLABORATOR")   # a real bot has write access
        if self.inject_claim_after_post and "state=investigating" in body:
            other = self.inject_claim_after_post
            self.inject_claim_after_post = None
            # the other Glyph's claim landed FIRST: give it a lower id than ours
            self.comments[n].insert(len(self.comments[n]) - 1, {
                "id": cid - 500, "author": "glyph-bot", "author_association": "COLLABORATOR",
                "body": render_claim(instance=other, round=1, claimed_at=NOW - 10), "created_at": "t"})
        return {"ok": True, "id": cid, "url": f"u#{cid}"}

    async def delete_comment(self, slug, cid):
        self.calls.append(("delete", cid))
        for cs in self.comments.values():
            cs[:] = [c for c in cs if c["id"] != cid]
        return {"ok": True}

    async def ensure_label(self, slug, name, color="", description=""):
        return {"ok": True}

    async def label_issue(self, slug, n, add=None, remove=None):
        self.calls.append(("label", n, tuple(add or ()), tuple(remove or ())))
        self.labels[n] |= set(add or ())
        self.labels[n] -= set(remove or ())
        return {"ok": True}

    async def ensure_branch(self, slug, branch, from_branch):
        return {"ok": True, "created": False}

    async def put_file(self, slug, branch, path, content, message):
        self.files[path] = content
        return {"ok": True, "url": f"https://github.com/o/r/blob/{branch}/{path}?raw=true"}

    # ---- steps 3–5 ---------------------------------------------------------------------------------
    async def permission(self, slug, login):
        self.calls.append(("permission", login))
        return {"ok": True, "permission": self.perms.get(login, "none")}

    def identity_for(self, url_or_slug):
        return self.identity

    async def _git_auth(self, cwd, *args, url):
        if "push" in args:
            self.pushes.append((cwd, args[-1]))
        self.calls.append(("git", args))
        return 0, "", ""

    async def repo_default_branch(self, slug):
        if self.default_fails:
            return {"ok": False, "error": "HTTP 502"}
        return {"ok": True, "default_branch": self.default_branch}

    async def create_pr_rest(self, slug, *, head, base, title, body):
        n = max([99, *self.prs]) + 1
        self.prs[n] = {"head": head, "base": base, "title": title, "body": body, "merged": False}
        self.calls.append(("pr", n, head, base))
        return {"ok": True, "number": n, "url": f"https://github.com/o/r/pull/{n}"}

    async def merge_pr_rest(self, slug, number, *, title):
        self.calls.append(("merge", number, self.prs[number]["base"]))
        if self.merge_fails:
            return {"ok": False, "error": "not mergeable"}
        self.prs[number]["merged"] = True
        return {"ok": True, "sha": f"merge{number}"}

    async def pr_for(self, slug, head, base):
        open_ = [n for n, p in self.prs.items() if p["head"] == head and p["base"] == base and not p["merged"]]
        return {"ok": True, "number": open_[0] if open_ else None,
                "body": self.prs[open_[0]]["body"] if open_ else ""}

    async def pr_facts_rest(self, slug, number):
        self.calls.append(("pr_facts", number))
        p = self.prs.get(number)
        if p is None:
            return {"ok": False, "error": "HTTP 404"}
        return {"ok": True, "merged_at": p.get("merged_at") or "", "additions": p.get("additions"),
                "deletions": p.get("deletions")}

    async def update_pr_body(self, slug, number, body):
        self.prs[number]["body"] = body
        self.calls.append(("pr_body", number))
        return {"ok": True}

    async def compare(self, slug, base, head):
        merged = [p for p in self.prs.values() if p["merged"] and p["base"] == head]
        return {"ok": True, "ahead_by": len(merged),
                "commits": [{"sha": f"merge{n}", "message": p["title"]} for n, p in self.prs.items()
                            if p["merged"] and p["base"] == head]}

    async def create_issue_rest(self, slug, title, body, labels=None):
        n = 500 + len(self.created_issues)
        self.created_issues.append({"number": n, "title": title, "body": body, "labels": list(labels or [])})
        self.add_issue(n, assoc="COLLABORATOR", author="glyph-bot", created="2026-11-29")
        self.issues[n].update(title=title, body=body)
        self.labels[n] |= set(labels or [])
        return {"ok": True, "number": n}

    async def close_issue_rest(self, slug, n, comment):
        if comment:
            self.add_comment(n, comment, author="glyph-bot", assoc="COLLABORATOR")
        self.issues[n]["state"] = "closed"
        self.calls.append(("close", n))
        return {"ok": True}

    async def create_ref(self, slug, ref, sha):
        if ref in self.refs:
            return {"ok": False, "exists": True, "error": "Reference already exists"}
        self.refs[ref] = {"sha": sha, "date": NOW}
        self.calls.append(("create_ref", ref))
        return {"ok": True}

    async def lock_commit(self, slug, message):
        self.calls.append(("lock_commit", message))
        return {"ok": True, "sha": "lock"}

    async def get_ref(self, slug, ref):
        r = self.refs.get(ref)
        return {"ok": True, **r} if r else {"ok": False}

    async def delete_ref(self, slug, ref):
        self.refs.pop(ref, None)
        self.calls.append(("delete_ref", ref))
        return {"ok": True}

    def markers(self, n):
        return [(c["id"], parse_marker(c["body"])) for c in self.comments[n] if parse_marker(c["body"])]


class FakeEngine:
    """Records the run; `report` is what an investigation hands in (None = no report); `reports[kind]`
    what a fix / test_pr / hunt run hands in."""

    def __init__(self, db):
        self.db = db
        self.report = {"summary": "Saving crashes.", "reproduced": True, "question": "",
                       "findings": [{"claim": "Saving throws", "evidence": [{"kind": "command", "quote": "TypeError: x"}]}]}
        self.runs = []
        self.enqueued = {}                 # sid -> the keyword arguments it was queued with
        self.origins = {}
        self.accounts = {}
        self.unattended = set()
        self.reports = {
            "fix": {"summary": "Guarded the null.", "outcome": "fixed", "reason": "", "proof_check": "npm test"},
            "test_pr": {"passed": True, "summary": "Saving works.", "findings": [
                {"claim": "Saving works", "evidence": [{"kind": "command", "quote": "PASS saving works again"}]}]},
        }
        self.tool_for = {"fix": "report_fix", "test_pr": "report_test", "hunt": "report_hunt"}
        self.test_output = "PASS saving works again"

    def set_run_accounts(self, sid, accounts):
        self.accounts[sid] = list(accounts or [])

    async def set_unattended(self, sid, on):
        self.unattended.add(sid)

    def set_run_origins(self, sid, origins):
        self.origins[sid] = origins

    async def enqueue(self, sid, project_id, text, **kw):
        self.runs.append((sid, project_id, text))
        self.enqueued[sid] = kw
        kind = ((await self.db.get_session(sid)) or {}).get("kind") or ""
        if kind in self.tool_for:
            rep = self.reports.get(kind)
            out = self.test_output if kind != "fix" else "ok"
            await self.db.add_tool_event(uuid.uuid4().hex, sid, "repo_check", json.dumps({"name": "npm test"}),
                                         json.dumps({"ok": True, "output": out}), True)
            if rep is not None:
                await self.db.add_tool_event(uuid.uuid4().hex, sid, self.tool_for[kind], json.dumps(rep),
                                             json.dumps({"ok": True, "report": rep}), True)
            await self.db.set_session_status(sid, "done")
            return
        if self.report is not None:
            await self.db.add_tool_event(uuid.uuid4().hex, sid, "repo_check", json.dumps({"name": "npm test"}),
                                         json.dumps({"ok": True, "output": "FAIL TypeError: x"}), True)
            await self.db.add_tool_event(uuid.uuid4().hex, sid, "report_investigation",
                                         json.dumps(self.report),
                                         json.dumps({"ok": True, "report": self.report}), True)
        await self.db.set_session_status(sid, "done")


@asynccontextmanager
async def fake_app(project_id, parts, **kw):
    yield SimpleNamespace(services=[SimpleNamespace(url=APP + "/")])


@pytest.fixture(autouse=True)
def already_set_up(monkeypatch):
    """Import this where a test is about what the desk does once a repository is set up (desk_setup.py
    has its own tests)."""
    from glyph.github.desk_setup import SetupStage

    async def status(self, mgr, repo):
        return "ready"

    async def prepare(self, repo, path):
        return "this copy is set up the way the repository says", ""
    monkeypatch.setattr(SetupStage, "status", status)
    monkeypatch.setattr(SetupStage, "prepare", prepare)
