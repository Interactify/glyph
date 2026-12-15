"""A second model checks a finding before it reaches the person's list.

A model's finding is an opinion about code. Before it takes a place in the short list the person
reads, a second model (most often the same model with a fresh context, and labelled so) tries to
disprove it by reading what it cites. Confirmed goes on the list with the verdict attached; refuted
or unverified is held and logged — unless the person asked for these to be filed, in which case it
is written with the verdict and the person decides. A check that cannot run files nothing.
"""
import asyncio
import json
import tempfile
import unittest.mock
from pathlib import Path

import pytest

import glyph.tools.propose_improvements as pit_mod
from glyph.agent import second_opinion as so
from glyph.agent.llm import AssistantTurn
from glyph.agent.second_opinion import CheckResult, Verdict
from glyph.improve.finding_check import CheckLog, apply_verdicts
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.tools.propose_improvements import ProposeImprovementsArgs, ProposeImprovementsTool

_ALL_CATS = {c: "propose" for c in ("bugfix", "security", "dependencies", "performance", "ui",
                                    "ux", "design", "improvement", "research")}


class FakeDB:
    def __init__(self, root_dir=""):
        self._root = root_dir

    async def list_parts(self, project_id):
        return []

    async def get_improve_config(self, project_id):
        return dict(_ALL_CATS)

    async def get_project(self, project_id):
        return {"id": project_id, "root_dir": self._root}

    async def list_sessions(self, project_id):
        return []


def _checker(by_title: dict[str, str] | None = None, *, failed: str = "", label="same model, fresh context"):
    """A fake second check: each finding's verdict looked up by its title (default confirmed)."""
    calls: list = []

    async def check(proposals):
        calls.append([p.title for p in proposals])
        if failed:
            return CheckResult({}, label, failed=failed)
        return CheckResult({p.id: Verdict((by_title or {}).get(p.title, "confirmed"), "a.py:1",
                                          f"read it: {p.title}")
                            for p in proposals}, label)
    check.calls = calls
    return check


def _tool(tmp_path, monkeypatch, checker, *, kind=""):
    monkeypatch.setattr(pit_mod, "_project_dir", lambda pid: str(tmp_path))
    tool = ProposeImprovementsTool()
    tool.db = FakeDB()
    tool.project_id = "p1"
    tool.session_kind = kind
    tool.checker = checker
    return tool


def _item(title, **kw):
    base = dict(part="", area="src", category="bugfix", tier="verifiable", title=title,
                rationale="It is broken; the new test shows it.", planned_change="Change X.")
    base.update(kw)
    return base


# ---- the rule ---------------------------------------------------------------------------------

def test_parse_verdicts_missing_id_is_unverified():
    reply = ('I read both.\n{"verdicts": [{"id": "a", "verdict": "confirmed", "cite": "x.py:2", '
             '"why": "it is there"}]}')
    got = so.parse_verdicts(reply, ["a", "b"])
    assert got["a"] == Verdict("confirmed", "x.py:2", "it is there")
    assert got["b"].verdict == "unverified" and got["b"].why == "no verdict given"
    # no JSON at all: nothing was said, so nothing is confirmed
    assert {v.verdict for v in so.parse_verdicts("Looks fine to me.", ["a"]).values()} == {"unverified"}
    # a word that is not a verdict is not a verdict
    odd = so.parse_verdicts('{"verdicts": [{"id": "a", "verdict": "probably"}]}', ["a"])
    assert odd["a"].verdict == "unverified"


def test_confirmed_with_a_cite_that_does_not_check_out_is_unverified():
    verdicts = {"a": Verdict("confirmed", "src/ghost.py:9", "saw it"),
                "b": Verdict("confirmed", "src/real.py:1", "saw it"),
                "c": Verdict("refuted", "", "no such call")}
    got = so.downgrade_unconfirmed(verdicts, {"a": False, "b": True})
    assert got["a"].verdict == "unverified" and "did not check out" in got["a"].why
    assert got["b"].verdict == "confirmed"
    assert got["c"].verdict == "refuted"          # a refutation needs no citation to stand


def test_the_instruction_carries_the_content_rule_and_asks_to_disprove():
    s = so.FINDING_CHECK_INSTRUCTION
    assert "disprove" in s
    assert "never speak for a real client" in s.lower()
    assert "false claim about real people" in s
    assert '"verdicts"' in s


def test_check_is_a_kind_that_never_gets_a_plan_second_opinion():
    assert "check" in so.NEVER_KINDS


# ---- propose_improvements -----------------------------------------------------------------------

async def test_propose_improvements_writes_only_confirmed_findings(tmp_path, monkeypatch):
    checker = _checker({"Wrong": "refuted", "Unsure": "unverified"})
    tool = _tool(tmp_path, monkeypatch, checker)
    res = await tool.run(ProposeImprovementsArgs(proposals=[
        _item("Right"), _item("Wrong"), _item("Unsure")]))
    assert res["ok"] is True
    saved = ProposalStore(str(tmp_path)).load()
    assert [p.title for p in saved] == ["Right"]
    assert saved[0].source["check"]["verdict"] == "confirmed"
    assert saved[0].source["check"]["by"] == "same model, fresh context"
    assert res["checked"] == {"confirmed": 1, "refuted": 1, "unverified": 1}
    assert {h["title"]: h["verdict"] for h in res["held"]} == {"Wrong": "refuted", "Unsure": "unverified"}
    assert "1 refuted by the second check (same model, fresh context)" in res["summary"]
    assert "1 could not be confirmed" in res["summary"]
    rows = CheckLog(str(tmp_path)).load()
    assert {r["title"]: (r["verdict"], r["listed"]) for r in rows} == {
        "Right": ("confirmed", True), "Wrong": ("refuted", False), "Unsure": ("unverified", False)}
    assert all(r["why"] and r["by"] and r["at"] for r in rows)


async def test_a_findings_run_writes_refuted_items_with_the_verdict_attached(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, _checker({"Wrong": "refuted"}), kind="findings")
    res = await tool.run(ProposeImprovementsArgs(proposals=[_item("Right"), _item("Wrong")]))
    saved = {p.title: p for p in ProposalStore(str(tmp_path)).load()}
    assert set(saved) == {"Right", "Wrong"}
    assert saved["Wrong"].source["check"]["verdict"] == "refuted"
    assert saved["Wrong"].source["check"]["why"] == "read it: Wrong"
    assert res["held"] == []
    assert res["checked"]["refuted"] == 1


async def test_a_check_that_times_out_files_nothing_and_says_why(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, _checker(failed="it took longer than 600 seconds"))
    res = await tool.run(ProposeImprovementsArgs(proposals=[_item("One"), _item("Two")]))
    assert ProposalStore(str(tmp_path)).load() == []
    assert res["written"] == []
    assert "not filed: the second check could not run: it took longer than 600 seconds" in res["summary"]
    rows = CheckLog(str(tmp_path)).load()
    assert [r["verdict"] for r in rows] == ["not_run", "not_run"]
    assert all(not r["listed"] for r in rows)


async def test_a_findings_run_is_not_filed_either_when_the_check_cannot_run(tmp_path, monkeypatch):
    """The second check fails closed — even for what the person asked to have filed."""
    tool = _tool(tmp_path, monkeypatch, _checker(failed="the model server refused"), kind="findings")
    await tool.run(ProposeImprovementsArgs(proposals=[_item("One")]))
    assert ProposalStore(str(tmp_path)).load() == []


async def test_without_a_checker_nothing_is_filed(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, None)
    res = await tool.run(ProposeImprovementsArgs(proposals=[_item("One")]))
    assert ProposalStore(str(tmp_path)).load() == []
    assert "no second check is available in this context; nothing filed" in (
        res.get("error", "") + res.get("summary", ""))


async def test_an_item_already_on_the_board_is_not_sent_to_the_judge(tmp_path, monkeypatch):
    checker = _checker()
    tool = _tool(tmp_path, monkeypatch, checker)
    await tool.run(ProposeImprovementsArgs(proposals=[_item("One")]))
    res = await tool.run(ProposeImprovementsArgs(proposals=[_item("One"), _item("Two")]))
    assert checker.calls == [["One"], ["Two"]]
    assert [a["title"] for a in res["already"]] == ["One"]


def test_the_tool_outlives_the_check_it_waits_for():
    assert ProposeImprovementsTool.timeout_s >= so.SECOND_OPINION_TIMEOUT_S + 60


def test_apply_verdicts_is_pure():
    p = Proposal(id="a", category="bugfix", area="", title="A", rationale="r", planned_change="c",
                 tier="verifiable", source={"tool": "agent"}, est_risk="low")
    listable, held = apply_verdicts([p], CheckResult({"a": Verdict("confirmed", "a.py:1", "y")}, "L"),
                                    person_asked=False)
    assert listable[0].source["check"]["by"] == "L"
    assert "check" not in p.source and held == []


# ---- scanners and audits are measurements ----------------------------------------------------

async def test_scanner_ingestion_is_never_checked(tmp_path, monkeypatch):
    from glyph import server
    from glyph.improve.scan import ScanResult
    from glyph.persistence.db import Database

    db = await Database.connect(str(tmp_path / "db.sqlite"))
    (tmp_path / "code").mkdir()
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    spy = []

    class _Engine:
        async def check_findings(self, *a, **kw):
            spy.append(a)
            raise AssertionError("a measurement was sent to the judge")

    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server.app.state, "engine", _Engine(), raising=False)
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    found = [Proposal(id="s1", category="bugfix", area="a.py", title="ruff E1", rationale="r",
                      planned_change="c", tier="verifiable",
                      source={"tool": "ruff", "rule_id": "E1", "file": "a.py", "line": 1},
                      est_risk="low", found_by="scanner")]

    async def fake_scan(root, cats, run, changed_files=None):
        return ScanResult(proposals=found, total=1)
    monkeypatch.setattr("glyph.improve.scan.scan_project", fake_scan)
    try:
        res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
        assert res["ok"] is True
        assert spy == []
        assert [p.id for p in ProposalStore(str(tmp_path / "app" / "p1")).load()] == ["s1"]
    finally:
        await db.close()


# ---- the autopilot's model refills --------------------------------------------------------------

async def test_autopilot_subjective_refill_lists_only_confirmed_and_is_capped(tmp_path, monkeypatch):
    from glyph import server
    from glyph.improve.attention import AWAITING_CAP
    from glyph.persistence.db import Database

    root = tmp_path / "code"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.tsx").write_text("export const A = 1\n")
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(root))
    pdir = tmp_path / "app" / "p1"
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    # A full list: AWAITING_CAP measured items already wait for the person.
    ProposalStore(str(pdir)).save([
        Proposal(id=f"m{i}", category="security", area="x", title=f"measured {i}", rationale="r",
                 planned_change="c", tier="verifiable",
                 source={"tool": "bandit", "rule_id": f"B{i}", "file": "x.py", "line": 1, "evidence": "e"},
                 est_risk="low", found_by="scanner")
        for i in range(AWAITING_CAP)])

    def fake_reviewer(_llm):
        async def review(area, code, cats):
            return [Proposal(id=f"r-{t}", category="ux", area=area, title=t, rationale="r",
                             planned_change="c", tier="subjective", source={}, est_risk="med",
                             status="proposed", found_by="model")
                    for t in ("Keep", "Wrong")]
        return review
    monkeypatch.setattr("glyph.improve.review.make_reviewer", fake_reviewer)
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: object())
    monkeypatch.setattr(server, "_read_area_code", lambda root, area: "code")
    seen = []

    class _Engine:
        async def check_findings(self, project_id, proposals, **kw):
            seen.append([p.title for p in proposals])
            return CheckResult({p.id: Verdict("refuted" if p.title == "Wrong" else "confirmed",
                                              "src/a.tsx:1", "why") for p in proposals},
                               "same model, fresh context")
    monkeypatch.setattr(server.app.state, "engine", _Engine(), raising=False)
    try:
        await server._autopilot_subjective_refill("p1", str(root), set(), {"ux"})
        props = ProposalStore(str(pdir)).load()
        assert seen == [["Keep", "Wrong"]]
        assert "Wrong" not in {p.title for p in props}
        # Through `admit`: a model's opinion does not outrank a measurement on a full list.
        assert "Keep" not in {p.title for p in props if p.status == "proposed"}
        assert sum(1 for p in props if p.status == "proposed") == AWAITING_CAP
        held = {r["title"]: r for r in CheckLog(str(pdir)).load()}
        assert held["Wrong"]["verdict"] == "refuted" and held["Wrong"]["listed"] is False
        assert held["Keep"]["verdict"] == "confirmed" and held["Keep"]["listed"] is False
    finally:
        await db.close()


async def test_a_refill_whose_check_cannot_run_leaves_the_area_alone(tmp_path, monkeypatch):
    from glyph import server
    from glyph.persistence.db import Database

    root = tmp_path / "code"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.tsx").write_text("export const A = 1\n")
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(root))
    pdir = tmp_path / "app" / "p1"
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    ProposalStore(str(pdir)).save([Proposal(
        id="old", category="ux", area="src", title="Earlier confirmed", rationale="r",
        planned_change="c", tier="subjective", source={}, est_risk="med", found_by="model")])

    def fake_reviewer(_llm):
        async def review(area, code, cats):
            return [Proposal(id="new", category="ux", area=area, title="New one", rationale="r",
                             planned_change="c", tier="subjective", source={}, est_risk="med")]
        return review
    monkeypatch.setattr("glyph.improve.review.make_reviewer", fake_reviewer)
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: object())
    monkeypatch.setattr(server, "_read_area_code", lambda root, area: "code")

    class _Engine:
        async def check_findings(self, project_id, proposals, **kw):
            return CheckResult({}, "same model, fresh context", failed="the model server refused")
    monkeypatch.setattr(server.app.state, "engine", _Engine(), raising=False)
    try:
        await server._autopilot_subjective_refill("p1", str(root), set(), {"ux"})
        assert [p.title for p in ProposalStore(str(pdir)).load()] == ["Earlier confirmed"]
        assert [r["verdict"] for r in CheckLog(str(pdir)).load()] == ["not_run"]
    finally:
        await db.close()


# ---- the engine's check -----------------------------------------------------------------------

class _LLM:
    def __init__(self, model, reply=""):
        self.model = model
        self.reply = reply
        self.seen: list = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.seen.append((messages, [t.get("function", t).get("name") for t in (tools or [])]))
        return AssistantTurn(self.reply, [])


async def _engine(tmp_path, reviewer, settings=None):
    from glyph.agent.engine import Engine
    from glyph.knowledge.store import KnowledgeStore
    from glyph.persistence.db import Database
    from glyph.tools.base import ToolRegistry

    code = tmp_path / "code"
    (code / "src").mkdir(parents=True)
    (code / "src" / "a.py").write_text("".join(f"line {i}\n" for i in range(1, 11)))
    db = await Database.connect(str(tmp_path / "t.db"))
    await db.create_project("p1", "P", root_dir=str(code))
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p_p1"))
    seen: list = []

    def factory(model=None):
        return reviewer if (model or "main") == reviewer.model else _LLM(model or "main")

    e = Engine(db=db, llm_factory=factory,
               registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
               store_factory=lambda pid: store, broadcast=seen.append,
               reflect_enabled=lambda: False, verify_enabled=lambda: False,
               model_resolver=lambda s: ("main", "main"), llm_settings=settings or {"model": "main"})
    return e, db, seen


def _finding(pid, title, file="src/a.py", line=3):
    return Proposal(id=pid, category="bugfix", area="src", title=title, rationale="r",
                    planned_change="c", tier="verifiable",
                    source={"tool": "agent", "file": file, "line": line, "evidence": "line 3"},
                    est_risk="low", found_by="model")


async def test_check_without_a_session_creates_one_openable_check_session(tmp_path):
    reply = json.dumps({"verdicts": [
        {"id": "a", "verdict": "confirmed", "cite": "src/a.py:3", "why": "line 3 is there"},
        {"id": "b", "verdict": "confirmed", "cite": "src/a.py:99", "why": "made up"},
        {"id": "c", "verdict": "refuted", "cite": "src/a.py:1", "why": "not so"}]})
    e, db, seen = await _engine(tmp_path, _LLM("main", reply))
    try:
        res = await e.check_findings("p1", [_finding("a", "A"), _finding("b", "B"), _finding("c", "C")])
        assert res.failed == ""
        assert res.verdicts["a"].verdict == "confirmed"
        assert res.verdicts["b"].verdict == "unverified"         # its line does not exist
        assert res.verdicts["c"].verdict == "refuted"
        sessions = [s for s in await db.list_sessions("p1") if s.get("kind") == "check"]
        assert len(sessions) == 1
        sid = sessions[0]["id"]
        # One check session per project per day, each check a row in it (final review M6).
        assert sessions[0]["title"].startswith("Second checks · ")
        assert e.is_unattended(sid)
        rows = await db.list_delegations(sid)
        assert len(rows) == 1 and rows[0]["status"] == "done"
        assert rows[0]["title"] == "Second check (same model, fresh context) of 3 findings"
        await e.check_findings("p1", [_finding("a", "A")])
        assert [s["id"] for s in await db.list_sessions("p1") if s.get("kind") == "check"] == [sid]
        assert len(await db.list_delegations(sid)) == 2
    finally:
        await db.close()


async def test_a_check_given_a_session_uses_it(tmp_path):
    reply = '{"verdicts": [{"id": "a", "verdict": "confirmed", "cite": "src/a.py:3", "why": "y"}]}'
    e, db, seen = await _engine(tmp_path, _LLM("main", reply))
    try:
        await db.create_session("s1", "p1", "S", kind="findings")
        got = []
        res = await e.check_findings("p1", [_finding("a", "A")], session_id="s1", emit=got.append)
        assert res.verdicts["a"].verdict == "confirmed"
        assert not [s for s in await db.list_sessions("p1") if s.get("kind") == "check"]
        assert len(await db.list_delegations("s1")) == 1
        assert any(getattr(x, "type", "") == "delegation_started" for x in got)
    finally:
        await db.close()


async def test_a_check_that_raises_says_why_and_lists_nothing(tmp_path):
    class _Boom(_LLM):
        async def complete(self, *a, **kw):
            raise RuntimeError("the model server refused")
    e, db, _ = await _engine(tmp_path, _Boom("main"))
    try:
        res = await e.check_findings("p1", [_finding("a", "A")])
        assert "the model server refused" in res.failed
        assert res.verdicts == {}
    finally:
        await db.close()


async def test_a_check_that_runs_too_long_is_cut_off(tmp_path, monkeypatch):
    class _Slow(_LLM):
        async def complete(self, *a, **kw):
            await asyncio.sleep(5)
            return AssistantTurn("{}", [])
    monkeypatch.setattr(so, "SECOND_OPINION_TIMEOUT_S", 0.05)
    e, db, _ = await _engine(tmp_path, _Slow("main"))
    try:
        res = await e.check_findings("p1", [_finding("a", "A")])
        assert "longer than" in res.failed
    finally:
        await db.close()


def test_the_judge_registry_is_read_only(tmp_path):
    """The check uses the second opinion's registry: what reads, and nothing else."""
    from glyph.agent.engine import Engine
    from glyph.builtin import builtin_tools
    from glyph.tools.base import ToolRegistry
    from glyph.tools.shell import ShellTool

    def factory(store=None, disabled=None):
        tools = [ShellTool(), ProposeImprovementsTool()] + [f() for _m, f in builtin_tools()]
        return ToolRegistry([t for t in tools if t.name not in (disabled or set())])

    e = Engine.__new__(Engine)
    e.registry_factory = factory
    names = set(e._second_opinion_registry(None, set(), "p1").names())
    assert "propose_improvements" not in names and "shell" not in names
    assert names <= so.READS


def test_label_says_same_model_fresh_context_in_single_model_mode():
    from glyph.agent.engine import Engine
    e = Engine.__new__(Engine)
    e._llm_settings = {"verification_model": "big"}
    # single-model mode: the factory builds the one model whatever is asked for
    e.llm_factory = lambda model=None: _LLM("main")
    _llm, label = e._second_opinion_client("main", "main")
    assert label == "same model, fresh context"
    e.llm_factory = lambda model=None: _LLM(model or "main")
    _llm, label = e._second_opinion_client("main", "main")
    assert label == "model big"


# ---- a check that reaches its deadline ------------------------------------------------------------
# The same bound as the second opinion: shortly before it the judge is told to stop and give the
# verdicts it has, in one turn with no tools. What it reached stands; what it did not reach reads as
# unverified — not checked, never confirmed — and the row says it was cut short.

class _Investigator:
    def __init__(self, final="", final_boom=None):
        self.model = "main"
        self.final = final
        self.final_boom = final_boom
        self.seen: list = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.seen.append((messages, [t.get("function", t).get("name") for t in (tools or [])]))
        if not tools:
            if self.final_boom:
                raise self.final_boom
            return AssistantTurn(self.final, [])
        await asyncio.sleep(0.1)
        n = len(self.seen)
        from glyph.agent.llm import ToolCall
        return AssistantTurn("", [ToolCall(f"c{n}", "files", json.dumps(
            {"action": "read", "path": "src/a.py", "start_line": n % 10 + 1}))])


async def _deadline_engine(tmp_path, reviewer, monkeypatch):
    from glyph.builtin.tools import FilesTool
    from glyph.tools.base import ToolRegistry
    monkeypatch.setattr(so, "SECOND_OPINION_TIMEOUT_S", 1.5)
    e, db, seen = await _engine(tmp_path, reviewer)
    e.registry_factory = lambda store=None, disabled=None: ToolRegistry([FilesTool()])
    return e, db


async def test_a_check_near_its_deadline_keeps_what_it_checked(tmp_path, monkeypatch):
    final = json.dumps({"verdicts": [
        {"id": "a", "verdict": "confirmed", "cite": "src/a.py:3", "why": "line 3 is there"}]})
    reviewer = _Investigator(final=final)
    e, db = await _deadline_engine(tmp_path, reviewer, monkeypatch)
    try:
        res = await e.check_findings("p1", [_finding("a", "A"), _finding("b", "B")])
        assert res.failed == ""
        assert "files" in reviewer.seen[0][1] and reviewer.seen[-1][1] == []
        assert so.WRAP_UP_FINDINGS in (reviewer.seen[-1][0][-1].get("content") or "")
        assert res.verdicts["a"].verdict == "confirmed"
        assert res.verdicts["b"].verdict == "unverified"
        assert "time limit" in res.verdicts["b"].why
        sid = [s for s in await db.list_sessions("p1") if s.get("kind") == "check"][0]["id"]
        rows = await db.list_delegations(sid)
        assert rows[0]["status"] == "done"
        assert so.partial_check_note(1, 2) in rows[0]["result"]
    finally:
        await db.close()


async def test_a_check_whose_final_turn_fails_still_fails_closed(tmp_path, monkeypatch):
    e, db = await _deadline_engine(tmp_path, _Investigator(final_boom=RuntimeError("gone")),
                                   monkeypatch)
    try:
        res = await e.check_findings("p1", [_finding("a", "A")])
        assert res.failed == "it took longer than 1.5 seconds"
        assert res.verdicts == {}
    finally:
        await db.close()
