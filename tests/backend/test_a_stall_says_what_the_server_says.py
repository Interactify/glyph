"""A model that never started answering is reported with what its server says about it.

Session 98947f0d (2026-11-14) ended "it did not start answering (nothing for 300 s), and a retry did
not start answering (nothing for 300 s)". The cause was not the model. The router had been restarted
with node-b capped at 30 GB, and DeepSeek-V4.1-Flash needs 120 GB on node-b. The router kept the request
waiting and sent only SSE comments, which the SDK drops. /router/status said all of it the whole time
("stopped", capacity 28), and nothing read it. So the error blamed the model and the person looked
at compaction.

Now: after the second silent start, Glyph reads the server's /router/status and the error carries
the server's own account of the model. The read is best-effort: a server without that route keeps
the old message, and a slow or broken one never holds the error up.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

import glyph.agent.llm as _llm
from glyph.agent import server_account as sa
from glyph.agent.llm import ModelStalled
from glyph.agent.loop import model_failure_message

from tests.backend.test_a_stalled_stream_is_recoverable import (  # noqa: F401  (fixture)
    FIRST, MSGS, _Server, _Stall, _bounded, _client, _tok, clock)

NODES = {"node-a": {"held_gb": 0, "capacity_gb": 122, "mem_available_gb": 123.9},
         "node-b": {"held_gb": 0, "capacity_gb": 28, "mem_available_gb": 124.0}}


def _model(**kw) -> dict:
    row = {"id": "DeepSeek-V4.1-Flash", "kind": "llm", "state": "stopped", "nodes": ["node-a", "node-b"],
           "mem_gb": 120.0, "active": 0, "idle_s": None, "idle_ttl_s": 1800, "load_s": None,
           "error": None}
    row.update(kw)
    return row


def _status(*models, nodes=NODES) -> dict:
    return {"models": list(models), "nodes": nodes}


# ---- what a status says, in words ---------------------------------------------------------------

def test_the_14_11_status_names_the_node_and_both_numbers():
    said = sa.account_from_status(_status(_model()), "DeepSeek-V4.1-Flash")
    assert "DeepSeek-V4.1-Flash" in said and "not started" in said
    assert "120 GB on node-b" in said and "28 GB" in said


def test_other_models_holding_the_memory_are_said_as_that():
    nodes = {**NODES, "node-b": {"held_gb": 100, "capacity_gb": 122, "mem_available_gb": 20}}
    said = sa.account_from_status(_status(_model(), nodes=nodes), "DeepSeek-V4.1-Flash")
    assert "120 GB on node-b" in said and "100 of 122 GB" in said


def test_a_model_that_would_fit_says_only_that_it_was_not_started():
    nodes = {n: {**v, "capacity_gb": 122} for n, v in NODES.items()}
    said = sa.account_from_status(_status(_model(), nodes=nodes), "DeepSeek-V4.1-Flash")
    assert said == "the model server has not started DeepSeek-V4.1-Flash"


@pytest.mark.parametrize("row, words", [
    (_model(state="loading"), "was still starting DeepSeek-V4.1-Flash"),
    (_model(state="failed", error="arena too small"), "could not start DeepSeek-V4.1-Flash: arena too small"),
    (_model(state="ready", active=3), "reports DeepSeek-V4.1-Flash as running, 3 requests in flight"),
])
def test_each_state_is_said(row, words):
    assert words in sa.account_from_status(_status(row), "DeepSeek-V4.1-Flash")


def test_the_model_is_matched_without_case_and_others_say_nothing():
    st = _status(_model(state="loading"))
    assert "still starting" in sa.account_from_status(st, "deepseek-v4.1-flash")
    assert sa.account_from_status(st, "GLM-5.3-Flash") == ""


@pytest.mark.parametrize("data", [None, [], {"models": "x"}, {"models": [{"id": 3}]},
                                  {"models": [_model(nodes="node-b", mem_gb="lots")], "nodes": []}])
def test_a_malformed_status_says_nothing_rather_than_raise(data):
    assert isinstance(sa.account_from_status(data, "DeepSeek-V4.1-Flash"), str)


# ---- reading it --------------------------------------------------------------------------------

def _transport(handler):
    return httpx.MockTransport(handler)


async def test_the_status_is_read_beside_v1_with_the_servers_key():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"], seen["auth"] = str(req.url), req.headers.get("authorization")
        return httpx.Response(200, json=_status(_model()))
    said = await sa.server_account("http://router:8080/v1", "sk-1", "DeepSeek-V4.1-Flash",
                                   transport=_transport(handler))
    assert seen == {"url": "http://router:8080/router/status", "auth": "Bearer sk-1"}
    assert "120 GB on node-b" in said


@pytest.mark.parametrize("response", [httpx.Response(404, json={"error": "not found"}),
                                      httpx.Response(200, text="<html>")])
async def test_a_server_without_the_route_says_nothing(response):
    said = await sa.server_account("http://x/v1", "", "m", transport=_transport(lambda r: response))
    assert said == ""


async def test_a_server_that_does_not_answer_is_not_waited_for():
    async def handler(req):
        await asyncio.sleep(30)
    said = await _bounded(sa.server_account("http://x/v1", "", "m", timeout=0.05,
                                            transport=_transport(handler)))
    assert said == ""


# ---- the stall carries it ----------------------------------------------------------------------

async def test_two_silent_starts_end_with_the_servers_account(clock, monkeypatch):
    asked = []

    async def account(base_url, api_key, model, **kw):
        asked.append((base_url, api_key, model))
        return "the model server has not started glm-flash: it needs 120 GB on node-b, which has 28 GB"
    monkeypatch.setattr(sa, "server_account", account)
    c = _client()
    _Server(c, clock, [_Stall(FIRST + 1)], [_Stall(FIRST + 1)])
    with pytest.raises(ModelStalled) as caught:
        await _bounded(c.complete(MSGS, []))
    assert asked == [("http://127.0.0.1:1/v1", "k", "glm-flash")], "asked once, at the end"
    said = model_failure_message(caught.value, c)
    assert "did not start answering" in said
    assert said.endswith("the model server has not started glm-flash: it needs 120 GB on node-b, "
                         "which has 28 GB")


async def test_a_server_that_says_nothing_keeps_the_old_message(clock, monkeypatch):
    async def account(*a, **kw):
        return ""
    monkeypatch.setattr(sa, "server_account", account)
    c = _client()
    _Server(c, clock, [_Stall(FIRST + 1)], [_Stall(FIRST + 1)])
    with pytest.raises(ModelStalled) as caught:
        await _bounded(c.complete(MSGS, []))
    assert str(caught.value) == ("it did not start answering (nothing for 300 s), and a retry did "
                                 "not start answering (nothing for 300 s)")


async def test_a_stall_mid_answer_does_not_ask_the_server(clock, monkeypatch):
    async def account(*a, **kw):
        raise AssertionError("asked about a model that was answering")
    monkeypatch.setattr(sa, "server_account", account)
    c = _client()
    _Server(c, clock, [_tok("The"), _Stall(91)], [_tok("The"), _Stall(91)])
    with pytest.raises(ModelStalled) as caught:
        await _bounded(c.complete(MSGS, []))
    assert "mid-answer" in str(caught.value)


async def test_a_failing_account_never_replaces_the_stall(clock, monkeypatch):
    async def account(*a, **kw):
        raise RuntimeError("boom")
    monkeypatch.setattr(sa, "server_account", account)
    c = _client()
    _Server(c, clock, [_Stall(FIRST + 1)], [_Stall(FIRST + 1)])
    with pytest.raises(ModelStalled):
        await _bounded(c.complete(MSGS, []))
