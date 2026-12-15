"""Compaction and the behaviour bundle follow the model's tier — its listed window — whether the
conversation chose the model or it follows Settings. Fakes only."""
from __future__ import annotations

import pytest

import glyph.agent.engine as engine_mod
from glyph.agent.behaviours import bundle_for
from glyph.agent.run_models import large_tier
from tests.backend.test_session_model_engine import (  # noqa: F401  (_listing: the autouse fake model listing)
    CHOSEN, SETTINGS, ScriptedLLM, _engine, _listing, _run)
from glyph.agent.llm import AssistantTurn


def test_a_small_model_compacts():
    assert large_tier(32_768) is False
    assert bundle_for(large_tier(32_768)) == "small"


def test_a_large_model_skips_compaction():
    assert large_tier(262_144) is True
    assert large_tier(200_000) is True
    assert large_tier(199_999) is False
    assert bundle_for(large_tier(262_144)) == "large"


@pytest.mark.parametrize("chosen,window,compacts", [
    (True, 32_768, True), (True, 262_144, False),
    (False, 32_768, True), (False, 262_144, False)])
async def test_the_run_compacts_by_the_rule(db, tmp_path, monkeypatch, _listing, chosen, window,
                                            compacts):
    _listing["context"] = window      # a model is judged by the window its server lists
    _listing["ids"].append("settings-main")
    calls = []

    async def fake_compress(*a, **k):
        calls.append(1)
    monkeypatch.setattr(engine_mod, "compress_session", fake_compress)
    monkeypatch.setattr(engine_mod, "needs_compression", lambda used, limit, **k: True)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    if chosen:
        await db.set_session_model("s1", CHOSEN)

    async def resolver(model):
        return window
    eng = _engine(db, tmp_path, ScriptedLLM([AssistantTurn(content="ok", tool_calls=[])]), [],
                  context_resolver=resolver)
    await _run(eng)
    assert bool(calls) is compacts


@pytest.mark.parametrize("listed,probed,compacts", [
    (850_000, 32_768, False),   # the probe fell back to a default: the listed window stands
    (None, 262_144, True)])     # nothing listed: small from the first line, and it stays small
async def test_a_chosen_models_tier_is_fixed_for_the_whole_run(db, tmp_path, monkeypatch, _listing,
                                                               listed, probed, compacts):
    # 2026-10-09 review: the tier was re-derived after the context probe, so the phase instruction and
    # the top-level tools (decided on the first line) and compaction/sub-agents (decided later) could
    # disagree inside one run.
    _listing["context"] = listed
    calls = []

    async def fake_compress(*a, **k):
        calls.append(1)
    monkeypatch.setattr(engine_mod, "compress_session", fake_compress)
    monkeypatch.setattr(engine_mod, "needs_compression", lambda used, limit, **k: True)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_model("s1", CHOSEN)

    async def resolver(model):
        return probed
    eng = _engine(db, tmp_path, ScriptedLLM([AssistantTurn(content="ok", tool_calls=[])]), [],
                  context_resolver=resolver)
    await _run(eng)
    assert bool(calls) is compacts
