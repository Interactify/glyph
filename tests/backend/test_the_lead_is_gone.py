"""The project lead is replaced by the coordinator (spec 2026-10-02 §5): no module, no settings the
person has to keep up, and an old client that still sends them is not refused."""
import importlib

import pytest
from fastapi.testclient import TestClient

from glyph import config, server


def test_the_narrator_module_is_gone():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("glyph.agent.narrator")


def test_the_answer_only_prompt_is_gone():
    from glyph.agent import interject
    assert not hasattr(interject, "answer_prompt") and hasattr(interject, "Interjection")


def test_the_settings_no_longer_carry_a_project_lead(monkeypatch, tmp_path):
    before = dict(server.LLM_SETTINGS)
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    try:
        with TestClient(server.app) as client:
            cur = client.get("/api/settings").json()
            assert not {"narrator", "narrator_auto", "narrator_model"} & set(cur)
            old_client = {**cur, "narrator": False, "narrator_auto": False, "narrator_model": "x"}
            assert client.put("/api/settings", json=old_client).status_code == 200
            assert "narrator" not in server.LLM_SETTINGS
    finally:
        server.LLM_SETTINGS.clear()
        server.LLM_SETTINGS.update(before)


def test_nothing_in_the_engine_still_names_the_lead_or_its_lever():
    import inspect
    from glyph.agent import engine
    src = inspect.getsource(engine)
    for gone in ("Narrator", "_lead_note", "_answer_the_human", "SplitBudget", "narrator_auto"):
        assert gone not in src, gone


def test_a_database_that_still_holds_the_leads_settings_loads_and_saves(monkeypatch, tmp_path):
    """People already have `llm_narrator`, `llm_narrator_auto` and `llm_narrator_model` rows in
    their settings table. Booting over them, reading settings and saving settings must all work;
    the stale rows are simply not read."""
    import asyncio
    from glyph.persistence.db import Database

    async def _seed():
        d = await Database.connect(str(tmp_path / "s.db"))
        await d.set_setting("llm_narrator", "0")
        await d.set_setting("llm_narrator_auto", "0")
        await d.set_setting("llm_narrator_model", "qwen3.8:27b-mlx")
        await d.close()

    asyncio.run(_seed())
    before = dict(server.LLM_SETTINGS)
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    try:
        with TestClient(server.app) as client:
            assert not {"narrator", "narrator_auto", "narrator_model"} & set(server.LLM_SETTINGS)
            cur = client.get("/api/settings")
            assert cur.status_code == 200
            assert not {"narrator", "narrator_auto", "narrator_model"} & set(cur.json())
            assert client.put("/api/settings", json=cur.json()).status_code == 200
        with TestClient(server.app) as client:            # and a restart over the same rows
            assert client.get("/api/settings").status_code == 200
            assert "narrator" not in server.LLM_SETTINGS
    finally:
        server.LLM_SETTINGS.clear()
        server.LLM_SETTINGS.update(before)
