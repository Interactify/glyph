"""`GET /api/model-servers/load`: how many model calls each configured server is serving now, and
how many wait for one of its slots (plan CLI B3, Task 1).

The count is the one in-flight record there is — agent/llm.py's `_llm_calls`, which the web's
model-call rail already reads — with each call now naming the server whose limiter it waits on
(`LLMClient.complete`: `limiter_for(self.server or default_server())`). No model server is
contacted: the completion itself is replaced by a coroutine that waits on an Event.
"""
from __future__ import annotations

import asyncio
import copy

import pytest

import glyph.agent.llm as _llm
from glyph import model_servers as ms
from glyph.agent.llm import OllamaClient
from glyph.model_servers import ModelServer
from tests.backend.route_listing import app_routes


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    from glyph import server
    monkeypatch.setattr(ms, "_limiters", {})
    monkeypatch.setattr(_llm, "_llm_calls", {})
    saved = copy.deepcopy(server.LLM_SETTINGS)
    server.LLM_SETTINGS.update(
        base_url="http://sparks:8000/v1", api_key="k-sparks", model="glm",
        model_servers=[
            {"id": "sparks", "name": "Sparks", "base_url": "http://sparks:8000/v1",
             "api_key": "k-sparks", "parallel": 4},
            {"id": "mac", "name": "Mac", "base_url": "http://mac:1234/v1", "api_key": "k-mac",
             "parallel": 1}])
    yield
    server.LLM_SETTINGS.clear()
    server.LLM_SETTINGS.update(saved)


MAC = ModelServer("mac", "Mac", "http://mac:1234/v1", "k-mac", 1)


def _held(monkeypatch) -> asyncio.Event:
    """Every completion waits for the returned Event: nothing ever reaches a model server."""
    release = asyncio.Event()

    async def locked(self, *a, **k):
        await release.wait()
        return _llm.AssistantTurn(content="ok", tool_calls=[], usage={})
    monkeypatch.setattr(OllamaClient, "_complete_locked", locked)
    return release


def _client(server) -> OllamaClient:
    return OllamaClient("m", base_url="http://127.0.0.1:1/v1", api_key="k", server=server)


async def _load() -> dict:
    from glyph import server
    return {s["id"]: s for s in (await server.model_servers_load())["servers"]}


async def _until(cond, timeout=2.0):
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.005)


async def test_a_call_counts_on_the_server_whose_slot_it_holds(monkeypatch):
    release = _held(monkeypatch)
    msgs = [{"role": "user", "content": "hi"}]
    calls = [asyncio.create_task(_client(MAC).complete(msgs, [])) for _ in range(2)]
    await _until(lambda: len(_llm._llm_calls) == 2
                 and {c["state"] for c in _llm._llm_calls.values()} == {"queued", "running"})
    load = await _load()
    assert (load["mac"]["running"], load["mac"]["queued"]) == (1, 1)
    assert (load["sparks"]["running"], load["sparks"]["queued"]) == (0, 0)
    release.set()
    await asyncio.gather(*calls)
    load = await _load()
    assert all((s["running"], s["queued"]) == (0, 0) for s in load.values())


async def test_a_client_with_no_server_counts_on_the_primary(monkeypatch):
    release = _held(monkeypatch)
    call = asyncio.create_task(_client(None).complete([{"role": "user", "content": "hi"}], []))
    await _until(lambda: any(c["state"] == "running" for c in _llm._llm_calls.values()))
    load = await _load()
    assert load["sparks"]["running"] == 1 and load["mac"]["running"] == 0
    release.set()
    await call


def test_the_llm_queue_snapshot_names_the_server():
    sent: list[dict] = []
    _llm.set_llm_broadcast(sent.append)
    try:
        _llm._llm_set("a", "qwen-2b", "queued", "mac")
        _llm._llm_set("b", "glm", "running", "sparks")
        snap = _llm.llm_queue_snapshot()
        # the existing fields, in their order, running first — then the server
        assert [list(c) for c in snap] == [["id", "model", "state", "since", "elapsed_ms", "server"]] * 2
        assert [(c["state"], c["server"]) for c in snap] == [("running", "sparks"), ("queued", "mac")]
        assert sent[-1]["type"] == "llm_queue"
        assert [c["server"] for c in sent[-1]["calls"]] == ["sparks", "mac"]
    finally:
        _llm.set_llm_broadcast(None)
        _llm._llm_clear("a")
        _llm._llm_clear("b")


async def test_load_lists_every_configured_server_with_live_parallel():
    from glyph import server
    server.LLM_SETTINGS["model_servers"][1]["parallel"] = 3        # changed in Settings just now
    _llm._llm_set("x", "m", "running", "gone")                     # a server no longer configured
    try:
        out = await server.model_servers_load()
    finally:
        _llm._llm_clear("x")
    # No call has finished on either, so neither has a writing speed: null, never a guessed 0.
    none = {"tok_s": None, "ttft_ms": None, "model": None, "samples": 0, "at": None,
            "streams": None, "total_tok_s": None}
    assert out == {"servers": [
        {"id": "sparks", "name": "Sparks", "parallel": 4, "running": 0, "queued": 0, **none},
        {"id": "mac", "name": "Mac", "parallel": 3, "running": 0, "queued": 0, **none}]}


async def test_load_carries_each_servers_measured_writing_speed():
    """The rolling writing speed (agent/llm.py `record_speed`) of the calls that finished on each
    server — only on the server it was measured on."""
    _llm.record_speed("mac", "qwen-2b", 40.0, 1200)
    _llm.record_speed("mac", "qwen-2b", 50.0, 1800)
    load = await _load()
    assert (load["mac"]["tok_s"], load["mac"]["ttft_ms"]) == (45.0, 1500)
    assert (load["mac"]["model"], load["mac"]["samples"]) == ("qwen-2b", 2)
    assert (load["sparks"]["tok_s"], load["sparks"]["samples"]) == (None, 0)
    # one stream at a time, and no writing stretch recorded: no total is claimed
    assert (load["mac"]["streams"], load["mac"]["total_tok_s"]) == (1, None)


def test_the_route_is_registered_and_does_no_io(monkeypatch):
    from glyph import server

    async def never(*a, **k):
        raise AssertionError("the load route asked a model server")
    monkeypatch.setattr(ms, "fetch_models", never)
    paths = {(m, r.path) for r in app_routes(server.app) for m in r.methods}
    assert ("GET", "/api/model-servers/load") in paths
    assert asyncio.run(server.model_servers_load())["servers"][0]["id"] == "sparks"


def test_a_call_made_inside_a_run_reports_the_session_it_belongs_to():
    """The conversation shows 'waiting — a video is rendering' for ITS OWN session's held call, so
    the registry must say whose call it is; one made outside a run carries no session at all."""
    from glyph.media import gate
    token = gate.run_session.set("s-42")
    try:
        _llm._llm_set("in", "qwen", "waiting_media", "chip")
    finally:
        gate.run_session.reset(token)
    _llm._llm_set("out", "qwen", "queued", "chip")
    try:
        by_id = {c["id"]: c for c in _llm.llm_queue_snapshot()}
        assert by_id["in"]["session"] == "s-42"
        assert "session" not in by_id["out"]
    finally:
        _llm._llm_clear("in")
        _llm._llm_clear("out")
