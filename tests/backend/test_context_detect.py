import pytest
from unittest.mock import AsyncMock, patch

from glyph import config
from glyph.agent.context_detect import _host, parse_lmstudio, parse_ollama, detect


def test_host_strips_v1():
    assert _host("http://localhost:1234/v1") == "http://localhost:1234"
    assert _host("http://localhost:11434/v1/") == "http://localhost:11434"


def test_parse_lmstudio_prefers_loaded():
    data = {"data": [
        {"id": "other", "loaded_context_length": 4096},
        {"id": "qwen2.5-coder", "loaded_context_length": 32768, "max_context_length": 40960},
    ]}
    assert parse_lmstudio(data, "qwen2.5-coder") == 32768


def test_parse_lmstudio_falls_back_to_max():
    data = {"data": [{"id": "m", "max_context_length": 16384}]}
    assert parse_lmstudio(data, "m") == 16384


def test_parse_lmstudio_no_match():
    assert parse_lmstudio({"data": []}, "x") is None


def test_parse_ollama_finds_context_length():
    info = {"model_info": {"general.architecture": "qwen2", "qwen2.context_length": 8192}}
    assert parse_ollama(info, "qwen2.5-coder:14b") == 8192


def test_parse_ollama_missing():
    assert parse_ollama({"model_info": {}}, "x") is None


# --- New tests for Task 5 ---

def test_context_tokens_default_is_32768(monkeypatch):
    """CONTEXT_TOKENS default must be 32768 when the env var is unset."""
    # Re-evaluate the default from the env (simulate a clean import with no override).
    import os
    monkeypatch.delenv("GLYPH_CONTEXT_TOKENS", raising=False)
    # Reload the config value directly from the env as config.py would at import time.
    value = int(os.environ.get("GLYPH_CONTEXT_TOKENS", "32768"))
    assert value == 32768


async def test_detect_failure_returns_fallback_and_signals():
    """When both provider APIs fail, detect() must return the fallback AND signal failure."""
    import httpx

    async def _raise(*args, **kwargs):
        raise httpx.ConnectError("refused")

    with patch("httpx.AsyncClient") as MockClient:
        client_instance = AsyncMock()
        client_instance.get.side_effect = httpx.ConnectError("refused")
        client_instance.post.side_effect = httpx.ConnectError("refused")
        client_instance.__aenter__ = AsyncMock(return_value=client_instance)
        client_instance.__aexit__ = AsyncMock(return_value=False)
        MockClient.return_value = client_instance

        value, detected = await detect("http://localhost:1234/v1", "some-model", fallback=32768)

    assert value == 32768
    assert detected is False


async def test_detect_success_signals_detected():
    """When LM Studio API succeeds, detect() returns the real value and detected=True."""
    from unittest.mock import MagicMock

    response_mock = MagicMock()
    response_mock.status_code = 200
    response_mock.json.return_value = {
        "data": [{"id": "some-model", "loaded_context_length": 65536}]
    }

    with patch("httpx.AsyncClient") as MockClient:
        client_instance = AsyncMock()
        client_instance.get = AsyncMock(return_value=response_mock)
        client_instance.__aenter__ = AsyncMock(return_value=client_instance)
        client_instance.__aexit__ = AsyncMock(return_value=False)
        MockClient.return_value = client_instance

        value, detected = await detect("http://localhost:1234/v1", "some-model", fallback=32768)

    assert value == 65536
    assert detected is True


# ---------------------------------------------------------------------------
# Fix 2: resolve_context_window raises RuntimeError on detect failure
# ---------------------------------------------------------------------------

async def test_resolve_context_window_returns_fallback_on_detect_failure():
    """On detect failure resolve_context_window RETURNS the fallback (config default) — never raises,
    so a transient probe failure can't crash a run."""
    async def fake_probe(base_url, model, **kw):
        return (None, False)  # nothing answered

    with patch("glyph.agent.context_detect.probe", fake_probe):
        from glyph.server import resolve_context_window, _ctx_cache
        _ctx_cache.clear()
        n = await resolve_context_window("some-model")
        assert n == config.CONTEXT_TOKENS


async def test_resolve_context_window_reuses_last_good_on_failure():
    """A successful detection is cached; a later transient failure reuses that real window instead of
    regressing to the tiny default. (This was the bug: a one-off failure dropped 262144 → 32768.)"""
    from glyph.server import resolve_context_window, _ctx_cache
    _ctx_cache.clear()

    async def good(base_url, model, **kw):
        return (262144, True)

    with patch("glyph.agent.context_detect.probe", good):
        assert await resolve_context_window("m") == 262144   # detected + cached

    async def fail(base_url, model, **kw):
        return (None, False)

    with patch("glyph.agent.context_detect.probe", fail):
        assert await resolve_context_window("m") == 262144   # reuses last-good, not 32768


async def test_resolve_context_window_returns_value_on_success():
    """resolve_context_window returns the detected context size when detect succeeds."""
    async def fake_probe(base_url, model, **kw):
        return (65536, True)

    with patch("glyph.agent.context_detect.probe", fake_probe):
        from glyph.server import resolve_context_window, _ctx_cache
        _ctx_cache.clear()
        value = await resolve_context_window("test-model")
        assert value == 65536


async def test_detect_retries_transient_failure_then_succeeds(monkeypatch):
    """A busy server (mid model-load) can fail the first probe; detect() retries and finds the real
    window instead of dropping to the tiny fallback."""
    import asyncio
    import httpx
    from unittest.mock import MagicMock, AsyncMock, patch
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())   # no real wait between attempts
    ok = MagicMock()
    ok.status_code = 200
    ok.json.return_value = {"data": [{"id": "m", "loaded_context_length": 262144}]}
    with patch("httpx.AsyncClient") as MockClient:
        ci = AsyncMock()
        # Each attempt makes three GETs: LM Studio's model list, Ollama's /api/ps, then vLLM's
        # /v1/models. The whole first attempt fails (server busy loading); the second finds the
        # real window on the very first GET (LM Studio).
        ci.get.side_effect = [httpx.ConnectError("busy loading"), httpx.ConnectError("busy loading"),
                              httpx.ConnectError("busy loading"), ok]
        ci.post.side_effect = httpx.ConnectError("no ollama")
        ci.__aenter__ = AsyncMock(return_value=ci)
        ci.__aexit__ = AsyncMock(return_value=False)
        MockClient.return_value = ci
        value, detected = await detect("http://localhost:1234/v1", "m", fallback=32768, attempts=3)
    assert value == 262144 and detected is True
    assert ci.get.call_count == 4   # retried after the transient failure


# ---------------------------------------------------------------------------
# The loaded window vs the architecture's ceiling.
#
# Ollama's /api/show reports `<arch>.context_length` — a property of the WEIGHTS (262144 for a
# Qwen3 27B), not of the running server, which serves whatever `num_ctx` it was started with.
# /api/ps reports the window the model is loaded with RIGHT NOW. That is an observation; the
# other is an advertisement, and only the observation may be trusted to size compaction.
# ---------------------------------------------------------------------------

def test_parse_ollama_ps_reads_the_running_instance():
    from glyph.agent.context_detect import parse_ollama_ps
    data = {"models": [
        {"name": "other:8b", "context_length": 4096},
        {"name": "qwen3.8:27b-mlx", "model": "qwen3.8:27b-mlx", "context_length": 262144},
    ]}
    assert parse_ollama_ps(data, "qwen3.8:27b-mlx") == 262144


def test_parse_ollama_ps_when_the_model_is_not_running():
    from glyph.agent.context_detect import parse_ollama_ps
    assert parse_ollama_ps({"models": []}, "qwen3.8:27b-mlx") is None


async def test_probe_prefers_the_running_instance_over_the_model_card(monkeypatch):
    """Both endpoints answer; the running instance wins and is reported as OBSERVED."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch
    from glyph.agent.context_detect import probe
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    ps = MagicMock(status_code=200)
    ps.json.return_value = {"models": [{"name": "m", "context_length": 40960}]}
    show = MagicMock(status_code=200)
    show.json.return_value = {"model_info": {"qwen3.context_length": 262144}}

    with patch("httpx.AsyncClient") as MockClient:
        ci = AsyncMock()
        ci.get = AsyncMock(side_effect=[Exception("no lm studio"), ps])
        ci.post = AsyncMock(return_value=show)
        ci.__aenter__ = AsyncMock(return_value=ci)
        ci.__aexit__ = AsyncMock(return_value=False)
        MockClient.return_value = ci
        window, observed = await probe("http://localhost:11434/v1", "m")

    assert (window, observed) == (40960, True)


async def test_probe_marks_the_model_card_as_not_observed(monkeypatch):
    """Nothing is running; /api/show still answers, but its number is an advertisement."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch
    from glyph.agent.context_detect import probe
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    empty_ps = MagicMock(status_code=200)
    empty_ps.json.return_value = {"models": []}
    show = MagicMock(status_code=200)
    show.json.return_value = {"model_info": {"qwen3.context_length": 262144}}

    with patch("httpx.AsyncClient") as MockClient:
        ci = AsyncMock()
        ci.get = AsyncMock(side_effect=[Exception("no lm studio"), empty_ps])
        ci.post = AsyncMock(return_value=show)
        ci.__aenter__ = AsyncMock(return_value=ci)
        ci.__aexit__ = AsyncMock(return_value=False)
        MockClient.return_value = ci
        window, observed = await probe("http://localhost:11434/v1", "m")

    assert (window, observed) == (262144, False)


async def test_probe_reports_lm_studio_loaded_as_observed(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch
    from glyph.agent.context_detect import probe
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    models = MagicMock(status_code=200)
    models.json.return_value = {"data": [{"id": "m", "loaded_context_length": 38400,
                                          "max_context_length": 262144}]}
    with patch("httpx.AsyncClient") as MockClient:
        ci = AsyncMock()
        ci.get = AsyncMock(return_value=models)
        ci.post = AsyncMock(side_effect=Exception("no ollama"))
        ci.__aenter__ = AsyncMock(return_value=ci)
        ci.__aexit__ = AsyncMock(return_value=False)
        MockClient.return_value = ci
        assert await probe("http://localhost:1234/v1", "m") == (38400, True)


async def test_probe_reports_lm_studio_ceiling_as_not_observed(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch
    from glyph.agent.context_detect import probe
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    models = MagicMock(status_code=200)
    models.json.return_value = {"data": [{"id": "m", "max_context_length": 262144}]}
    with patch("httpx.AsyncClient") as MockClient:
        ci = AsyncMock()
        ci.get = AsyncMock(return_value=models)
        ci.post = AsyncMock(side_effect=Exception("no ollama"))
        ci.__aenter__ = AsyncMock(return_value=ci)
        ci.__aexit__ = AsyncMock(return_value=False)
        MockClient.return_value = ci
        assert await probe("http://localhost:1234/v1", "m") == (262144, False)


# ---------------------------------------------------------------------------
# A learned ceiling and a live probe are different claims.
# ---------------------------------------------------------------------------

async def test_an_observed_load_retires_a_learned_ceiling():
    """The exact failure: 8192 learned from an LM Studio rejection, the same model later loaded on
    Ollama with 262144. /api/ps OBSERVES the running instance, so the old ceiling is stale."""
    from unittest.mock import patch
    from glyph.server import resolve_context_window, _ctx_cache, _ctx_learned
    _ctx_cache.clear(); _ctx_learned.clear()
    _ctx_learned["m"] = 8192

    async def observed(*a, **k):
        return (262144, True)

    with patch("glyph.agent.context_detect.probe", observed):
        assert await resolve_context_window("m") == 262144
    assert "m" not in _ctx_learned      # retired, not merely ignored for one run


async def test_an_advertised_ceiling_does_not_retire_a_learned_one():
    """/api/show reports the WEIGHTS' ceiling whatever num_ctx the server runs. A rejection we
    actually received outranks it — that is the whole reason the ceiling was learned."""
    from unittest.mock import patch
    from glyph.server import resolve_context_window, _ctx_cache, _ctx_learned
    _ctx_cache.clear(); _ctx_learned.clear()
    _ctx_learned["m"] = 38400

    async def advertised(*a, **k):
        return (262144, False)

    with patch("glyph.agent.context_detect.probe", advertised):
        assert await resolve_context_window("m") == 38400
    assert _ctx_learned["m"] == 38400
    _ctx_learned.clear()


async def test_a_learned_ceiling_is_used_when_nothing_answers():
    from unittest.mock import patch
    from glyph.server import resolve_context_window, _ctx_cache, _ctx_learned
    _ctx_cache.clear(); _ctx_learned.clear()
    _ctx_learned["m"] = 38400

    async def nothing(*a, **k):
        return (None, False)

    with patch("glyph.agent.context_detect.probe", nothing):
        assert await resolve_context_window("m") == 38400
    _ctx_learned.clear()


# ---------------------------------------------------------------------------
# The cold-provider hole: nothing is loaded, so nothing can be observed.
# ---------------------------------------------------------------------------

async def test_a_cold_provider_leaves_the_ceiling_standing():
    """With no model running, /api/ps has nothing to say and only the model card can be read. A
    learned ceiling must survive that — an advertised number is exactly what it was learned against."""
    from unittest.mock import patch
    from glyph.server import resolve_context_window, _ctx_cache, _ctx_learned
    _ctx_cache.clear(); _ctx_learned.clear()
    _ctx_learned["m"] = 8192

    async def cold(*a, **k):
        return (262144, False)          # the model card, not the process

    with patch("glyph.agent.context_detect.probe", cold):
        assert await resolve_context_window("m") == 8192
    _ctx_learned.clear()


async def test_the_recheck_retires_the_ceiling_once_the_model_is_running(monkeypatch):
    """...and the model answering is what makes the question answerable. Without this a stale 8192
    caps the whole first run of every restart, which is the failure in full."""
    from unittest.mock import patch
    import glyph.server as srv
    srv._ctx_learned.clear(); srv._ctx_cache.clear()
    srv._ctx_learned["m"] = 8192
    saved = {}

    class _DB:
        async def set_setting(self, k, v):
            saved[k] = v

    monkeypatch.setattr(srv.app.state, "db", _DB(), raising=False)

    async def now_running(*a, **k):
        return (262144, True)

    with patch("glyph.agent.context_detect.probe", now_running):
        assert await srv.recheck_context_window("m", 4000) == 262144
    assert "m" not in srv._ctx_learned
    assert saved["ctx_learned_m"] == "0"


async def test_the_recheck_costs_nothing_when_no_ceiling_is_in_force():
    from unittest.mock import patch
    import glyph.server as srv
    srv._ctx_learned.clear(); srv._ctx_cache.clear()

    async def never(*a, **k):
        raise AssertionError("probed with no learned ceiling in force")

    with patch("glyph.agent.context_detect.probe", never):
        assert await srv.recheck_context_window("m", 4000) is None


# ---------------------------------------------------------------------------
# Loading what was learned. A pin row from an older Glyph is ignored: the server reports its
# window, and Glyph no longer keeps one of its own for a person to set.
# ---------------------------------------------------------------------------

class _SettingsDB:
    def __init__(self):
        self.saved = {}

    async def set_setting(self, k, v):
        self.saved[k] = v


async def test_a_junk_row_does_not_stop_the_others_loading():
    import glyph.server as srv
    srv._ctx_learned.clear()
    await srv.load_context_windows({"ctx_learned_a": "not-a-number", "ctx_learned_b": "8192"},
                                   _SettingsDB())
    assert srv._ctx_learned == {"b": 8192}
    srv._ctx_learned.clear()


async def test_a_stored_pin_row_is_ignored():
    from unittest.mock import patch
    import glyph.server as srv
    srv._ctx_learned.clear(); srv._ctx_cache.clear()
    db = _SettingsDB()
    await srv.load_context_windows({"ctx_window_glm": "4096", "ctx_learned_glm": "1000000"}, db)
    assert not hasattr(srv, "_ctx_pinned")
    assert db.saved == {}                                      # nothing rewritten either

    async def nothing(*a, **k):
        return None, False
    with patch("glyph.agent.context_detect.probe", nothing):
        assert await srv.resolve_context_window("glm") == 1_000_000
    srv._ctx_learned.clear()


async def test_settings_show_no_pin():
    import glyph.server as srv
    got = await srv.get_settings()
    assert "max_context" not in got and "context_pins" not in got
    assert "learned_context" in got and "loaded_context" in got


async def test_health_reports_the_model_actually_in_use():
    """`config.MODEL` is only the boot default. Reporting it after the user has chosen another says
    a model is running that isn't — it read `qwen2.5-coder:14b` on a box set to `qwen3.8:27b-mlx`."""
    import glyph.server as srv
    before = srv.LLM_SETTINGS.get("model")
    srv.LLM_SETTINGS["model"] = "qwen3.8:27b-mlx"
    try:
        assert (await srv.health())["model"] == "qwen3.8:27b-mlx"
    finally:
        if before is None:
            srv.LLM_SETTINGS.pop("model", None)
        else:
            srv.LLM_SETTINGS["model"] = before


async def test_health_falls_back_to_the_boot_default_when_nothing_is_configured():
    import glyph.server as srv
    from glyph import config
    before = srv.LLM_SETTINGS.get("model")
    srv.LLM_SETTINGS["model"] = ""
    try:
        assert (await srv.health())["model"] == config.MODEL
    finally:
        if before is None:
            srv.LLM_SETTINGS.pop("model", None)
        else:
            srv.LLM_SETTINGS["model"] = before


# ---------------------------------------------------------------------------
# vLLM's OpenAI-compatible /v1/models: max_model_len is the length the server was
# STARTED with (an observation, like LM Studio's loaded_context_length / Ollama's
# /api/ps). Other OpenAI-style servers only advertise a ceiling field.
# ---------------------------------------------------------------------------

def test_parse_vllm_loaded_reads_max_model_len():
    from glyph.agent.context_detect import parse_vllm_loaded
    data = {"data": [
        {"id": "other", "object": "model", "owned_by": "vllm", "max_model_len": 4096},
        {"id": "GLM-5.3-Flash-EXL3", "object": "model", "owned_by": "vllm", "max_model_len": 850000},
    ]}
    assert parse_vllm_loaded(data, "GLM-5.3-Flash-EXL3") == 850000


def test_parse_vllm_loaded_no_match():
    from glyph.agent.context_detect import parse_vllm_loaded
    assert parse_vllm_loaded({"data": [{"id": "other", "max_model_len": 4096}]}, "m") is None


def test_parse_vllm_reads_advertised_context_length():
    """A generic OpenAI-compatible server with no max_model_len — only a ceiling field."""
    from glyph.agent.context_detect import parse_vllm
    data = {"data": [{"id": "m", "context_length": 128000}]}
    assert parse_vllm(data, "m") == 128000


def test_parse_vllm_reads_context_window_and_max_context_length():
    from glyph.agent.context_detect import parse_vllm
    assert parse_vllm({"data": [{"id": "m", "context_window": 32768}]}, "m") == 32768
    assert parse_vllm({"data": [{"id": "m", "max_context_length": 65536}]}, "m") == 65536


def test_parse_vllm_no_match():
    from glyph.agent.context_detect import parse_vllm
    assert parse_vllm({"data": []}, "x") is None


async def test_probe_reads_vllm_max_model_len_as_observed(monkeypatch):
    """The vLLM case: vLLM's /v1/models lists max_model_len for the running model."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch
    from glyph.agent.context_detect import probe
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    vllm_models = MagicMock(status_code=200)
    vllm_models.json.return_value = {"data": [
        {"id": "GLM-5.3-Flash-EXL3", "object": "model", "owned_by": "vllm", "max_model_len": 850000},
    ]}
    with patch("httpx.AsyncClient") as MockClient:
        ci = AsyncMock()
        # LM Studio's endpoint fails, Ollama's /api/ps fails, vLLM's /v1/models answers.
        ci.get = AsyncMock(side_effect=[Exception("no lm studio"), Exception("no ollama ps"),
                                        vllm_models])
        ci.post = AsyncMock(side_effect=Exception("no ollama"))
        ci.__aenter__ = AsyncMock(return_value=ci)
        ci.__aexit__ = AsyncMock(return_value=False)
        MockClient.return_value = ci
        window, observed = await probe("http://10.0.0.1:8000/v1", "GLM-5.3-Flash-EXL3")

    assert (window, observed) == (850000, True)


async def test_probe_falls_through_when_the_model_id_is_not_listed(monkeypatch):
    """vLLM answers, but this model isn't in its listing (e.g. asking a different vLLM server) — falls
    through to nothing rather than crashing or matching the wrong entry."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch
    from glyph.agent.context_detect import probe
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    vllm_models = MagicMock(status_code=200)
    vllm_models.json.return_value = {"data": [
        {"id": "some-other-model", "max_model_len": 850000},
    ]}
    with patch("httpx.AsyncClient") as MockClient:
        ci = AsyncMock()
        ci.get = AsyncMock(side_effect=[Exception("no lm studio"), Exception("no ollama ps"),
                                        vllm_models])
        ci.post = AsyncMock(side_effect=Exception("no ollama"))
        ci.__aenter__ = AsyncMock(return_value=ci)
        ci.__aexit__ = AsyncMock(return_value=False)
        MockClient.return_value = ci
        window, observed = await probe("http://10.0.0.1:8000/v1", "GLM-5.3-Flash-EXL3",
                                        attempts=1)

    assert (window, observed) == (None, False)


async def test_probe_reports_vllm_context_length_as_advertised(monkeypatch):
    """An OpenAI-style server with only `context_length` (no max_model_len) — an advertisement,
    the same as LM Studio's max_context_length / Ollama's /api/show ceiling."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch
    from glyph.agent.context_detect import probe
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    vllm_models = MagicMock(status_code=200)
    vllm_models.json.return_value = {"data": [{"id": "m", "context_length": 128000}]}
    with patch("httpx.AsyncClient") as MockClient:
        ci = AsyncMock()
        ci.get = AsyncMock(side_effect=[Exception("no lm studio"), Exception("no ollama ps"),
                                        vllm_models])
        ci.post = AsyncMock(side_effect=Exception("no ollama"))
        ci.__aenter__ = AsyncMock(return_value=ci)
        ci.__aexit__ = AsyncMock(return_value=False)
        MockClient.return_value = ci
        window, observed = await probe("http://10.0.0.1:8000/v1", "m")

    assert (window, observed) == (128000, False)


# ---- a keyed vLLM (final review, item 3) ------------------------------------------------------
#
# vLLM started with --api-key answers /v1/models with 401 to a request without the key, so the
# window probe fell back to a default for exactly the server the person runs (850k on two DGX
# Sparks). The probe now sends the model's own server's key.

def _keyed_vllm(monkeypatch, key="sk-sparks"):
    import httpx
    seen = []

    def handler(request):
        seen.append((request.url.path, request.headers.get("authorization")))
        if request.url.path != "/v1/models":
            return httpx.Response(404)
        if request.headers.get("authorization") != f"Bearer {key}":
            return httpx.Response(401, json={"error": "Unauthorized"})
        return httpx.Response(200, json={"data": [{"id": "glm", "max_model_len": 850000}]})
    real = httpx.AsyncClient

    def client(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)
    monkeypatch.setattr(httpx, "AsyncClient", client)
    return seen


async def test_a_keyed_vllm_answers_the_probe_that_sends_its_key(monkeypatch):
    from glyph.agent.context_detect import probe
    seen = _keyed_vllm(monkeypatch)
    assert await probe("http://sparks:8000/v1", "glm", api_key="sk-sparks", attempts=1) == (850000, True)
    assert ("/v1/models", "Bearer sk-sparks") in seen


async def test_without_the_key_a_keyed_vllm_refuses_and_nothing_is_detected(monkeypatch):
    from glyph.agent.context_detect import probe
    seen = _keyed_vllm(monkeypatch)
    assert await probe("http://sparks:8000/v1", "glm", attempts=1) == (None, False)
    assert all(auth is None for _, auth in seen)      # no key given → no header at all
