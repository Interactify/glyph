import json

from glyph.builtin.requirements_tools import (
    AskAreaTool, AskAreaArgs, ReqAddTool, ReqAddArgs, AreaSettleTool, AreaSettleArgs,
    LedgerStatusTool, LedgerStatusArgs, ScopeConfirmTool, ScopeConfirmArgs,
    ScopeSkipRestTool, ScopeSkipRestArgs, ReqDropTool, ReqDropArgs, ReqUpdateTool, ReqUpdateArgs)
from glyph.knowledge.requirements import LedgerStore

MSG = "Man skal kunne høre lyde der er tilknyttet dem. Det skal være i bedste AAA stil."


def _wire(tool, tmp_path, answer=None):
    # Every ledger tool now refuses a session that has no ledger (only the engine's fresh
    # project-build arming and `plan_project` create one), so the fixture creates it the way the
    # engine does before wiring the tool.
    st = LedgerStore(str(tmp_path))
    if not st.exists("s1"):
        st.save("s1", st.load("s1"))
    tool.db, tool.session_id, tool.fallback_dir = None, "s1", str(tmp_path)
    if hasattr(tool, "asker"):
        seen = tool._seen = []

        async def asker(question, options, multi, extra=None):
            seen.append((question, options, extra))
            return answer if not callable(answer) else answer(extra)
        tool.asker = asker
    if hasattr(tool, "messages_provider"):
        async def msgs():
            return [MSG]
        tool.messages_provider = msgs
    return tool


Q = [{"question": "Hvor mange fraktioner?", "options": ["1", "2", "3"], "recommended": "1", "multi": False},
     {"question": "Infanteri-stil?", "options": ["Realistisk", "Futuristisk"], "recommended": "Realistisk", "multi": False}]


async def test_ask_area_card_answers_are_recorded_as_decisions(tmp_path):
    card = json.dumps({"answers": [{"question": Q[0]["question"], "answer": "1"},
                                   {"question": Q[1]["question"], "answer": "Futuristisk"}]})
    t = _wire(AskAreaTool(), tmp_path, answer=card)
    res = await t.run(AskAreaArgs(area="Units", intro="Om units", questions=Q))
    assert res["ok"] and res["free_text"] is None
    assert [a["took_recommendation"] for a in res["answers"]] == [True, False]
    extra = t._seen[0][2]
    assert extra["area"] == "Units" and extra["questions"][0]["recommended"] == "1"
    led = LedgerStore(str(tmp_path)).load("s1")
    assert [(d.answer, d.by) for d in led.decisions] == [("1", "user"), ("Futuristisk", "user")]


async def test_ask_area_typed_reply_is_free_text_and_questions_stay_open(tmp_path):
    t = _wire(AskAreaTool(), tmp_path, answer="brug dine anbefalinger men futuristisk infanteri")
    res = await t.run(AskAreaArgs(area="Units", intro="", questions=Q))
    assert res["answers"] is None and res["free_text"].startswith("brug dine")
    led = LedgerStore(str(tmp_path)).load("s1")
    assert all(d.answer == "" for d in led.decisions)     # the model must record what it read


async def test_ask_area_refuses_a_recommendation_that_is_not_an_option(tmp_path):
    bad = [dict(Q[0], recommended="7")]
    res = await _wire(AskAreaTool(), tmp_path, answer="x").run(AskAreaArgs(area="Units", intro="", questions=bad))
    assert res["ok"] is False and "recommended" in res["error"]


async def test_req_add_checks_quotes_and_allocates_ids(tmp_path):
    t = _wire(ReqAddTool(), tmp_path)
    res = await t.run(ReqAddArgs(items=[
        {"area": "Codex", "text": "sounds", "kind": "feature", "source": "message",
         "quote": "høre lyde der er tilknyttet dem"},
        {"area": "Codex", "text": "video", "kind": "feature", "source": "message",
         "quote": "man skal kunne se video"}]))
    assert [r["id"] for r in res["added"]] == ["R1"]
    assert len(res["refused"]) == 1 and "not in any of your messages" in res["refused"][0]["reason"]


async def test_area_settle_refuses_with_open_questions(tmp_path):
    await _wire(AskAreaTool(), tmp_path, answer="fritekst").run(AskAreaArgs(area="Units", intro="", questions=Q))
    res = await _wire(AreaSettleTool(), tmp_path).run(AreaSettleArgs(area="Units"))
    assert res["ok"] is False and "Hvor mange fraktioner?" in res["error"]


async def test_area_settle_after_answers(tmp_path):
    card = json.dumps({"answers": [{"question": q["question"], "answer": q["recommended"]} for q in Q]})
    await _wire(AskAreaTool(), tmp_path, answer=card).run(AskAreaArgs(area="Units", intro="", questions=Q))
    res = await _wire(AreaSettleTool(), tmp_path).run(AreaSettleArgs(area="Units"))
    assert res["ok"] is True


async def test_scope_confirm_needs_every_area_settled_then_asks(tmp_path):
    st = LedgerStore(str(tmp_path))
    st.add("s1", [{"area": "Units", "text": "tanks", "kind": "feature", "source": "interview"}])
    t = _wire(ScopeConfirmTool(), tmp_path, answer="Ja, det er det hele")
    res = await t.run(ScopeConfirmArgs(summary="1 krav", confirm_label="Ja, det er det hele",
                                       more_label="Der mangler noget"))
    assert res["ok"] is False and "units" in res["error"]
    led = st.load("s1"); led.areas[0].status = "settled"; st.save("s1", led)
    res = await t.run(ScopeConfirmArgs(summary="1 krav", confirm_label="Ja, det er det hele",
                                       more_label="Der mangler noget"))
    assert res["ok"] and res["confirmed"] is True and st.load("s1").confirmed


async def test_scope_confirm_other_answer_is_returned_not_confirmed(tmp_path):
    st = LedgerStore(str(tmp_path))
    st.add("s1", [{"area": "Units", "text": "tanks", "kind": "feature", "source": "interview"}])
    led = st.load("s1"); led.areas[0].status = "settled"; st.save("s1", led)
    t = _wire(ScopeConfirmTool(), tmp_path, answer="lyd mangler")
    res = await t.run(ScopeConfirmArgs(summary="s", confirm_label="Ja", more_label="Nej"))
    assert res["confirmed"] is False and res["answer"] == "lyd mangler"
    assert not st.load("s1").confirmed


async def test_skip_rest_settles_open_areas_with_recommendations_marked_as_skip(tmp_path):
    await _wire(AskAreaTool(), tmp_path, answer="fritekst").run(AskAreaArgs(area="Units", intro="", questions=Q))
    res = await _wire(ScopeSkipRestTool(), tmp_path).run(ScopeSkipRestArgs(quote="det er nok, lav planen"))
    led = LedgerStore(str(tmp_path)).load("s1")
    assert res["ok"] and led.confirmed and led.skip_quote == "det er nok, lav planen"
    assert all(a.status == "settled" and a.settled_by == "skip" for a in led.areas)
    assert [(d.answer, d.by) for d in led.decisions] == [("1", "skip"), ("Realistisk", "skip")]


async def test_status_and_drop(tmp_path):
    await _wire(ReqAddTool(), tmp_path).run(ReqAddArgs(items=[
        {"area": "Codex", "text": "sounds", "kind": "feature", "source": "interview"}]))
    assert (await _wire(ReqDropTool(), tmp_path).run(ReqDropArgs(id="R1", reason="nej")))["ok"]
    st = await _wire(LedgerStatusTool(), tmp_path).run(LedgerStatusArgs())
    assert st["summary"]["requirements"] == 0 and st["requirements"][0]["status"] == "dropped"


# --- Fix round 1 ---------------------------------------------------------------------------

async def test_reasking_area_after_free_text_replaces_open_rows_not_duplicates(tmp_path):
    await _wire(AskAreaTool(), tmp_path, answer="fritekst").run(AskAreaArgs(area="Units", intro="", questions=Q))
    card = json.dumps({"answers": [{"question": q["question"], "answer": q["recommended"]} for q in Q]})
    res = await _wire(AskAreaTool(), tmp_path, answer=card).run(AskAreaArgs(area="Units", intro="", questions=Q))
    assert res["ok"] and res["answers"] is not None
    led = LedgerStore(str(tmp_path)).load("s1")
    units = [d for d in led.decisions if d.area == "units"]
    assert len(units) == 2
    assert all(d.by == "user" for d in units)
    assert [d.answer for d in units] == [Q[0]["recommended"], Q[1]["recommended"]]
    settle = await _wire(AreaSettleTool(), tmp_path).run(AreaSettleArgs(area="Units"))
    assert settle["ok"] is True


async def test_reasking_area_with_fewer_questions_drops_the_stale_one(tmp_path):
    await _wire(AskAreaTool(), tmp_path, answer="fritekst").run(AskAreaArgs(area="Units", intro="", questions=Q))
    await _wire(AskAreaTool(), tmp_path, answer="fritekst2").run(AskAreaArgs(area="Units", intro="", questions=[Q[1]]))
    led = LedgerStore(str(tmp_path)).load("s1")
    units = [d for d in led.decisions if d.area == "units"]
    assert len(units) == 1
    assert units[0].question == Q[1]["question"] and units[0].answer == ""


async def test_reasking_area_leaves_an_answered_decision_untouched(tmp_path):
    card = json.dumps({"answers": [{"question": Q[0]["question"], "answer": Q[0]["recommended"]}]})
    await _wire(AskAreaTool(), tmp_path, answer=card).run(AskAreaArgs(area="Units", intro="", questions=[Q[0]]))
    other_q = {"question": "Ny type?", "options": ["Ja", "Nej"], "recommended": "Ja", "multi": False}
    await _wire(AskAreaTool(), tmp_path, answer="fritekst").run(AskAreaArgs(area="Units", intro="", questions=[other_q]))
    led = LedgerStore(str(tmp_path)).load("s1")
    units = [d for d in led.decisions if d.area == "units"]
    assert len(units) == 2
    answered = next(d for d in units if d.question == Q[0]["question"])
    assert answered.answer == Q[0]["recommended"] and answered.by == "user"
    still_open = next(d for d in units if d.question == other_q["question"])
    assert still_open.answer == ""


async def test_card_answer_matching_no_open_question_refuses_partial_match_returns_unmatched(tmp_path):
    bad_card = json.dumps({"answers": [{"question": "Ukendt spørgsmål?", "answer": "x"}]})
    res = await _wire(AskAreaTool(), tmp_path, answer=bad_card).run(AskAreaArgs(area="Units", intro="", questions=Q))
    assert res["ok"] is False and "Ukendt spørgsmål?" in res["error"]

    mixed_card = json.dumps({"answers": [
        {"question": Q[0]["question"], "answer": Q[0]["recommended"]},
        {"question": "Ukendt spørgsmål?", "answer": "y"}]})
    res2 = await _wire(AskAreaTool(), tmp_path, answer=mixed_card).run(AskAreaArgs(area="Units", intro="", questions=Q))
    assert res2["ok"] is True
    assert [a["question"] for a in res2["answers"]] == [Q[0]["question"]]
    assert res2["unmatched"] == ["Ukendt spørgsmål?"]


async def test_scope_confirm_unattended_asker_uses_confirm_default(tmp_path):
    st = LedgerStore(str(tmp_path))
    st.add("s1", [{"area": "Units", "text": "tanks", "kind": "feature", "source": "interview"}])
    led = st.load("s1"); led.areas[0].status = "settled"; st.save("s1", led)

    t = ScopeConfirmTool()
    t.db, t.session_id, t.fallback_dir = None, "s1", str(tmp_path)

    async def unattended_asker(question, options, multi, extra=None):
        return (extra or {}).get("confirm_default", "")
    t.asker = unattended_asker

    res = await t.run(ScopeConfirmArgs(summary="1 krav", confirm_label="Ja, det er det hele",
                                       more_label="Der mangler noget"))
    assert res["ok"] and res["confirmed"] is True


def test_the_tools_are_registered_builtins():
    from glyph.builtin import builtin_tools
    names = {m.name for m, _ in builtin_tools()}
    assert {"ask_area", "req_add", "req_update", "req_drop", "area_settle", "ledger_status",
            "scope_confirm", "scope_skip_rest"} <= names


def test_clarify_event_carries_the_area_card():
    from glyph.agent.events import ClarifyRequested
    e = ClarifyRequested(id="c", question="Units", area="Units", intro="i", questions=Q)
    assert e.model_dump()["questions"][0]["recommended"] == "1"


# --- Final fix wave ------------------------------------------------------------------------

def _bare(tool, tmp_path):
    """A tool wired at a project dir that has NO ledger for this session."""
    tool.db, tool.session_id, tool.fallback_dir = None, "s1", str(tmp_path)
    if hasattr(tool, "asker"):
        async def asker(question, options, multi, extra=None):
            raise AssertionError("a ledger tool must not reach the person without a ledger")
        tool.asker = asker
    if hasattr(tool, "messages_provider"):
        async def msgs():
            return [MSG]
        tool.messages_provider = msgs
    return tool


async def test_no_ledger_tool_can_create_a_ledger_for_a_plain_chat_session(tmp_path):
    calls = [
        (ReqAddTool, ReqAddArgs(items=[{"area": "Codex", "text": "sounds", "kind": "feature",
                                        "source": "interview"}])),
        (ReqUpdateTool, ReqUpdateArgs(id="R1", text="x")),
        (ReqDropTool, ReqDropArgs(id="R1", reason="nej")),
        (AreaSettleTool, AreaSettleArgs(area="Units")),
        (LedgerStatusTool, LedgerStatusArgs()),
        (AskAreaTool, AskAreaArgs(area="Units", intro="", questions=Q)),
        (ScopeConfirmTool, ScopeConfirmArgs(summary="s", confirm_label="Ja", more_label="Nej")),
        (ScopeSkipRestTool, ScopeSkipRestArgs(quote="det er nok")),
    ]
    for cls, args in calls:
        res = await _bare(cls(), tmp_path).run(args)
        assert res["ok"] is False, cls.__name__
        assert "full-project plan" in res["error"], (cls.__name__, res)
        assert not LedgerStore(str(tmp_path)).exists("s1"), cls.__name__


async def test_req_drop_refuses_the_persons_own_words(tmp_path):
    t = _wire(ReqAddTool(), tmp_path)
    await t.run(ReqAddArgs(items=[
        {"area": "Codex", "text": "sounds", "kind": "feature", "source": "message",
         "quote": "høre lyde der er tilknyttet dem"},
        {"area": "Codex", "text": "a tool suggestion", "kind": "feature", "source": "proposal"}]))
    res = await _wire(ReqDropTool(), tmp_path).run(ReqDropArgs(id="R1", reason="for svært"))
    assert res["ok"] is False and "the person" in res["error"]
    assert LedgerStore(str(tmp_path)).load("s1").requirements[0].status == "active"
    ok = await _wire(ReqDropTool(), tmp_path).run(ReqDropArgs(id="R2", reason="ikke nødvendigt"))
    assert ok["ok"] is True


async def test_req_add_says_which_items_were_already_stored(tmp_path):
    item = {"area": "Codex", "text": "sounds", "kind": "feature", "source": "interview"}
    t = _wire(ReqAddTool(), tmp_path)
    first = await t.run(ReqAddArgs(items=[item]))
    assert [r["id"] for r in first["added"]] == ["R1"] and first["duplicates"] == []
    again = await _wire(ReqAddTool(), tmp_path).run(ReqAddArgs(items=[item]))
    assert again["added"] == []
    assert [d["id"] for d in again["duplicates"]] == ["R1"]
    assert again["duplicates"][0]["text"] == "sounds"


async def test_ask_area_refuses_two_questions_with_the_same_text(tmp_path):
    dup = [Q[0], dict(Q[1], question=Q[0]["question"])]
    res = await _wire(AskAreaTool(), tmp_path, answer="x").run(
        AskAreaArgs(area="Units", intro="", questions=dup))
    assert res["ok"] is False and Q[0]["question"] in res["error"]
    led = LedgerStore(str(tmp_path)).load("s1")
    assert [d.question for d in led.decisions] == []
