async def test_saving_settings_warns_when_the_model_is_not_on_this_provider(tmp_path, monkeypatch):
    """The warning exists for exactly one situation: model names do not carry between providers —
    Ollama says `qwen3.8:27b-mlx`, another server says `unsloth/Qwen3.8-Flash-Next-GGUF`. Without
    it the run dies on a raw provider error naming no role, or worse, hangs.

    It was written and then never ran, because it sat inside a since-removed documents route. A
    user saved a model his server did not offer, repeatedly, and was told nothing."""
    from glyph import server as srv
    from glyph.persistence.db import Database

    srv.app.state.db = await Database.connect(str(tmp_path / "s.db"))

    async def fake_models(base_url, api_key):
        return ["unsloth/Qwen3.8-Flash-Next-GGUF"]
    monkeypatch.setattr(srv, "_list_models", fake_models)

    body = srv.SettingsBody(base_url="http://x/v1", model="qwen3.8:27b-mlx", api_key="k")
    res = await srv.put_settings(body)
    assert res["ok"] is True
    warned = " ".join(res.get("warnings") or [])
    assert "qwen3.8:27b-mlx" in warned, "it must name the model that is wrong"
    assert "unsloth/Qwen3.8-Flash-Next-GGUF" in warned, "and say what the provider does offer"

    ok = srv.SettingsBody(base_url="http://x/v1", model="unsloth/Qwen3.8-Flash-Next-GGUF", api_key="k")
    assert (await srv.put_settings(ok)).get("warnings") == []


async def test_one_model_for_everything_does_not_warn_about_role_fields_it_does_not_use(tmp_path, monkeypatch):
    """With "Use one model for everything" on, Settings greys the role fields out and every role
    runs the main model. A name left in one of them from an earlier provider is not used — but the
    save still said "Not available on this provider" beside the model just picked from the list."""
    from glyph import server as srv
    from glyph.persistence.db import Database

    srv.app.state.db = await Database.connect(str(tmp_path / "s.db"))

    async def fake_models(base_url, api_key):
        return ["Qwen3.8-Flash-Next-oQ4e-mtp"]
    monkeypatch.setattr(srv, "_list_models", fake_models)

    stale_roles = dict(utility_model="qwen3.5-2b-mlx", execution_model="qwen3.6-27b-mtp@q4_k_s",
                       escalation_model="unsloth/Qwen3.8-Flash-Next-GGUF")
    one = srv.SettingsBody(base_url="http://x/v1", model="Qwen3.8-Flash-Next-oQ4e-mtp", api_key="k",
                           single_model=True, **stale_roles)
    assert (await srv.put_settings(one)).get("warnings") == []

    per_role = srv.SettingsBody(base_url="http://x/v1", model="Qwen3.8-Flash-Next-oQ4e-mtp", api_key="k",
                                single_model=False, **stale_roles)
    warned = " ".join((await srv.put_settings(per_role)).get("warnings") or [])
    assert "Utility model (qwen3.5-2b-mlx)" in warned and "Execution model" in warned
    assert "Main model" not in warned

    wrong_main = srv.SettingsBody(base_url="http://x/v1", model="qwen-old", api_key="k", single_model=True)
    assert "Main model (qwen-old)" in " ".join((await srv.put_settings(wrong_main)).get("warnings") or [])
    await srv.app.state.db.close()


async def test_the_model_list_takes_the_key_in_the_body_and_gives_up_on_a_silent_provider(monkeypatch):
    """Settings asks for the list on every start and open. A key in the query string lands in the
    access log each time, and a provider that never answers held each request for half an hour."""
    import asyncio
    from fastapi.testclient import TestClient
    from glyph import server as srv

    seen = {}

    class SilentModels:
        async def list(self):
            await asyncio.sleep(3600)

    class FakeClient:
        def __init__(self, base_url, api_key, max_retries=2):
            seen.update(base_url=base_url, api_key=api_key, max_retries=max_retries)
            self.models = SilentModels()

    import openai
    monkeypatch.setattr(openai, "AsyncOpenAI", FakeClient)
    real_wait_for = asyncio.wait_for
    monkeypatch.setattr(srv.asyncio, "wait_for", lambda aw, timeout: real_wait_for(aw, 0.05))
    client = TestClient(srv.app)
    r = client.post("/api/models", json={"base_url": "http://x/v1", "api_key": "sekret"}).json()
    assert r["ok"] is False and "did not answer" in r["error"]
    assert seen == {"base_url": "http://x/v1", "api_key": "sekret", "max_retries": 0}
