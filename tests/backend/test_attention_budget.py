# tests/backend/test_attention_budget.py
"""The person's attention is budgeted (docs/harness.md, "Working on its own — the one work list").

A night of reviews could put forty cards in front of the person, and a list nobody can read in a
few minutes is a list nobody reads. At most AWAITING_CAP items wait for a decision; past that a
model's new idea enters only by outranking the weakest one waiting, which is set aside
(`deferred` — "not now": kept, not dismissed, not counted). Scanner and audit piles are not capped
— they are deterministic and replace themselves — but they do take up the person's attention."""
from glyph.improve.attention import AWAITING_CAP, rank_key
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.tools.propose_improvements import ProposeImprovementsArgs, ProposeImprovementsTool
import glyph.tools.propose_improvements as pit_mod
from tests.backend.second_check_fakes import confirm_all

_ALL_CATS = {c: "propose" for c in ("bugfix", "security", "dependencies", "performance", "ui",
                                     "ux", "design", "improvement", "research")}
FULL = ("the list of items awaiting the person is full (12); this does not outrank what is "
        "waiting. Do not resend it or change its category; report it as not filed.")


class FakeDB:
    async def list_parts(self, project_id):
        return []

    async def get_improve_config(self, project_id):
        return dict(_ALL_CATS)

    async def get_project(self, project_id):
        return {"id": project_id, "root_dir": ""}

    async def list_sessions(self, project_id):
        return []


def _tool(tmp_path, monkeypatch, *, session_kind="", unattended=None):
    monkeypatch.setattr(pit_mod, "_project_dir", lambda pid: str(tmp_path))
    tool = ProposeImprovementsTool()
    tool.checker = confirm_all        # the second check, confirming everything (explicit)
    tool.db = FakeDB()
    tool.project_id = "proj1"
    tool.session_kind = session_kind
    if unattended is not None:
        tool.unattended = lambda: unattended
    return tool


def _p(pid, *, category="improvement", found_by="model", status="proposed", source=None,
       title=None) -> Proposal:
    return Proposal(id=pid, category=category, area="", title=title or f"waiting {pid}",
                    rationale="r", planned_change="c", tier="advisory", source=source or {},
                    est_risk="med", status=status, found_by=found_by)


def _item(title, category="improvement"):
    # No file: every item here is a model's opinion with no citation — the weakest evidence.
    return dict(part="", area="", category=category, tier="advisory", title=title,
                rationale=f"why {title}", planned_change=f"change for {title}")


def _statuses(tmp_path):
    return {p.id: p.status for p in ProposalStore(str(tmp_path)).load()}


# --- the rank: what it serves, then who found it, what it cites, what kind ---------------------
# (Phase 6 replaced the interim rank, which began with who found it, with what an item SERVES —
# improve/serves.py. A measurement serves a defect, so it still outranks a model's opinion; an
# adopted issue was asked for, and now outranks both. The finder is the third term.)

def test_who_found_it_ranks_after_what_it_serves():
    scanner, audit = _p("s", found_by="scanner"), _p("a", found_by="audit")
    human, model = _p("h", found_by="human"), _p("m", found_by="model")
    assert rank_key(scanner) == rank_key(audit)
    assert rank_key(scanner) > rank_key(human) > rank_key(model)
    # an adopted issue was ASKED for: it outranks a measurement
    assert rank_key(_p("i", found_by="human", source={"issue_number": 4})) > rank_key(scanner)
    # ...over evidence and category: a scanner's research note outranks a model's cited security bug.
    cited = {"file": "a.py", "line": 3, "evidence": "eval(x)"}
    assert rank_key(_p("s2", found_by="scanner", category="research")) > \
        rank_key(_p("m2", category="security", source=cited))


def test_a_proposal_from_before_found_by_existed_is_read_off_its_source():
    # The finder term alone (rank_key's third): what it serves differs by source, by design.
    scanner, human, model = (rank_key(_p(k, found_by=k))[2] for k in ("scanner", "human", "model"))
    legacy = lambda src: rank_key(_p("x", found_by="", source=src))[2]    # noqa: E731
    assert legacy({"tool": "ruff", "rule_id": "F401"}) == scanner
    assert legacy({"issue_number": 7, "issue_url": "u"}) == human
    # a scanner's finding later filed AS an issue is still a scanner's
    assert legacy({"tool": "bandit", "rule_id": "B101", "issue_number": 9}) == scanner
    # the agent tool's own items are a model's, with or without an issue
    assert legacy({"tool": "agent", "rule_id": "agent-1", "issue_number": 3}) == model
    assert legacy({}) == model and legacy({"area": "x"}) == model


def test_evidence_ranks_second():
    quoted = _p("q", source={"file": "a.py", "line": 3, "evidence": "eval(x)"})
    filed = _p("f", source={"file": "a.py"})
    bare = _p("n")
    assert rank_key(quoted) > rank_key(filed) > rank_key(bare)
    # evidence beats category among the same finder
    assert rank_key(_p("f2", category="research", source={"file": "a.py"})) > \
        rank_key(_p("n2", category="security"))


def test_category_ranks_last_in_the_documented_order():
    order = ["security", "bugfix", "dependencies", "performance", "ux", "ui", "design",
             "improvement", "research"]
    keys = [rank_key(_p(c, category=c)) for c in order]
    assert keys == sorted(keys, reverse=True) and len(set(keys)) == len(keys)
    # a category outside the list ranks below all of them
    assert rank_key(_p("h", category="health")) < rank_key(_p("r", category="research"))


def test_rank_is_deterministic():
    p = _p("x", category="ux", source={"file": "a.py"})
    assert rank_key(p) == rank_key(Proposal.from_dict(p.to_dict()))


# --- the cap on the write path --------------------------------------------------------------------

async def test_a_full_list_refuses_an_item_that_does_not_outrank_what_is_waiting(tmp_path, monkeypatch):
    waiting = [_p(f"w{i}", category="bugfix") for i in range(AWAITING_CAP)]
    ProposalStore(str(tmp_path)).save(waiting)
    tool = _tool(tmp_path, monkeypatch)
    res = await tool.run(ProposeImprovementsArgs(proposals=[
        _item("Same rank as the weakest", category="bugfix"),
        _item("Below everything waiting", category="research"),
    ]))
    assert res["written"] == []
    assert [r["error"] for r in res["rejected"]] == [FULL, FULL]
    assert _statuses(tmp_path) == {p.id: "proposed" for p in waiting}


async def test_an_item_that_outranks_the_weakest_defers_it_in_the_same_save(tmp_path, monkeypatch):
    waiting = [_p(f"w{i}", category="bugfix") for i in range(AWAITING_CAP - 1)]
    waiting.append(_p("weak", category="research", title="Look into a new library"))
    store = ProposalStore(str(tmp_path))
    store.save(waiting)

    saves: list[list[Proposal]] = []
    real_save = ProposalStore.save

    def spy(self, proposals):
        saves.append(list(proposals))
        return real_save(self, proposals)
    monkeypatch.setattr(ProposalStore, "save", spy)

    tool = _tool(tmp_path, monkeypatch)
    res = await tool.run(ProposeImprovementsArgs(proposals=[_item("Tighten the input check",
                                                                  category="security")]))
    [w] = res["written"]
    assert w["title"] == "Tighten the input check"
    assert w["deferred"] == {"id": "weak", "title": "Look into a new library"}
    assert "deferred to make room: Look into a new library" in res["summary"]
    assert res["deferred"] == [{"id": "weak", "title": "Look into a new library",
                                "for": "Tighten the input check"}]

    got = _statuses(tmp_path)
    assert got["weak"] == "deferred"                       # kept, not dismissed
    weak = next(p for p in ProposalStore(str(tmp_path)).load() if p.id == "weak")
    assert weak.source["deferred_by"] == "cap"             # told apart from a person's "not now"
    assert got[w["id"]] == "proposed"
    assert sum(1 for s in got.values() if s == "proposed") == AWAITING_CAP
    # One write: the new item and the deferral land together — never a board holding 13.
    assert len(saves) == 1
    assert sum(1 for p in saves[0] if p.status == "proposed") == AWAITING_CAP


async def test_the_weakest_among_equals_is_the_newest(tmp_path, monkeypatch):
    waiting = [_p(f"w{i}", category="research") for i in range(AWAITING_CAP)]
    ProposalStore(str(tmp_path)).save(waiting)
    res = await _tool(tmp_path, monkeypatch).run(ProposeImprovementsArgs(proposals=[
        _item("Better than a research note", category="ux")]))
    assert res["written"][0]["deferred"]["id"] == f"w{AWAITING_CAP - 1}"


async def test_a_batch_admits_its_best_items_first(tmp_path, monkeypatch):
    waiting = [_p(f"w{i}", category="design") for i in range(AWAITING_CAP - 1)]
    ProposalStore(str(tmp_path)).save(waiting)
    res = await _tool(tmp_path, monkeypatch).run(ProposeImprovementsArgs(proposals=[
        _item("a research note", category="research"),
        _item("a security hole", category="security"),
    ]))
    # The one free slot goes to the security item; the research note does not outrank a design item.
    assert [w["title"] for w in res["written"]] == ["a security hole"]
    assert [(r["title"], r["error"], r["reason"]) for r in res["rejected"]] == [
        ("a research note", FULL, "full")]


async def test_deferred_items_do_not_count(tmp_path, monkeypatch):
    board = [_p(f"w{i}", category="bugfix") for i in range(AWAITING_CAP - 1)]
    board += [_p(f"d{i}", category="bugfix", status="deferred") for i in range(3)]
    board += [_p("x", category="bugfix", status="dismissed"), _p("y", category="bugfix", status="failed")]
    ProposalStore(str(tmp_path)).save(board)
    res = await _tool(tmp_path, monkeypatch).run(ProposeImprovementsArgs(proposals=[
        _item("fits in the last slot", category="research")]))
    assert [w["title"] for w in res["written"]] == ["fits in the last slot"]
    assert "deferred" not in res["written"][0]
    assert res.get("deferred") == []


async def test_scanner_ingestion_is_not_capped_but_counts(tmp_path, monkeypatch):
    store = ProposalStore(str(tmp_path))
    store.save([_p(f"m{i}", category="design") for i in range(AWAITING_CAP)])
    scanned = [_p(f"s{i}", category="bugfix", found_by="scanner", source={"rule_id": f"s{i}"})
               for i in range(5)]
    store.replace_for_categories({"bugfix"}, scanned)
    got = _statuses(tmp_path)
    assert sum(1 for s in got.values() if s == "proposed") == AWAITING_CAP + 5   # nothing refused
    assert "deferred" not in got.values()                                       # nothing set aside

    # They take up the person's attention: with only scanner items waiting, a model's idea cannot
    # outrank any of them.
    store.save([_p(f"s{i}", category="research", found_by="scanner") for i in range(AWAITING_CAP)])
    res = await _tool(tmp_path, monkeypatch).run(ProposeImprovementsArgs(proposals=[
        _item("a model's security idea", category="security")]))
    assert res["written"] == [] and res["rejected"][0]["error"] == FULL


async def test_an_item_already_on_the_board_is_not_counted_twice(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    first = await tool.run(ProposeImprovementsArgs(proposals=[_item("once", category="bugfix")]))
    pid = first["written"][0]["id"]
    ProposalStore(str(tmp_path)).save(
        ProposalStore(str(tmp_path)).load()
        + [_p(f"w{i}", category="bugfix") for i in range(AWAITING_CAP - 1)])
    again = await tool.run(ProposeImprovementsArgs(proposals=[_item("once", category="bugfix")]))
    # The same id is already waiting: nothing is refused for a full list, nothing is deferred,
    # and it is not reported as a write.
    assert again["rejected"] == [] and again["deferred"] == []
    assert again["written"] == []
    assert again["already"] == [{"id": pid, "title": "once", "category": "bugfix",
                                 "status": "proposed"}]
    assert again["summary"].startswith("wrote 0 of 1 proposal(s)")
    assert "1 already on the board (proposed)" in again["summary"]
    assert sum(1 for s in _statuses(tmp_path).values() if s == "proposed") == AWAITING_CAP


# --- "not now" from the person is the same status -----------------------------------------------

async def test_the_person_can_say_not_now_and_bring_it_back(tmp_path, monkeypatch):
    from glyph import server
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / pid))
    store = ProposalStore(str(tmp_path / "p1"))
    store.save([_p("a"), _p("b", status="delivered")])

    assert (await server.defer_proposal("p1", "a"))["ok"] is True
    assert store.load()[0].status == "deferred"
    assert store.load()[0].source["deferred_by"] == "person"
    # Only an item awaiting a decision can be set aside — a delivered fix has a branch.
    res = await server.defer_proposal("p1", "b")
    assert res["ok"] is False and res["error"]
    assert (await server.defer_proposal("p1", "nope"))["ok"] is False

    # The existing way back into the queue brings it back.
    assert (await server.requeue_proposal("p1", "a"))["ok"] is True
    assert {p.id: p.status for p in store.load()} == {"a": "proposed", "b": "delivered"}
    assert "deferred_by" not in store.load()[0].source


# --- what the person asked to have filed is not capped -------------------------------------------

async def test_a_findings_run_files_everything_on_a_full_board(tmp_path, monkeypatch):
    waiting = [_p(f"w{i}", category="bugfix") for i in range(AWAITING_CAP)]
    ProposalStore(str(tmp_path)).save(waiting)
    items = [_item(f"finding {i}", category="research") for i in range(8)]
    res = await _tool(tmp_path, monkeypatch, session_kind="findings").run(
        ProposeImprovementsArgs(proposals=items))
    assert len(res["written"]) == 8 and res["rejected"] == [] and res["deferred"] == []
    got = _statuses(tmp_path)
    assert sum(1 for s in got.values() if s == "proposed") == AWAITING_CAP + 8   # nothing set aside
    # ...and what it filed counts: an ordinary run afterwards is refused.
    res = await _tool(tmp_path, monkeypatch).run(ProposeImprovementsArgs(proposals=[
        _item("an idea of the model's own", category="research")]))
    assert res["written"] == [] and res["rejected"][0]["reason"] == "full"


async def test_any_other_run_is_still_capped(tmp_path, monkeypatch):
    ProposalStore(str(tmp_path)).save([_p(f"w{i}", category="bugfix") for i in range(AWAITING_CAP)])
    for kind in ("", "review", "explore", "ideas", "survey"):
        res = await _tool(tmp_path, monkeypatch, session_kind=kind).run(ProposeImprovementsArgs(
            proposals=[_item(f"idea in a {kind or 'plain'} run", category="research")]))
        assert res["written"] == [] and res["rejected"][0]["reason"] == "full"
        assert res["set_aside"] == []


# --- a conversation with the person sets aside what does not fit; nothing is refused -------------
# Session 2d29f5a7 (2026-10-14): a four-repo review, then "opret alle opgaverne". 18 findings, 12
# filed, 5 refused as "full" — the person asked for all of them and five existed only as prose in
# the transcript. In a conversation someone is there to ask; what the cap would refuse is written
# set aside (`deferred`, deferred_by "cap"): the attention budget holds, and nothing is lost.

FULL_BOARD = [_p(f"w{i}", category="bugfix") for i in range(AWAITING_CAP)]


async def test_a_chat_on_a_full_board_sets_items_aside_instead_of_refusing(tmp_path, monkeypatch):
    ProposalStore(str(tmp_path)).save(FULL_BOARD)
    items = [_item(f"finding {i}", category="research") for i in range(5)]
    res = await _tool(tmp_path, monkeypatch, session_kind="normal", unattended=False).run(
        ProposeImprovementsArgs(proposals=items))
    assert res["rejected"] == [] and res["written"] == [] and res["deferred"] == []
    assert [s["title"] for s in res["set_aside"]] == [f"finding {i}" for i in range(5)]
    board = {p.id: p for p in ProposalStore(str(tmp_path)).load()}
    for s in res["set_aside"]:
        assert board[s["id"]].status == "deferred"
        assert board[s["id"]].source["deferred_by"] == "cap"      # can be told from a person's "not now"
    # The budget holds: still exactly the cap waiting, and what was there before is untouched.
    assert sum(1 for p in board.values() if p.status == "proposed") == AWAITING_CAP
    assert all(board[p.id].status == "proposed" for p in FULL_BOARD)


async def test_a_chat_reports_waiting_and_set_aside_truthfully(tmp_path, monkeypatch):
    # One free slot, one item that outranks the weakest waiting, three that do not.
    board = [_p(f"w{i}", category="design") for i in range(AWAITING_CAP - 2)]
    board.append(_p("weak", category="research", title="Look into a new library"))
    ProposalStore(str(tmp_path)).save(board)
    items = [_item("a research note", category="research"),
             _item("a security hole", category="security"),
             _item("another note", category="research"),
             _item("a bug", category="bugfix"),
             _item("a third note", category="research")]
    res = await _tool(tmp_path, monkeypatch, session_kind="normal", unattended=False).run(
        ProposeImprovementsArgs(proposals=items))
    assert sorted(w["title"] for w in res["written"]) == ["a bug", "a security hole"]
    assert [s["title"] for s in res["set_aside"]] == ["a research note", "another note",
                                                      "a third note"]
    assert res["deferred"] == [{"id": "weak", "title": "Look into a new library", "for": "a bug"}]
    assert res["rejected"] == []
    summary = res["summary"]
    assert "5 of 5" in summary and "2 waiting" in summary and "3 set aside" in summary
    # The model is told they are filed — never the refusal's "report it as not filed".
    assert "not filed" not in summary
    assert "do not resend" in summary.lower()
    got = _statuses(tmp_path)
    assert sum(1 for s in got.values() if s == "proposed") == AWAITING_CAP
    assert sum(1 for s in got.values() if s == "deferred") == 4          # 3 set aside + 1 displaced


async def test_an_unattended_normal_run_is_still_refused(tmp_path, monkeypatch):
    # autopilot's Fix and Build runs are `normal` sessions marked unattended (improve/dispatch.py):
    # nobody asked for what they propose, so the cap refuses it as before.
    ProposalStore(str(tmp_path)).save(FULL_BOARD)
    res = await _tool(tmp_path, monkeypatch, session_kind="normal", unattended=True).run(
        ProposeImprovementsArgs(proposals=[_item("autopilot's own idea", category="research")]))
    assert res["written"] == [] and res["set_aside"] == []
    assert [(r["reason"], r["error"]) for r in res["rejected"]] == [("full", FULL)]
    assert _statuses(tmp_path) == {p.id: "proposed" for p in FULL_BOARD}


async def test_a_normal_run_with_nothing_wired_is_refused(tmp_path, monkeypatch):
    # Not knowing whether anyone is there is not a yes: the tool outside a wired run keeps refusing.
    ProposalStore(str(tmp_path)).save(FULL_BOARD)
    res = await _tool(tmp_path, monkeypatch, session_kind="normal").run(
        ProposeImprovementsArgs(proposals=[_item("an idea", category="research")]))
    assert res["set_aside"] == [] and res["rejected"][0]["reason"] == "full"


async def test_a_set_aside_item_is_logged_as_listed(tmp_path, monkeypatch):
    # It reached the ledger, so the digest must not say "the list was full, it was not filed".
    from glyph.improve.finding_check import CheckLog
    ProposalStore(str(tmp_path)).save(FULL_BOARD)
    res = await _tool(tmp_path, monkeypatch, session_kind="normal", unattended=False).run(
        ProposeImprovementsArgs(proposals=[_item("a note", category="research")]))
    [s] = res["set_aside"]
    [row] = [r for r in CheckLog(str(tmp_path)).load() if r["id"] == s["id"]]
    assert row["listed"] is True and "dropped" not in row


async def test_a_chat_on_a_full_board_is_still_offered_call_again(tmp_path, monkeypatch):
    from glyph.tools.propose_improvements import MAX_BATCH
    ProposalStore(str(tmp_path)).save(FULL_BOARD)
    many = [_item(f"item {i}", category="research") for i in range(MAX_BATCH + 3)]
    res = await _tool(tmp_path, monkeypatch, session_kind="normal", unattended=False).run(
        ProposeImprovementsArgs(proposals=many))
    assert len(res["set_aside"]) == MAX_BATCH
    assert "call again with the rest" in res["summary"]    # the rest would be set aside, not bounce


def test_admit_sets_aside_only_when_asked():
    from glyph.improve.attention import admit
    full = [_p(f"w{i}", category="bugfix") for i in range(AWAITING_CAP)]
    new = _p("n", category="research", title="a note")
    refused = admit(full, [new])
    assert [p.id for p in refused.refused] == ["n"] and refused.set_aside == []
    assert not refused.changed
    kept = admit(full, [new], set_aside=True)
    assert kept.refused == [] and [p.id for p in kept.set_aside] == ["n"]
    assert kept.changed
    [stored] = [p for p in kept.proposals if p.id == "n"]
    assert stored.status == "deferred" and stored.source["deferred_by"] == "cap"
    assert new.status == "proposed"                       # pure: the caller's item is not mutated


def test_the_engine_wires_the_session_kind_into_the_tool():
    import inspect
    from glyph.agent import engine
    src = inspect.getsource(engine)
    wire = src[src.index("def _wire_propose_improvements"):]
    wire = wire[:wire.index("_wire_propose_improvements(registry)")]
    assert 'pit.session_kind = str((session or {}).get("kind") or "")' in wire
    # ...and whether anyone is there: a `normal` session is the person's chat or autopilot's run.
    assert "pit.unattended = lambda: self.is_unattended(item.session_id)" in wire


# --- the order of the checks, and what the result invites ----------------------------------------

async def test_a_rejected_idea_is_refused_before_it_competes_for_a_place(tmp_path, monkeypatch):
    waiting = [_p(f"w{i}", category="research") for i in range(AWAITING_CAP)]
    dismissed = Proposal(id="old", category="security", area="", title="Tighten the input check",
                         rationale="r", planned_change="change for Tighten the input check",
                         tier="advisory", source={}, est_risk="med", status="dismissed",
                         dismissed_reason="validated upstream", dismissed_at="2026-09-20T08:00:00+00:00")
    ProposalStore(str(tmp_path)).save(waiting + [dismissed])
    before = _statuses(tmp_path)
    # A security item would outrank every research note waiting — but the person rejected it.
    res = await _tool(tmp_path, monkeypatch).run(ProposeImprovementsArgs(proposals=[
        _item("Tighten the input check", category="security")]))
    assert res["written"] == [] and res["deferred"] == []
    [rej] = res["rejected"]
    assert rej["reason"] == "dismissed" and "validated upstream" in rej["error"]
    assert _statuses(tmp_path) == before


async def test_call_again_is_offered_only_while_the_list_has_room(tmp_path, monkeypatch):
    from glyph.tools.propose_improvements import MAX_BATCH
    tool = _tool(tmp_path, monkeypatch)
    many = [_item(f"item {i}") for i in range(MAX_BATCH + 3)]
    res = await tool.run(ProposeImprovementsArgs(proposals=many))
    assert res["truncated"] and "3 more were dropped" in res["summary"]
    assert "call again" not in res["summary"]              # the list is full: the rest would bounce

    ProposalStore(str(tmp_path)).save([])
    res = await _tool(tmp_path, monkeypatch, session_kind="findings").run(
        ProposeImprovementsArgs(proposals=many))
    assert "call again with the rest" in res["summary"]    # uncapped: the rest can still be filed
