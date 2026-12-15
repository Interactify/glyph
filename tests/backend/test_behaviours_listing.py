"""Bundles decide, and one listing shows it all.

A bundle is the set of behaviours a model tier carries. The loop asks the bundle — not the model's
size — whether a repeated call is soft-nudged or skipped; `default_hooks` refuses a bundle that
drops a behaviour no bundle may drop; and `GET /api/behaviours` lists every catalogued behaviour
with what it costs when it speaks and whether the named bundle carries it.
"""
import dataclasses
import json

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from glyph import server
from glyph.agent import events as ev
from glyph.agent.behaviours import CATALOGUE, REPEAT_SOFT, carried, cost, speak
from glyph.agent.hooks import default_hooks
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.tools.base import Tool, ToolRegistry

_BOTH = frozenset({"small", "large"})


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    return TestClient(server.app)


# ── the listing ──────────────────────────────────────────────────────────────────────────────────

def test_the_listing_returns_every_catalogued_behaviour(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        got = client.get("/api/behaviours?bundle=small").json()
    assert got["bundle"] == "small"
    rows = got["rows"]
    assert [r["name"] for r in rows] == list(CATALOGUE)
    for r in rows:
        b = CATALOGUE[r["name"]]
        assert r["purpose"] == b.purpose and r["hook"] == b.hook and r["avoid_when"] == b.avoid_when
        assert r["bundles"] == sorted(b.bundles)
        assert r["required"] is b.required and r["dynamic"] is b.dynamic
        assert r["cost"] == cost(b)
        assert r["active"] is ("small" in b.bundles)


def test_the_large_bundle_marks_repeat_skip_inactive(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        large = {r["name"]: r["active"]
                 for r in client.get("/api/behaviours?bundle=large").json()["rows"]}
        small = {r["name"]: r["active"]
                 for r in client.get("/api/behaviours?bundle=small").json()["rows"]}
    assert large["repeat_skip"] is False and large["repeat_soft"] is True
    assert small["repeat_skip"] is True and small["repeat_soft"] is False
    assert large["read_loop"] is True and small["read_loop"] is True


def test_without_a_bundle_the_listing_names_the_servers_bundle_and_follows_it(monkeypatch, tmp_path):
    """The page shows the bundle the SERVER's runs use — the one it says it listed — not one the
    browser worked out from its own copy of the settings."""
    window = {"n": 1_048_576}

    async def listed():
        return window["n"]
    monkeypatch.setattr(server, "_main_listed_window", listed)
    with _client(monkeypatch, tmp_path) as client:
        on = client.get("/api/behaviours").json()            # the main model lists a 1M window
        window["n"] = 38_400
        off = client.get("/api/behaviours").json()
    assert on["bundle"] == "large" and off["bundle"] == "small"
    on_ = {r["name"]: r["active"] for r in on["rows"]}
    off_ = {r["name"]: r["active"] for r in off["rows"]}
    assert on_["repeat_skip"] is False and off_["repeat_skip"] is True


def test_an_unknown_bundle_is_refused(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        r = client.get("/api/behaviours?bundle=medium")
    assert r.status_code == 400


# ── what a behaviour costs ───────────────────────────────────────────────────────────────────────

def test_a_fixed_behaviour_costs_exactly_what_it_costs_when_it_speaks():
    """Measured from the text the loop injects: a said behaviour is tagged, so its price is the
    tagged message's, the same number `speak()` puts on its BehaviourSpoke."""
    for b in CATALOGUE.values():
        if b.dynamic or not b.text or b.in_result:
            continue
        out = []
        speak([], b.name, b.text, out.append)
        assert cost(b) == out[0].tokens, b.name


def test_words_that_ride_in_a_tool_result_are_priced_untagged_and_a_notice_costs_nothing():
    for b in CATALOGUE.values():
        if not b.text:
            assert cost(b) == 0, b.name
        elif b.in_result and not b.dynamic:
            assert cost(b) == len(b.text) // 4, b.name
    assert CATALOGUE["repeat_skip"].in_result and not CATALOGUE["repeat_soft"].in_result


def test_a_dynamic_behaviour_is_priced_from_its_fixed_part_a_floor():
    b = CATALOGUE["verify_rejected"]
    assert b.dynamic
    out = []
    speak([], b.name, b.text.replace("{feedback}", ""), out.append)
    assert cost(b) == out[0].tokens            # the placeholder itself is not charged
    out = []
    speak([], b.name, b.text.replace("{feedback}", "x" * 400), out.append)
    assert cost(b) < out[0].tokens             # what it really cost is at least this


def test_every_behaviour_with_live_parts_is_marked_dynamic():
    for b in CATALOGUE.values():
        if "{" in b.text:
            assert b.dynamic, b.name
    for name in ("no_final_answer", "verify_rejected", "verify_rejected_retry",
                 "find_miss_cap", "same_input_cap", "no_progress"):
        assert CATALOGUE[name].dynamic, name
    assert not CATALOGUE["read_loop"].dynamic and not CATALOGUE["repeat_skip"].dynamic


# ── required behaviours ──────────────────────────────────────────────────────────────────────────

def test_every_required_behaviour_is_carried_by_both_bundles():
    required = {b.name for b in CATALOGUE.values() if b.required}
    assert required == {"fold", "verify_rejected", "verify_rejected_retry", "verify_findings", "leaf_retry_feedback",
                        "coordinator_revision", "subagent_report", "handed_off"}
    for name in required:
        assert CATALOGUE[name].bundles == _BOTH, name


def test_a_bundle_that_drops_a_required_behaviour_is_an_error_at_default_hooks(monkeypatch):
    monkeypatch.setitem(CATALOGUE, "verify_rejected",
                        dataclasses.replace(CATALOGUE["verify_rejected"], bundles=frozenset({"large"})))
    with pytest.raises(ValueError, match="verify_rejected"):
        default_hooks("small")
    default_hooks("large")                     # the bundle that still carries it is fine


def test_an_unknown_bundle_drops_every_required_behaviour():
    with pytest.raises(ValueError):
        default_hooks("medium")


def test_carried_is_the_bundles_behaviours():
    assert "repeat_skip" in carried("small") and "repeat_skip" not in carried("large")
    assert "repeat_soft" in carried("large") and "repeat_soft" not in carried("small")
    assert carried("small") | carried("large") == set(CATALOGUE)


# ── the loop asks the bundle ─────────────────────────────────────────────────────────────────────

class _Args(BaseModel):
    pass


class _Ping(Tool):
    name = "ping"
    description = "counts how often it actually runs"
    args_model = _Args

    def __init__(self):
        self.runs = 0

    async def run(self, args):
        self.runs += 1
        return {"ok": True, "n": self.runs}


class _Scripted:
    def __init__(self, turns):
        self.turns, self.calls = list(turns), 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        turn = self.turns[self.calls]
        self.calls += 1
        return turn


def _repeat_script():
    # a:1 three times, never in a row: the total-repeat guard's case, not the consecutive breaker's
    calls = ['{"a": 1}', '{"a": 2}', '{"a": 1}', '{"a": 2}', '{"a": 1}']
    return _Scripted([AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", "ping", a)])
                      for i, a in enumerate(calls)] + [AssistantTurn(content="done", tool_calls=[])])


async def _run(large_model):
    tool, out = _Ping(), []
    msgs = await run_agent("x", _repeat_script(), ToolRegistry([tool]), out.append,
                           large_model=large_model, verify_before_done=False)
    skipped = [e for e in out if e.type == "tool_call_result"
               and (e.summary or "").startswith("repeated call")]
    soft = [m for m in msgs if m.get("role") == "user" and REPEAT_SOFT in str(m.get("content"))]
    spoken = [e.name for e in out if isinstance(e, ev.BehaviourSpoke)]
    return tool.runs, skipped, soft, spoken


@pytest.mark.parametrize("large_model", [False, True])
async def test_the_default_bundles_keep_each_tier_as_it_was(large_model):
    runs, skipped, soft, spoken = await _run(large_model)
    if large_model:
        assert runs == 5 and not skipped and len(soft) == 1 and "repeat_soft" in spoken
    else:
        assert runs == 4 and skipped and not soft and "repeat_skip" in spoken


def _set_bundles(monkeypatch, name, bundles):
    monkeypatch.setitem(CATALOGUE, name, dataclasses.replace(CATALOGUE[name], bundles=bundles))


async def test_the_bundle_decides_not_the_model_size(monkeypatch):
    # the small bundle given the soft nudge instead of the skip: a small model now dispatches
    _set_bundles(monkeypatch, "repeat_soft", _BOTH)
    _set_bundles(monkeypatch, "repeat_skip", frozenset())
    runs, skipped, soft, _ = await _run(large_model=False)
    assert runs == 5 and not skipped and len(soft) == 1


async def test_a_large_bundle_carrying_the_skip_skips(monkeypatch):
    _set_bundles(monkeypatch, "repeat_soft", frozenset())
    _set_bundles(monkeypatch, "repeat_skip", _BOTH)
    runs, skipped, soft, _ = await _run(large_model=True)
    assert runs == 4 and skipped and not soft


async def _cut_off_run(large_model):
    """Work, then a reply cut off by the output limit — `cut_off`'s case — then a real answer."""
    tool, out = _Ping(), []
    llm = _Scripted([AssistantTurn(content="", tool_calls=[ToolCall("c0", "ping", "{}")]),
                     AssistantTurn(content="Now I will check the res", tool_calls=[],
                                   finish_reason="length"),
                     AssistantTurn(content="All checked.", tool_calls=[])])
    msgs = await run_agent("x", llm, ToolRegistry([tool]), out.append,
                           large_model=large_model, verify_before_done=False)
    told = [m for m in msgs if m.get("role") == "user"
            and str(m.get("content")).startswith("[Glyph · cut_off]")]
    spoken = [e.name for e in out if isinstance(e, ev.BehaviourSpoke)]
    answers = [e.content for e in out if e.type == "assistant_message_complete"]
    return told, spoken, answers, llm.calls


async def test_a_behaviour_the_bundle_does_not_carry_is_absent(monkeypatch):
    """Law 8: off means absent. Narrowed to the small bundle, `cut_off` speaks in a small run and in
    a large run is not there at all — no message, no event, and the cut-off reply is the answer the
    run ends on, exactly as if the rule had never been written."""
    _set_bundles(monkeypatch, "cut_off", frozenset({"small"}))
    told, spoken, answers, calls = await _cut_off_run(large_model=False)
    assert len(told) == 1 and "cut_off" in spoken and calls == 3
    assert answers[-1] == "All checked."
    told, spoken, answers, calls = await _cut_off_run(large_model=True)
    assert told == [] and "cut_off" not in spoken and calls == 2
    assert answers[-1] == "Now I will check the res"


async def test_a_bundle_with_neither_repeat_guard_just_runs_the_call(monkeypatch):
    _set_bundles(monkeypatch, "repeat_soft", frozenset())
    _set_bundles(monkeypatch, "repeat_skip", frozenset())
    runs, skipped, soft, spoken = await _run(large_model=False)
    assert runs == 5 and not skipped and not soft
    assert "repeat_soft" not in spoken and "repeat_skip" not in spoken


# ── a sub-agent's behaviours, read beside its thread ─────────────────────────────────────────────

async def test_a_sub_agents_spoken_behaviours_are_read_as_names_and_counts():
    from glyph.agent.engine import Engine
    from glyph.persistence.db import Database

    db = await Database.connect(":memory:")
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "T")
    e = Engine.__new__(Engine)
    e.db = db
    await e._persist("s1", [ev.BehaviourSpoke(name="read_loop", tokens=42, delegation_id="d1"),
                            ev.BehaviourSpoke(name="cut_off", tokens=9, delegation_id="d1"),
                            ev.BehaviourSpoke(name="read_loop", tokens=42, delegation_id="d1"),
                            ev.BehaviourSpoke(name="cut_off", tokens=9, delegation_id="d2"),
                            ev.BehaviourSpoke(name="no_final_answer", tokens=30)])
    assert await db.get_delegation_behaviours("d1") == [
        {"name": "read_loop", "count": 2, "tokens": 84},
        {"name": "cut_off", "count": 1, "tokens": 9},
    ]
    assert await db.get_delegation_behaviours("nobody") == []
    # the thread itself still carries none of them
    assert not [r for r in await db.get_delegation_thread("d1") if r.get("role") == "behaviour"]


def test_the_delegation_behaviours_route_answers(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        r = client.get("/api/delegations/nobody/behaviours")
    assert r.status_code == 200 and r.json() == []
