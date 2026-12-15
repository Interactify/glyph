"""Phase 6's final review: I1–I6, each pinned by a test that failed on 015320b5.

I1 a user test's findings are a model's walk, not a measurement: second check + cap, labelled so.
I2 a scan nobody is watching never auto-dispatches a fix run; the digest offers those items.
I3 review / explore / findings runs cannot run product checks.
I4 the digest carries what the per-shift notification told: initiatives to review, gate-rejected
   fixes, items that need a person.
I5 each digest line states the real reason: a duplicate is not "held"/"list full"; a finished plan
   is a plan finished, not a fix on a branch. (The reviewer's probe, turned into a test.)
I6 the survey's read-only files and the user test's nobody-watching wiring, on a real run.
"""
from __future__ import annotations

from datetime import timezone

import pytest

from glyph import server
from glyph.agent.second_opinion import CheckResult, Verdict
from glyph.improve.attention import AWAITING_CAP
from glyph.improve.digest import build_digest, render_digest
from glyph.improve.finding_check import CheckLog
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.persistence.db import Database

NIGHT = "2026-09-25T01:00:00+00:00"
SINCE = "2026-09-24T20:00:00+00:00"
UNTIL = "2026-09-25T06:00:00+00:00"


def _p(pid, *, status="proposed", category="bugfix", found_by="scanner", source=None, title=None,
       area="src", status_at=""):
    return Proposal(id=pid, category=category, area=area, title=title or pid, rationale="r",
                    planned_change="c", tier="verifiable",
                    source=source if source is not None else {"tool": "ruff", "rule_id": pid,
                                                              "file": "a.py", "line": 1, "evidence": "e"},
                    est_risk="low", status=status, found_by=found_by, status_at=status_at)


# ---- I1 --------------------------------------------------------------------------------------------

class _DB:
    async def get_session(self, sid):
        return {"id": sid, "kind": "usertest", "project_id": "p1"}


def _report(titles):
    import json
    from glyph.improve.usertest import FINDINGS_END, FINDINGS_START
    items = [{"title": t, "detail": "d", "severity": "high", "route": "/signup"} for t in titles]
    return f"{FINDINGS_START}\n{json.dumps(items)}\n{FINDINGS_END}"


async def test_a_user_tests_findings_pass_the_second_check_and_the_cap(tmp_path, monkeypatch):
    from glyph.improve.usertest import maybe_file_usertest_findings
    monkeypatch.setattr("glyph.improve.dispatch.project_dir", lambda pid: str(tmp_path))
    seen = []

    async def check(project_id, proposals):
        seen.append([p.title for p in proposals])
        return CheckResult({p.id: Verdict("refuted" if p.title == "Wrong" else "confirmed", "", "w")
                            for p in proposals}, "same model, fresh context")
    transcript = [{"role": "assistant", "content": _report(["Keep", "Wrong"])}]
    assert await maybe_file_usertest_findings(_DB(), "s1", transcript, checker=check) == 1
    (p,) = ProposalStore(str(tmp_path)).load()
    assert p.title == "Keep" and p.found_by == "model"          # a model's walk, never "audit"
    assert p.source["check"]["verdict"] == "confirmed"
    assert seen == [["Keep", "Wrong"]]
    assert {r["title"]: r["listed"] for r in CheckLog(str(tmp_path)).load()} == {"Keep": True, "Wrong": False}


async def test_a_user_test_on_a_full_list_is_capped_and_without_a_check_files_nothing(tmp_path, monkeypatch):
    from glyph.improve.usertest import maybe_file_usertest_findings
    monkeypatch.setattr("glyph.improve.dispatch.project_dir", lambda pid: str(tmp_path))
    ProposalStore(str(tmp_path)).save([_p(f"m{i}") for i in range(AWAITING_CAP)])

    async def confirm(project_id, proposals):
        return CheckResult({p.id: Verdict("confirmed", "", "y") for p in proposals}, "L")
    transcript = [{"role": "assistant", "content": _report(["Nine more"])}]
    assert await maybe_file_usertest_findings(_DB(), "s1", transcript, checker=confirm) == 0
    assert sum(1 for p in ProposalStore(str(tmp_path)).load() if p.status == "proposed") == AWAITING_CAP
    assert CheckLog(str(tmp_path)).load()[-1]["dropped"] == "full"
    # No checker: fails closed.
    transcript = [{"role": "assistant", "content": _report(["Another"])}]
    assert await maybe_file_usertest_findings(_DB(), "s1", transcript) == 0


async def test_the_engine_hands_the_user_test_its_second_check(monkeypatch):
    from glyph.agent.engine import Engine
    got = {}

    async def spy(db, session_id, transcript, **kw):
        got.update(kw)
        return 0
    monkeypatch.setattr("glyph.improve.usertest.maybe_file_usertest_findings", spy)

    async def no_charter(*a, **k):
        return False
    monkeypatch.setattr("glyph.steward.charter.maybe_save_charter", no_charter)
    e = Engine.__new__(Engine)
    e.db = None
    await e._persist_session_outcomes("s1", [])
    assert callable(got.get("checker"))


# ---- I2 --------------------------------------------------------------------------------------------

async def test_a_scan_nobody_watches_dispatches_no_fix_and_says_so(tmp_path, monkeypatch):
    from glyph.improve.scan import ScanResult
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    (tmp_path / "code").mkdir()
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    await db.set_improve_autonomy("p1", "bugfix", "auto")
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))

    async def fake_scan(root, cats, run, changed_files=None):
        return ScanResult(proposals=[_p("f1")], total=1)
    monkeypatch.setattr("glyph.improve.scan.scan_project", fake_scan)
    dispatched = []

    async def spy(*a, **kw):
        dispatched.append(kw)
        return {"ok": True}
    monkeypatch.setattr(server, "dispatch_fix_run", spy)
    try:
        res = await server._product_check_runner("p1", "scan", unattended=True)
        assert dispatched == []
        assert res["auto_left_for_you"] == 1 and "the digest offers them" in res["summary"]
        # ...and the item waits on the list, where the digest offers it.
        assert [p.id for p in ProposalStore(str(tmp_path / "app" / "p1")).load()
                if p.status == "proposed"] == ["f1"]
    finally:
        await db.close()


# ---- I3 --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["review", "explore", "findings", "ideas"])
def test_judging_runs_cannot_run_product_checks(kind):
    from glyph.agent.engine import _run_kind_blocked_tools
    assert "product_check" in _run_kind_blocked_tools({"kind": kind})


def test_a_survey_still_runs_them():
    from glyph.agent.engine import _run_kind_blocked_tools
    assert "product_check" not in _run_kind_blocked_tools({"kind": "survey"})


# ---- I4 --------------------------------------------------------------------------------------------

def test_the_digest_carries_what_needs_a_person():
    props = [_p("i", status="review", category="initiative", found_by="model", source={}),
             _p("g", status="failed"),
             _p("m", status="needs_manual", source={"manual_reason": "no tests cover this"})]
    d = build_digest(props, [], [], None, since=SINCE, until=UNTIL)
    assert {x["id"]: x["why"] for x in d.needs_you} == {
        "i": "built and waiting for your review", "g": "rejected by the gate",
        "m": "needs a person to finish it: no tests cover this"}
    assert d.headline == ("1 initiative to review · 1 fix rejected by the gate · 1 item needs you")
    assert d.has_news                                    # not a quiet night
    body = render_digest(d, timezone.utc)
    assert "Needs you:" in body and "- g — rejected by the gate" in body


# ---- I5 --------------------------------------------------------------------------------------------

async def test_a_duplicate_the_check_confirmed_is_not_held_or_full(tmp_path, monkeypatch):
    """The reviewer's probe: a dismissed idea re-proposed by a refill and confirmed by the check.
    It is already on the board — nothing held it and the list was not full."""
    from glyph.knowledge.improve import novel_for_area
    pdir = tmp_path / "app" / "p1"
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    ProposalStore(str(pdir)).save([_p("old", status="dismissed", category="ux", found_by="model",
                                      title="Improve the button contrast", source={})])
    again = _p("new", category="ux", found_by="model", title="Improve the button contrast", source={})
    result = CheckResult({"new": Verdict("confirmed", "src/a.tsx:1", "y")}, "L")
    written, held = server._list_checked(
        "p1", [again], [again], result,
        clear=lambda st: st.clear_area("src", {"ux"}, visual=False),
        novel=lambda kept, fresh: novel_for_area(kept, "src", fresh))
    assert (written, held) == (0, 0)
    rows = CheckLog(str(pdir)).load()
    assert rows[-1]["dropped"] == "duplicate"
    for r in rows:
        r["at"] = NIGHT
    d = build_digest(ProposalStore(str(pdir)).load(), rows, [], None, since=SINCE, until=UNTIL)
    assert d.held == [] and d.full == [] and d.duplicates == 1
    assert "held" not in d.headline and "full" not in d.headline


def test_a_finished_plan_is_counted_as_a_plan():
    props = [_p("pl", status="delivered", found_by="model",
                source={"plan_session_id": "s", "plan_done": True}, status_at=NIGHT),
             _p("fx", status="delivered", status_at=NIGHT)]
    d = build_digest(props, [], [], None, since=SINCE, until=UNTIL)
    assert {x["id"]: x["status"] for x in d.done} == {"pl": "plan_finished", "fx": "delivered"}
    assert d.headline.startswith("1 fix ready on a branch · 1 plan finished")


# ---- I6 --------------------------------------------------------------------------------------------

async def test_a_survey_run_cannot_write_files(tmp_path, monkeypatch):
    from glyph.business.survey import survey_task
    from tests.backend.test_ideas_rhythm import _engine_run
    built, _eng, d, _store = await _engine_run(tmp_path, monkeypatch, kind="survey",
                                               text=survey_task("every night", ""))
    try:
        files = built[0].get("files")
        assert files is not None and files.read_only is True
    finally:
        await d.close()


@pytest.mark.parametrize("kind,unattended", [("survey", True), ("scheduled", False)])
async def test_a_run_nobody_watches_cannot_start_a_user_test(tmp_path, monkeypatch, kind, unattended):
    """The survey (unattended) and a plain cron's run (attended for its gates, but nobody reads it,
    final review M4): the tool's nobody-watching wiring refuses a user test."""
    from glyph.business.survey import survey_task
    from glyph.tools.product_check import ProductCheckArgs
    from tests.backend.test_ideas_rhythm import _engine_run

    def setup(eng):
        eng.product_checks = server._product_check_runner
    built, _eng, d, _store = await _engine_run(tmp_path, monkeypatch, kind=kind, unattended=unattended,
                                               text=survey_task("every night", ""), setup=setup)
    try:
        tool = built[0].get("product_check")
        out = await tool.run(ProductCheckArgs(kind="usertest", quote="every night"))
        assert out == {"ok": False, "error": server.USERTEST_UNATTENDED}
    finally:
        await d.close()


# ---- minors that need a test -------------------------------------------------------------------------

async def test_a_quote_the_person_never_wrote_is_not_recorded_as_theirs():
    """M5: the model writes `quote`; only words found in the person's messages are passed on."""
    from glyph.tools.product_check import ProductCheckArgs, ProductCheckTool
    got = []

    async def runner(pid, kind, **kw):
        got.append(kw["quote"])
        return {"ok": True}

    async def said():
        return ["please audit the site before the launch"]
    tool = ProductCheckTool()
    tool.project_id, tool.runner, tool.messages_provider = "p1", runner, said
    out = await tool.run(ProductCheckArgs(kind="audit", quote="audit the site"))
    assert got == ["audit the site"] and "quote_not_theirs" not in out
    out = await tool.run(ProductCheckArgs(kind="audit", quote="the person demanded a full audit"))
    assert got[-1] == "" and "quote_not_theirs" in out


def test_the_digest_names_its_time_zone():
    """M1: 'Since Thu 20:00' in whose time? The zone is said."""
    from glyph.improve.digest import local_time
    assert local_time(SINCE, timezone.utc).endswith("UTC")


async def test_seen_is_per_item_and_stamped_at_the_digests_end(tmp_path, monkeypatch):
    """M2: what was seen is what the shown digest held, as of its end time."""
    from glyph.improve.digest import DigestState
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path))
    ProposalStore(str(tmp_path)).save([_p("w1"), _p("w2")])
    first = await server.get_digest("p1")
    assert {w["id"]: w["new"] for w in first["waiting"]} == {"w1": True, "w2": True}
    until = "2026-09-25T06:00:00+00:00"
    res = await server.digest_seen("p1", server.DigestSeen(until=until, ids=["w1"]))
    assert res["last_seen_at"] == until
    state = DigestState(str(tmp_path)).load()
    assert state["seen"] == {"w1": until}
    again = await server.get_digest("p1")
    assert {w["id"]: w["new"] for w in again["waiting"]} == {"w1": False, "w2": True}


def test_a_failed_check_is_said_as_not_filed_only():
    """M7: nothing was held by a check that did not run."""
    out = server._product_check_result("design", {"ok": True, "reviewed": 3, "written": 0,
                                                  "held": [{"title": "a"}], "checked_by": "",
                                                  "not_filed": "the second check could not run: x"})
    assert out["summary"] == "design: 3 finding(s) — not filed: the second check could not run: x"


def test_an_ideas_serves_line_quotes_nothing():
    """M8: an idea's title is the model's words; it is never shown in quote marks."""
    from glyph.improve.serves import serves_of
    assert serves_of(_p("i", source={"kind": "idea"}, found_by="model")).quote == ""
