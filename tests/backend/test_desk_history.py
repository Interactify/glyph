"""The issue desk's overview: everything it found, fixed, tested and merged, with the run behind each step
(GET /api/projects/{id}/desk/history). Before it, an issue left the tab the moment it was finished."""
from __future__ import annotations

import json
import time

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from glyph import server
from glyph.github import desk_history
from glyph.persistence.db import Database

from tests.backend.desk_fakes import FakeGH

SLUG = "o__r"


@pytest_asyncio.fixture
async def db(tmp_path):
    db = await Database.connect(str(tmp_path / "t.db"))
    await _project(db)
    try:
        yield db
    finally:
        await db.close()


async def _project(db):
    await db.create_project("p1", "Acme")
    await db.add_github_repo(SLUG, "https://github.com/o/r", "/tmp/x-r", "main")
    await db.set_desk(SLUG, mode="fix", scope="all", branch="beta", project_id="p1", hunt=True)


async def run(db, sid, kind, title, at, *, report=None, copy="", status="done", project="p1"):
    """One finished (or running) desk run, as the desk leaves it behind."""
    await db.create_session(sid, project, title, kind=kind)
    await db.set_session_working_dir(sid, f"/h/desk/{copy or SLUG}")
    await db.conn.execute("UPDATE sessions SET status = ?, created_at = ?, updated_at = ? WHERE id = ?",
                          (status, f"2027-01-01 {at}:00", f"2027-01-01 {at}:30", sid))
    if report is not None:
        await db.conn.execute(
            "INSERT INTO tool_events (id, session_id, tool, result_json, ok, started_at) VALUES (?, ?, ?, ?, 1, ?)",
            (f"e-{sid}", sid, {"test_pr": "report_test"}.get(kind, f"report_{kind}"), json.dumps({"ok": True, "report": report}),
             f"2027-01-01 {at[:3]}{int(at[3:]) + 5:02d}:00"))
    await db.conn.commit()


async def repo(db):
    return await db.get_github_repo(SLUG)


async def test_an_issue_carries_every_run_behind_it_in_order(db):
    await db.put_desk_issue(SLUG, 45, state="fixing")
    await run(db, "f1", "fix", f"🛠 #45 fix · {SLUG}", "10:00", copy=f"{SLUG}--fix-45",
              report={"summary": "Moved the port. Added a test."})
    await run(db, "t1", "test_pr", f"🧪 #45 test · {SLUG}", "10:20", copy=f"{SLUG}--fix-45",
              report={"passed": False, "summary": "Mostly fine.", "findings": [
                  {"claim": "A note", "kind": "note"}, {"claim": "The old address is still used", "kind": "problem_remains"}]})
    await run(db, "f2", "fix", f"🛠 #45 fix · {SLUG}", "10:40", copy=f"{SLUG}--fix-45", status="running")
    got = await desk_history.history(db, "p1")
    (issue,) = got["items"]
    assert (issue["type"], issue["number"], issue["group"]) == ("issue", 45, "now")
    assert [(r["id"], r["kind"], r["live"]) for r in issue["runs"]] == [
        ("f1", "fix", False), ("t1", "test_pr", False), ("f2", "fix", True)]
    fix, test, going = issue["runs"]
    assert fix["text"] == "Moved the port." and fix["ended"] - fix["started"] == 300
    assert test["outcome"] == "problems" and test["text"] == "The old address is still used"   # not the note
    assert going["ended"] is None


async def test_a_test_without_a_report_says_nothing_about_passing(db):
    await db.put_desk_issue(SLUG, 1, state="stopped", stopped_why="the Tester gave no report")
    await run(db, "t1", "test_pr", f"🧪 #1 test · {SLUG}", "10:00", copy=f"{SLUG}--fix-1")
    (issue,) = (await desk_history.history(db, "p1"))["items"]
    assert issue["runs"][0]["outcome"] == "none"
    assert (issue["group"], issue["stopped_why"]) == ("you", "the Tester gave no report")


async def test_closed_is_merged_only_when_github_said_the_pr_was(db):
    # #45 has a fix_sha and was never merged: the column is the candidate's commit, not a merge.
    await db.put_desk_issue(SLUG, 1, state="closed", fix_sha="abc", pr_number=9)
    await db.put_desk_issue(SLUG, 2, state="closed", fix_sha="abc", pr_number=10)
    await db.note_desk_issue(SLUG, 1, merged_at=1000.0, added=20, deleted=8)
    await db.put_desk_issue(SLUG, 3, state="shipped", pr_number=11)          # merged a moment ago
    got = await desk_history.history(db, "p1")
    assert {i["number"]: i["group"] for i in got["items"]} == {1: "merged", 2: "closed", 3: "merged"}
    assert got["totals"]["merged"] == 2


async def test_what_waits_for_a_person_depends_on_how_far_glyph_goes_itself(db):
    for n, state in enumerate(("stopped", "needs-human", "proposed", "question", "answered", "queued-fix", "seen"), 1):
        await db.put_desk_issue(SLUG, n, state=state, pr_number=7 if state == "proposed" else 0)
    groups = {i["number"]: i["group"] for i in (await desk_history.history(db, "p1"))["items"]}
    assert groups == {1: "you", 2: "you", 3: "you", 4: "now", 5: "now", 6: "now"}        # never `seen`
    await db.set_desk(SLUG, mode="investigate", scope="all", branch="beta", project_id="p1")
    groups = {i["number"]: i["group"] for i in (await desk_history.history(db, "p1"))["items"]}
    assert (groups[4], groups[5]) == ("you", "you")


async def test_a_repository_taken_off_the_desk_keeps_its_history(db):
    await db.put_desk_issue(SLUG, 1, state="closed")
    await db.put_desk_issue(SLUG, 2, state="queued-fix")
    await db.set_desk(SLUG, mode="off", scope="all", branch="beta", project_id="p1")
    got = await desk_history.history(db, "p1")
    assert {i["number"]: i["group"] for i in got["items"]} == {1: "closed", 2: "off"}    # nothing works on it


async def test_hunts_and_setups_are_items_of_their_own(db):
    await run(db, "h1", "hunt", "🔭 hunt · api (src/tools)", "09:00", copy=f"{SLUG}--hunt",
              report={"summary": "Read the tools.", "findings": []})
    await run(db, "s1", "setup", f"🧰 setup · {SLUG}", "08:00", copy=f"{SLUG}--setup", report={"note": ""})
    await run(db, "x1", "chat", "a chat of the person's", "09:30")
    got = (await desk_history.history(db, "p1"))["items"]
    assert [(i["type"], i.get("area", "")) for i in got] == [("hunt", "src/tools"), ("setup", "")]


async def test_another_repositorys_runs_are_not_this_ones(db):
    await db.add_github_repo("o__r--x", "https://github.com/o/r--x", "/tmp/x2", "main")
    await db.set_desk("o__r--x", mode="fix", scope="all", branch="beta", project_id="p1")
    await db.put_desk_issue(SLUG, 1, state="fixing")
    await db.put_desk_issue("o__r--x", 1, state="fixing")
    await run(db, "f1", "fix", "🛠 #1 fix · o__r--x", "10:00", copy="o__r--x--fix-1")
    got = {i["slug"]: [r["id"] for r in i["runs"]] for i in (await desk_history.history(db, "p1"))["items"]}
    assert got == {SLUG: [], "o__r--x": ["f1"]}


async def test_newest_first_and_the_rest_on_request(db):
    for n in range(1, 6):
        await db.put_desk_issue(SLUG, n, state="closed")
        await run(db, f"f{n}", "fix", f"🛠 #{n} fix · {SLUG}", f"1{n}:00", copy=f"{SLUG}--fix-{n}")
    got = await desk_history.history(db, "p1", limit=2)
    assert [i["number"] for i in got["items"]] == [5, 4] and got["more"] == 3
    assert got["totals"]["closed"] == 5                                     # the totals count them all


# --- what GitHub knows and the desk did not keep: titles, when it was merged, how big it was ----------
async def test_the_desk_learns_what_github_knows_once(db):
    gh = FakeGH()
    gh.add_issue(44, created="2026-12-31T10:00:00Z")
    gh.issues[44].update(title="Wrong number of results", state="closed", labels=["glyph:found"])
    gh.prs[49] = {"head": "glyph/fix-44", "base": "beta", "title": "t", "body": "", "merged": True,
                  "merged_at": "2026-12-31T17:33:00Z", "additions": 20, "deletions": 8}
    await db.put_desk_issue(SLUG, 44, state="closed", pr_number=49)
    before = (await db.get_desk_issue(SLUG, 44))["updated_at"]
    await run(db, "h1", "hunt", "🔭 hunt · r (search)", "09:00", copy=f"{SLUG}--hunt", report={
        "summary": "s", "findings": [{"claim": "Wrong number of results"}]})
    asked: set = set()
    await desk_history.learn(db, gh, await repo(db), {}, asked)
    row = await db.get_desk_issue(SLUG, 44)
    assert (row["title"], row["found"], row["found_in"], row["added"], row["deleted"]) == (
        "Wrong number of results", 1, "h1", 20, 8)
    assert row["merged_at"] and row["updated_at"] == before                 # nothing happened to the issue now
    gh.calls.clear()
    await desk_history.learn(db, gh, await repo(db), {}, asked)
    assert gh.calls == []
    got = await desk_history.history(db, "p1")
    issue = next(i for i in got["items"] if i["type"] == "issue")
    hunt = next(i for i in got["items"] if i["type"] == "hunt")
    assert issue["found_in"] == "h1" and hunt["filed"] == [44] and got["totals"]["found"] == 1


async def test_what_github_cannot_say_is_asked_once_not_every_pass(db):
    class Gone(FakeGH):
        async def issue_rest(self, slug, n):
            self.calls.append(("issue", n))
            return {"ok": False, "error": "HTTP 404"}
    gh, asked = Gone(), set()
    await db.put_desk_issue(SLUG, 1, state="closed")
    for _ in range(3):
        await desk_history.learn(db, gh, await repo(db), {}, asked)
    assert gh.calls == [("issue", 1)]


async def test_an_open_issues_new_title_is_kept_without_asking(db):
    gh = FakeGH()
    await db.put_desk_issue(SLUG, 1, state="queued")
    await db.note_desk_issue(SLUG, 1, title="old", opened_at=5.0)
    await desk_history.learn(db, gh, await repo(db), {1: {"number": 1, "title": "new", "labels": []}}, set())
    assert (await db.get_desk_issue(SLUG, 1))["title"] == "new" and gh.calls == []


def test_the_route_answers_for_the_project(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))

    async def fill(db):
        await _project(db)
        await db.put_desk_issue(SLUG, 1, state="closed", pr_number=3)
    with TestClient(server.app) as client:
        client.portal.call(fill, server.app.state.db)
        got = client.get("/api/projects/p1/desk/history").json()
        assert client.get("/api/projects/nope/desk/history").json()["items"] == []
    assert got["ok"] is True
    assert got["items"][0]["url"] == "https://github.com/o/r/issues/1"
    assert got["items"][0]["pr_url"] == "https://github.com/o/r/pull/3"


@pytest.mark.parametrize("text,line", [
    ("One thing. Another.", "One thing."),
    ("Uses v1.2 of it. Done", "Uses v1.2 of it."),
    ("", ""),
    ("word " * 100, None),
])
def test_a_report_becomes_one_line(text, line):
    got = desk_history.one_line(text)
    assert len(got) <= 280 and (got == line if line is not None else got.endswith("…"))


def test_a_fix_is_told_by_what_it_changed_not_by_what_was_searched():
    # The directive asks the Worker to say what it searched for, and it says so first.
    text = "Searched for `a`, `b.c` and every caller. Read the engine. Added a boundary. Ran it."
    assert desk_history._outcome("fix", {"summary": text}) == ("done", "Added a boundary.")
    assert desk_history._outcome("fix", {"summary": "Searched for `a`."}) == ("done", "Searched for `a`.")


def test_findings_that_do_not_say_what_they_are_are_not_shown_as_the_problem():
    # Reports from before 1/1 2027 listed what worked among the findings, without a kind.
    report = {"passed": False, "summary": "The example is fixed. A slow start still fails.",
              "findings": [{"claim": "The original example is fixed"}, {"claim": "A slow start fails"}]}
    assert desk_history._outcome("test_pr", report) == (
        "problems", "The example is fixed. A slow start still fails.")


def test_a_hunt_is_told_by_what_it_found():
    found = [{"claim": "A file is lost"}, {"claim": "B"}]
    assert desk_history._outcome("hunt", {"summary": "I read the README.", "findings": found}) == (
        "done", "A file is lost (+1 more)")
    assert desk_history._outcome("hunt", {"summary": "s", "findings": []}) == ("done", "Found nothing it could show")


def test_the_clock_reads_sqlite_and_github_times_as_utc():
    assert desk_history.epoch("2027-01-01 14:13:06") == desk_history.epoch("2027-01-01T14:13:06Z") == 1798812786
    assert desk_history.epoch("") is None and desk_history.epoch("nonsense") is None
    assert time.gmtime(1798812786).tm_hour == 14
