import pytest_asyncio
from fastapi.testclient import TestClient

from glyph import server
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_setting_get_set_upsert(db):
    assert await db.get_setting("llm_model") is None
    await db.set_setting("llm_model", "qwen")
    assert await db.get_setting("llm_model") == "qwen"
    await db.set_setting("llm_model", "other")  # upsert
    assert await db.get_setting("llm_model") == "other"


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    return TestClient(server.app)


def test_settings_api_roundtrip(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        initial = client.get("/api/settings").json()
        assert "base_url" in initial
        assert "model" in initial
        assert any(p["id"] == "lmstudio" for p in initial["presets"])

        client.put("/api/settings", json={
            "base_url": "http://localhost:1234/v1",
            "model": "my-model",
            "api_key": "",
            "temperature": 0.3,
            "browser_vision": True,
        })
        updated = client.get("/api/settings").json()
        assert updated["base_url"] == "http://localhost:1234/v1"
        assert updated["model"] == "my-model"
        assert updated["browser_vision"] is True


def test_execution_model_setting_roundtrips_and_syncs_config(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        client.put("/api/settings", json={
            "base_url": "http://localhost:1234/v1",
            "model": "strong-planner",
            "api_key": "",
            "temperature": 0.1,
            "execution_model": "fast-local",
        })
        updated = client.get("/api/settings").json()
        assert updated["execution_model"] == "fast-local"
        # the engine reads the execution model from config — the PUT must sync it
        assert server.config.EXECUTION_MODEL == "fast-local"


def test_role_model_settings_roundtrip(monkeypatch, tmp_path):
    """decomposition/verification/escalation model fields persist + GET + default ""."""
    with _client(monkeypatch, tmp_path) as client:
        # defaults are empty string (inherit main model)
        initial = client.get("/api/settings").json()
        assert initial["decomposition_model"] == ""
        assert initial["verification_model"] == ""
        assert initial["escalation_model"] == ""

        # set all three
        client.put("/api/settings", json={
            "base_url": "http://localhost:1234/v1",
            "model": "strong-planner",
            "api_key": "",
            "temperature": 0.1,
            "decomposition_model": "planner-model",
            "verification_model": "verifier-model",
            "escalation_model": "strong-model",
        })
        updated = client.get("/api/settings").json()
        assert updated["decomposition_model"] == "planner-model"
        assert updated["verification_model"] == "verifier-model"
        assert updated["escalation_model"] == "strong-model"


def test_resolve_models_by_category(monkeypatch):
    monkeypatch.setitem(server.LLM_SETTINGS, "model", "primary")
    monkeypatch.setitem(server.LLM_SETTINGS, "utility_model", "small")
    monkeypatch.setitem(server.LLM_SETTINGS, "categories",
                        [{"name": "kode", "model": "big-coder"}])

    assert server.resolve_models({"category": "kode"}) == ("big-coder", "small")
    assert server.resolve_models({"category": None}) == ("primary", "small")  # default
    assert server.resolve_models({"category": "unknown"}) == ("primary", "small")

    monkeypatch.setitem(server.LLM_SETTINGS, "utility_model", "")
    assert server.resolve_models({"category": "kode"}) == ("big-coder", "big-coder")

    # routing off → always the main model, ignoring the category
    monkeypatch.setitem(server.LLM_SETTINGS, "model_routing", False)
    assert server.resolve_models({"category": "kode"}) == ("primary", "primary")


def test_models_endpoint_handles_unreachable(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        r = client.get("/api/models", params={"base_url": "http://127.0.0.1:59999/v1"}).json()
        assert r["ok"] is False
        assert "error" in r


# --- Loop-guard settings tests -----------------------------------------------

def test_apply_loop_config_clamps():
    """apply_loop_config() clamps bad values and writes back to config.*."""
    from glyph import config as cfg

    orig_nudge = cfg.LOOP_NUDGE
    orig_stop = cfg.LOOP_STOP
    orig_llm = {
        "loop_nudge": server.LLM_SETTINGS.get("loop_nudge"),
        "loop_stop": server.LLM_SETTINGS.get("loop_stop"),
    }

    try:
        server.LLM_SETTINGS["loop_nudge"] = 0
        server.LLM_SETTINGS["loop_stop"] = 1  # below clamped nudge of 1
        server.apply_loop_config()

        assert cfg.LOOP_NUDGE == 1               # max(1, 0)
        assert cfg.LOOP_STOP == 1                # max(nudge=1, 1)
        assert server.LLM_SETTINGS["loop_nudge"] == 1
        assert server.LLM_SETTINGS["loop_stop"] == 1
    finally:
        cfg.LOOP_NUDGE = orig_nudge
        cfg.LOOP_STOP = orig_stop
        for k, v in orig_llm.items():
            if v is None:
                server.LLM_SETTINGS.pop(k, None)
            else:
                server.LLM_SETTINGS[k] = v


def test_loop_guard_settings_roundtrip(monkeypatch, tmp_path):
    """PUT loop-guard values → DB persisted, GET returns them, config.* updated."""
    from glyph import config as cfg
    import asyncio

    orig_nudge = cfg.LOOP_NUDGE
    orig_stop = cfg.LOOP_STOP

    try:
        with _client(monkeypatch, tmp_path) as client:
            client.put("/api/settings", json={
                "base_url": "http://localhost:1234/v1",
                "model": "test-model",
                "api_key": "",
                "reasoning_cap_tokens": 1234,      # an older client's: ignored
                "loop_nudge": 2,
                "loop_stop": 9,
            })

            updated = client.get("/api/settings").json()
            assert "reasoning_cap_tokens" not in updated
            assert updated["loop_nudge"] == 2
            assert updated["loop_stop"] == 9

            # config.* must be updated immediately (no restart)
            assert cfg.LOOP_NUDGE == 2
            assert cfg.LOOP_STOP == 9

            db = client.app.state.db
            assert asyncio.run(db.get_setting("llm_reasoning_cap_tokens")) is None
            assert asyncio.run(db.get_setting("llm_loop_nudge")) == "2"
            assert asyncio.run(db.get_setting("llm_loop_stop")) == "9"
    finally:
        cfg.LOOP_NUDGE = orig_nudge
        cfg.LOOP_STOP = orig_stop


def test_single_model_roundtrips(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        assert client.get("/api/settings").json().get("single_model") is False   # default off
        body = client.get("/api/settings").json()
        body["single_model"] = True
        assert client.put("/api/settings", json=body).json()["ok"] is True
        assert client.get("/api/settings").json()["single_model"] is True


def test_context_default_fallback_when_detection_fails(monkeypatch, tmp_path):
    import asyncio
    from glyph import server
    monkeypatch.setitem(server.LLM_SETTINGS, "base_url", "http://localhost:11434/v1")
    server._ctx_cache.clear()
    async def _fail_detect(base_url, model, fallback, **kw):
        return fallback, False
    monkeypatch.setattr("glyph.agent.context_detect.detect", _fail_detect)
    got = asyncio.run(server.resolve_context_window("qwen"))
    assert got == server.config.CONTEXT_TOKENS
