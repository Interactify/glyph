# tests/backend/test_onboarding.py — TDD for /api/detect-providers + /api/model-status
import pytest
from fastapi.testclient import TestClient
from glyph import config, server


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "o.db"))
    return TestClient(server.app)


# ---------------------------------------------------------------------------
# /api/detect-providers
# ---------------------------------------------------------------------------

def test_detect_providers_shape(monkeypatch, tmp_path):
    """Returns one entry per non-custom preset, with correct fields."""
    async def fake_list_models(base_url: str, api_key: str = ""):
        return ["model-a", "model-b"] if "11434" in base_url else None

    monkeypatch.setattr(server, "_list_models", fake_list_models)

    with _client(monkeypatch, tmp_path) as client:
        r = client.get("/api/detect-providers")
        assert r.status_code == 200
        data = r.json()
        providers = data["providers"]

    # Must not include the "custom" preset
    ids = [p["id"] for p in providers]
    assert "custom" not in ids

    # Must include all non-custom presets
    non_custom = [p for p in server.PROVIDER_PRESETS if p["id"] != "custom"]
    assert len(providers) == len(non_custom)
    for preset in non_custom:
        assert preset["id"] in ids


def test_detect_providers_reachable_and_models(monkeypatch, tmp_path):
    """Reachable=True providers include models; unreachable ones have empty models list."""
    async def fake_list_models(base_url: str, api_key: str = ""):
        if "11434" in base_url:
            return ["qwen3", "llama3"]
        if "1234" in base_url:
            return ["mistral"]
        return None  # vllm unreachable

    monkeypatch.setattr(server, "_list_models", fake_list_models)

    with _client(monkeypatch, tmp_path) as client:
        providers = client.get("/api/detect-providers").json()["providers"]

    by_id = {p["id"]: p for p in providers}

    assert by_id["ollama"]["reachable"] is True
    assert set(by_id["ollama"]["models"]) == {"qwen3", "llama3"}

    assert by_id["lmstudio"]["reachable"] is True
    assert by_id["lmstudio"]["models"] == ["mistral"]

    assert by_id["vllm"]["reachable"] is False
    assert by_id["vllm"]["models"] == []


def test_detect_providers_never_raises(monkeypatch, tmp_path):
    """Even if _list_models itself throws, detect-providers must return 200."""
    async def exploding_list_models(base_url: str, api_key: str = ""):
        raise RuntimeError("network exploded")

    monkeypatch.setattr(server, "_list_models", exploding_list_models)

    with _client(monkeypatch, tmp_path) as client:
        r = client.get("/api/detect-providers")
        assert r.status_code == 200
        providers = r.json()["providers"]
        # All unreachable, none raise
        assert all(p["reachable"] is False for p in providers)
        assert all(p["models"] == [] for p in providers)


# ---------------------------------------------------------------------------
# /api/model-status
# ---------------------------------------------------------------------------

def test_model_status_no_model(monkeypatch, tmp_path):
    """When base_url or model is empty, returns no_model."""
    monkeypatch.setitem(server.LLM_SETTINGS, "base_url", "")
    monkeypatch.setitem(server.LLM_SETTINGS, "model", "")

    with _client(monkeypatch, tmp_path) as client:
        r = client.get("/api/model-status").json()
        assert r["ready"] is False
        assert r["reason"] == "no_model"


def test_model_status_no_model_missing_model_only(monkeypatch, tmp_path):
    """Model set but base_url empty → no_model."""
    monkeypatch.setitem(server.LLM_SETTINGS, "base_url", "")
    monkeypatch.setitem(server.LLM_SETTINGS, "model", "qwen3")

    with _client(monkeypatch, tmp_path) as client:
        r = client.get("/api/model-status").json()
        assert r["reason"] == "no_model"
        assert r["ready"] is False


def test_model_status_ok(monkeypatch, tmp_path):
    """Model is set and appears in the provider list → ok."""
    monkeypatch.setitem(server.LLM_SETTINGS, "base_url", "http://localhost:11434/v1")
    monkeypatch.setitem(server.LLM_SETTINGS, "model", "qwen3")

    async def fake_list_models(base_url: str, api_key: str = ""):
        return ["qwen3", "llama3"]

    monkeypatch.setattr(server, "_list_models", fake_list_models)

    with _client(monkeypatch, tmp_path) as client:
        r = client.get("/api/model-status").json()
        assert r["ready"] is True
        assert r["reason"] == "ok"
        assert r["model"] == "qwen3"
        assert r["base_url"] == "http://localhost:11434/v1"


def test_model_status_unreachable_provider(monkeypatch, tmp_path):
    """Provider unreachable → unreachable (not no_model)."""
    monkeypatch.setitem(server.LLM_SETTINGS, "base_url", "http://localhost:11434/v1")
    monkeypatch.setitem(server.LLM_SETTINGS, "model", "qwen3")

    async def fake_list_models(base_url: str, api_key: str = ""):
        return None

    monkeypatch.setattr(server, "_list_models", fake_list_models)

    with _client(monkeypatch, tmp_path) as client:
        r = client.get("/api/model-status").json()
        assert r["ready"] is False
        assert r["reason"] == "unreachable"


def test_model_status_not_listed_but_generates(monkeypatch, tmp_path):
    """Reachable, model not enumerated (e.g. DS4 alias), but a probe completion
    succeeds → ready. This is the DS4 case: /v1/models doesn't list the alias id."""
    monkeypatch.setitem(server.LLM_SETTINGS, "base_url", "http://127.0.0.1:8000/v1")
    monkeypatch.setitem(server.LLM_SETTINGS, "model", "deepseek-v4-flash")

    async def fake_list_models(base_url: str, api_key: str = ""):
        return ["some-other-id"]  # reachable, but our model isn't listed

    async def fake_probe(base_url: str, model: str, api_key: str = ""):
        return True

    monkeypatch.setattr(server, "_list_models", fake_list_models)
    monkeypatch.setattr(server, "_probe_completion", fake_probe)

    with _client(monkeypatch, tmp_path) as client:
        r = client.get("/api/model-status").json()
        assert r["ready"] is True
        assert r["reason"] == "ok"


def test_model_status_not_listed_and_cannot_generate(monkeypatch, tmp_path):
    """Reachable, model not listed, and a probe completion fails → model_error
    (a genuinely wrong model name is still caught)."""
    monkeypatch.setitem(server.LLM_SETTINGS, "base_url", "http://localhost:11434/v1")
    monkeypatch.setitem(server.LLM_SETTINGS, "model", "typo-model")

    async def fake_list_models(base_url: str, api_key: str = ""):
        return ["qwen3", "llama3"]

    async def fake_probe(base_url: str, model: str, api_key: str = ""):
        return False

    monkeypatch.setattr(server, "_list_models", fake_list_models)
    monkeypatch.setattr(server, "_probe_completion", fake_probe)

    with _client(monkeypatch, tmp_path) as client:
        r = client.get("/api/model-status").json()
        assert r["ready"] is False
        assert r["reason"] == "model_error"


# ---------------------------------------------------------------------------
# /api/models unchanged (behavior: returns ok+models or ok:False+error)
# ---------------------------------------------------------------------------

def test_api_models_still_works_on_success(monkeypatch, tmp_path):
    """The original /api/models endpoint returns ok+models when provider responds."""
    import types

    class FakeModel:
        def __init__(self, id_):
            self.id = id_

    class FakeResult:
        data = [FakeModel("model-x"), FakeModel("model-y")]

    class FakeModels:
        async def list(self):
            return FakeResult()

    class FakeClient:
        models = FakeModels()

    def fake_async_openai(base_url, api_key, **kwargs):
        return FakeClient()

    import openai
    monkeypatch.setattr(openai, "AsyncOpenAI", fake_async_openai)

    with _client(monkeypatch, tmp_path) as client:
        r = client.get("/api/models", params={"base_url": "http://localhost:11434/v1"})
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is True
        assert "model-x" in data["models"]


def test_api_models_still_works_on_failure(monkeypatch, tmp_path):
    """The original /api/models endpoint returns ok:False+error when provider fails."""
    import openai

    class BrokenClient:
        class models:
            @staticmethod
            async def list():
                raise ConnectionError("refused")

    monkeypatch.setattr(openai, "AsyncOpenAI", lambda base_url, api_key: BrokenClient())

    with _client(monkeypatch, tmp_path) as client:
        r = client.get("/api/models", params={"base_url": "http://localhost:11434/v1"})
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is False
        assert "error" in data
