"""Tests for generic Slipstream router control, X-Slipstream-Node, per-model concurrency,
and per-session worker/sub-agent model selection (Option 1A)."""
from __future__ import annotations

import asyncio
import copy
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from glyph import model_servers as ms
from glyph import router_control as rc
from glyph.agent import server_account as sa
from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn, OllamaClient, ToolCall
from glyph.knowledge.store import KnowledgeStore
from glyph.model_servers import ChatModel, ModelServer, ServerModels
from glyph.tools.base import ToolRegistry


# Deliberately generic node names to prove zero hardcoding.
TWO_NODE_STATUS = {
    "nodes": {
        "spark-alpha": {"held_gb": 52.0, "capacity_gb": 120.0, "mem_available_gb": 68.0},
        "spark-beta": {"held_gb": 22.0, "capacity_gb": 120.0, "mem_available_gb": 98.0},
    },
    "models": [
        {
            "id": "GLM-5.3-Flash-2.5bpw",
            "state": "ready",
            "nodes": ["spark-alpha"],
            "mem_gb": 52.0,
            "placements": [
                {"nodes": ["spark-alpha"], "mem_gb": 52.0},
                {"nodes": ["spark-beta"], "mem_gb": 52.0},
            ],
            "active": 0,
        },
        {
            "id": "Qwen4-35B-A3B",
            "state": "stopped",
            "nodes": [],
            "mem_gb": 22.0,
            "placements": [
                {"nodes": ["spark-alpha"], "mem_gb": 22.0},
                {"nodes": ["spark-beta"], "mem_gb": 22.0},
            ],
        },
        {
            "id": "DeepSeek-2Node",
            "state": "stopped",
            "nodes": [],
            "mem_gb": 180.0,
            "placements": [
                {"nodes": ["spark-alpha", "spark-beta"], "mem_gb": 180.0},
            ],
        },
    ],
}


@pytest.fixture(autouse=True)
def _clean_router_state():
    rc.reset_router_status()
    rc.reset_node_hints()
    ms.reset_chat_listing()
    ms._limiters.clear()
    yield
    rc.reset_router_status()
    rc.reset_node_hints()
    ms.reset_chat_listing()
    ms._limiters.clear()


def _transport(fn):
    async def handler(req: httpx.Request) -> httpx.Response:
        return fn(req)
    return httpx.MockTransport(handler)


def test_parse_router_status_is_generic_and_reads_placements():
    st = rc.parse_router_status(TWO_NODE_STATUS)
    assert st.supported and st.reachable
    assert list(st.nodes.keys()) == ["spark-alpha", "spark-beta"]
    assert st.nodes["spark-alpha"].mem_available_gb == 68.0
    glm = rc.find_model(st, "GLM-5.3-Flash-2.5bpw")
    qwen = rc.find_model(st, "Qwen4-35B-A3B")
    big = rc.find_model(st, "DeepSeek-2Node")
    assert glm is not None and len(glm.placements) == 2
    assert qwen is not None and qwen.placements[1].nodes == ["spark-beta"]
    assert big is not None and len(big.placements) == 1 and big.placements[0].nodes == ["spark-alpha", "spark-beta"]


def test_coexistence_and_partial_cluster_detection():
    st = rc.parse_router_status(TWO_NODE_STATUS)
    assert rc.can_coexist(st, "GLM-5.3-Flash-2.5bpw", "Qwen4-35B-A3B") is True
    assert rc.can_coexist(st, "GLM-5.3-Flash-2.5bpw", "GLM-5.3-Flash-2.5bpw") is False
    assert rc.can_coexist(st, "GLM-5.3-Flash-2.5bpw", "DeepSeek-2Node") is False
    assert rc.can_coexist(st, "Qwen4-35B-A3B", "DeepSeek-2Node") is False
    assert rc.is_partial_cluster_model(st, "GLM-5.3-Flash-2.5bpw") is True
    assert rc.is_partial_cluster_model(st, "Qwen4-35B-A3B") is True
    assert rc.is_partial_cluster_model(st, "DeepSeek-2Node") is False


async def test_fetch_load_unload_router_models():
    srv = ModelServer("slip", "Slipstream", "http://router:8080/v1", api_key="tok-1", parallel=1)
    seen: list[tuple[str, str, dict | None, str | None]] = []

    def handle(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode()) if req.content else None
        seen.append((req.method, req.url.path, body, req.headers.get("authorization")))
        if req.url.path == "/router/status":
            return httpx.Response(200, json=TWO_NODE_STATUS)
        if req.url.path == "/router/load/Qwen4-35B-A3B":
            if body == {"node": "spark-beta"}:
                return httpx.Response(200, json={"ok": True, "nodes": ["spark-beta"]})
            return httpx.Response(400, json={"error": "invalid placement for model"})
        if req.url.path == "/router/load/DeepSeek-2Node":
            return httpx.Response(200, json={"ok": True, "nodes": ["spark-alpha", "spark-beta"]})
        if req.url.path == "/router/unload/Qwen4-35B-A3B":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    t = _transport(handle)
    st = await rc.fetch_router_status(srv, transport=t)
    assert st.supported and "spark-alpha" in st.nodes

    # 1-node load sends {"node": "..."} and remembers node_hint
    ok, data, code = await rc.load_router_model(srv, "Qwen4-35B-A3B", ["spark-beta"], transport=t)
    assert ok and code == 200 and data["nodes"] == ["spark-beta"]
    assert rc.get_node_hint("slip", "Qwen4-35B-A3B") == "spark-beta"

    # Invalid placement surfaces 400 error
    ok2, err2, code2 = await rc.load_router_model(srv, "Qwen4-35B-A3B", ["nope"], transport=t)
    assert not ok2 and code2 == 400 and "invalid placement" in str(err2)

    # 2-node load sends {"nodes": [...]}
    ok3, _, code3 = await rc.load_router_model(srv, "DeepSeek-2Node", ["spark-alpha", "spark-beta"], transport=t)
    assert ok3 and code3 == 200

    # Unload
    ok4, _, code4 = await rc.unload_router_model(srv, "Qwen4-35B-A3B", transport=t)
    assert ok4 and code4 == 200
    assert seen[0] == ("GET", "/router/status", None, "Bearer tok-1")
    assert seen[1][:3] == ("POST", "/router/load/Qwen4-35B-A3B", {"node": "spark-beta"})
    assert seen[3][:3] == ("POST", "/router/load/DeepSeek-2Node", {"nodes": ["spark-alpha", "spark-beta"]})
    assert seen[4][:3] == ("POST", "/router/unload/Qwen4-35B-A3B", None)


async def test_non_slipstream_server_reports_unsupported_and_caches():
    srv = ModelServer("ollama", "Ollama", "http://localhost:11434/v1")
    calls = 0

    def handle(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404, text="not found")

    t = _transport(handle)
    st1 = await rc.fetch_router_status(srv, transport=t)
    st2 = await rc.fetch_router_status(srv, transport=t)
    assert not st1.supported and st1.reachable
    assert not st2.supported
    assert calls == 1


async def test_per_model_limiter_and_background_width_on_two_node_slipstream():
    srv = ModelServer("slip", "Slipstream", "http://router:8080/v1", parallel=1)
    rc.remember_router_status(srv, rc.parse_router_status(TWO_NODE_STATUS))

    sem_glm = ms.limiter_for(srv, "GLM-5.3-Flash-2.5bpw")
    sem_qwen = ms.limiter_for(srv, "Qwen4-35B-A3B")
    sem_big = ms.limiter_for(srv, "DeepSeek-2Node")
    sem_shared = ms.limiter_for(srv)

    # Two different 1-node models get independent semaphores even at parallel=1
    assert sem_glm is not sem_qwen
    assert sem_glm is ms.limiter_for(srv, "GLM-5.3-Flash-2.5bpw")
    # A 2-node model uses the shared server semaphore
    assert sem_big is sem_shared

    # Prove true parallel execution at parallel=1 for GLM + Qwen
    entered = asyncio.Event()
    both_inside = False

    async def hold(sem, notify_first: bool):
        nonlocal both_inside
        async with sem:
            if notify_first:
                entered.set()
                await asyncio.sleep(0.05)
            else:
                await asyncio.wait_for(entered.wait(), timeout=1.0)
                both_inside = True

    await asyncio.gather(hold(sem_glm, True), hold(sem_qwen, False))
    assert both_inside is True

    # background_width: full parallel for coexisting models on same router, parallel-1 for same model
    srv4 = ModelServer("slip", "Slipstream", "http://router:8080/v1", parallel=4)
    assert ms.background_width(srv4, srv4, orchestrator_model="GLM-5.3-Flash-2.5bpw",
                               subagent_model="Qwen4-35B-A3B") == 4
    assert ms.background_width(srv4, srv4, orchestrator_model="GLM-5.3-Flash-2.5bpw",
                               subagent_model="GLM-5.3-Flash-2.5bpw") == 3
    assert ms.background_width(srv4, srv4, orchestrator_model="DeepSeek-2Node",
                               subagent_model="Qwen4-35B-A3B") == 3


def test_suggested_cold_start_node_avoids_planners_node():
    srv = ModelServer("slip", "Slipstream", "http://router:8080/v1")
    rc.remember_router_status(srv, rc.parse_router_status(TWO_NODE_STATUS))
    # GLM is ready on spark-alpha; Qwen is stopped with placements [spark-alpha, spark-beta]
    assert rc.suggested_cold_start_node(srv, "Qwen4-35B-A3B", avoid_model="GLM-5.3-Flash-2.5bpw") == "spark-beta"
    # Explicit user hint overrides automatic choice
    rc.set_node_hint("slip", "Qwen4-35B-A3B", "spark-alpha")
    assert rc.suggested_cold_start_node(srv, "Qwen4-35B-A3B", avoid_model="GLM-5.3-Flash-2.5bpw") == "spark-alpha"


async def test_ollama_client_sends_x_slipstream_node_header():
    captured_kwargs: dict = {}

    class _FakeStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    class _FakeCompletions:
        async def create(self, **kw):
            captured_kwargs.update(kw)
            return _FakeStream()

    client = OllamaClient(model="Qwen4-35B-A3B", base_url="http://router:8080/v1", node_hint="spark-beta")
    client._client = type("C", (), {"chat": type("Ch", (), {"completions": _FakeCompletions()})()})()
    await client._stream_once([{"role": "user", "content": "hi"}], [], None, None, None, {})
    assert captured_kwargs.get("extra_headers") == {"X-Slipstream-Node": "spark-beta"}


def test_server_account_understands_placements():
    # Fits on spark-beta (98 GB free >= 22 GB) even if spark-alpha were full
    body = {
        "nodes": {
            "spark-alpha": {"held_gb": 115, "capacity_gb": 120},
            "spark-beta": {"held_gb": 20, "capacity_gb": 120},
        },
        "models": [
            {
                "id": "Qwen4-35B-A3B",
                "state": "stopped",
                "nodes": [],
                "mem_gb": 22,
                "placements": [
                    {"nodes": ["spark-alpha"], "mem_gb": 22},
                    {"nodes": ["spark-beta"], "mem_gb": 22},
                ],
            }
        ],
    }
    # Fits on spark-beta → no memory shortfall sentence
    assert sa.account_from_status(body, "Qwen4-35B-A3B") == "the model server has not started Qwen4-35B-A3B"

    # When neither placement fits, reports shortfalls
    body["nodes"]["spark-beta"]["held_gb"] = 110
    msg = sa.account_from_status(body, "Qwen4-35B-A3B")
    assert "spark-alpha" in msg and "spark-beta" in msg


def test_server_router_endpoints_and_session_worker_model_patch(monkeypatch):
    from glyph import server

    saved = copy.deepcopy(server.LLM_SETTINGS)
    server.LLM_SETTINGS["model_servers"] = [
        {"id": "slip", "name": "Slipstream", "base_url": "http://router:8080/v1", "parallel": 2},
    ]
    server.LLM_SETTINGS["base_url"] = "http://router:8080/v1"
    server.LLM_SETTINGS["model"] = "GLM-5.3-Flash-2.5bpw"
    server.LLM_SETTINGS["execution_model"] = "Qwen4-35B-A3B"
    server.LLM_SETTINGS["single_model"] = False

    async def fake_list_chat(servers, **kw):
        return [ServerModels("slip", "Slipstream", True, [
            ChatModel("GLM-5.3-Flash-2.5bpw", "slip::GLM-5.3-Flash-2.5bpw", "ready", 131072, True),
            ChatModel("Qwen4-35B-A3B", "slip::Qwen4-35B-A3B", "stopped", 131072, True),
        ])]

    async def fake_fetch_router(srv, force=False, **kw):
        return rc.parse_router_status(TWO_NODE_STATUS)

    async def fake_load(srv, model_id, nodes=None, **kw):
        if nodes == ["bad-node"]:
            return False, "invalid node", 400
        return True, {"ok": True, "nodes": nodes}, 200

    async def fake_unload(srv, model_id, **kw):
        return True, {"ok": True}, 200

    monkeypatch.setattr(ms, "list_chat_models", fake_list_chat)
    monkeypatch.setattr(rc, "fetch_router_status", fake_fetch_router)
    monkeypatch.setattr(rc, "load_router_model", fake_load)
    monkeypatch.setattr(rc, "unload_router_model", fake_unload)

    try:
        with TestClient(server.app) as c:
            # GET /api/models/chat includes follow_worker
            chat_res = c.get("/api/models/chat")
            assert chat_res.status_code == 200
            body = chat_res.json()
            assert body["follow"]["ref"] == "slip::GLM-5.3-Flash-2.5bpw"
            assert body["follow_worker"]["ref"] == "slip::Qwen4-35B-A3B"

            # GET /api/model-servers/slip/router
            r_get = c.get("/api/model-servers/slip/router")
            assert r_get.status_code == 200
            assert r_get.json()["supported"] is True
            assert "spark-alpha" in r_get.json()["nodes"]

            # POST /api/model-servers/slip/router/load (valid + 400)
            r_ok = c.post("/api/model-servers/slip/router/load",
                          json={"model": "Qwen4-35B-A3B", "node": "spark-beta"})
            assert r_ok.status_code == 200 and r_ok.json()["ok"] is True

            r_bad = c.post("/api/model-servers/slip/router/load",
                           json={"model": "Qwen4-35B-A3B", "node": "bad-node"})
            assert r_bad.status_code == 400 and "invalid node" in r_bad.json()["error"]

            # POST /api/model-servers/slip/router/unload
            r_un = c.post("/api/model-servers/slip/router/unload", json={"model": "Qwen4-35B-A3B"})
            assert r_un.status_code == 200 and r_un.json()["ok"] is True

            # PATCH /api/sessions/{sid} with worker_model
            proj = c.post("/api/projects", json={"name": "P"}).json()
            sess = c.post(f"/api/projects/{proj['id']}/sessions", json={"title": "S"}).json()
            sid = sess["id"]

            p1 = c.patch(f"/api/sessions/{sid}", json={"worker_model": "slip::Qwen4-35B-A3B"})
            assert p1.status_code == 200
            p2 = c.patch(f"/api/sessions/{sid}", json={"worker_model": "same"})
            assert p2.status_code == 200
            p3 = c.patch(f"/api/sessions/{sid}", json={"worker_model": "slip::no-such-model"})
            assert p3.status_code == 400
    finally:
        server.LLM_SETTINGS.clear()
        server.LLM_SETTINGS.update(saved)


async def test_engine_runs_planner_and_worker_on_separate_models_in_one_session(db, tmp_path, monkeypatch):
    from glyph.builtin.tools import DelegateTool

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_model("s1", "primary::GLM-5.3-Flash-2.5bpw")
    await db.set_session_worker_model("s1", "primary::Qwen4-35B-A3B")

    async def fake_list(servers, *, timeout=3.0, **kw):
        return [ServerModels("primary", "Slipstream", True, [
            ChatModel("GLM-5.3-Flash-2.5bpw", "primary::GLM-5.3-Flash-2.5bpw", "ready", 131072, True),
            ChatModel("Qwen4-35B-A3B", "primary::Qwen4-35B-A3B", "ready", 131072, True),
        ])]

    monkeypatch.setattr(ms, "list_chat_models", fake_list)

    built: list[tuple] = []

    class _Scripted:
        def __init__(self, turns, model_name):
            self.turns = list(turns)
            self.model = model_name
            self.server = ModelServer("primary", "Slipstream", "http://router:8080/v1", parallel=1)
            self.node_hint = ""

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            if self.turns:
                return self.turns.pop(0)
            return AssistantTurn(content=f"done by {self.model}", tool_calls=[])

    main_turns = [
        AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate", '{"task": "subtask"}')]),
        AssistantTurn(content="all done", tool_calls=[]),
    ]
    worker_turns = [AssistantTurn(content="subtask finished", tool_calls=[])]

    def factory(model=None, explicit=False):
        built.append((model, explicit))
        if model and "Qwen4-35B-A3B" in model:
            return _Scripted(worker_turns, "Qwen4-35B-A3B")
        return _Scripted(main_turns, "GLM-5.3-Flash-2.5bpw")

    eng = Engine(
        db=db,
        llm_factory=factory,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        model_resolver=lambda s: ("settings-main", "settings-util"),
        broadcast=lambda d: None,
        reflect_enabled=lambda: False,
        llm_settings={"model": "settings-main", "base_url": "http://router:8080/v1",
                      "single_model": True, "utility_model": "settings-util"},
    )
    eng.start()
    await eng.enqueue("s1", "p1", "plan and delegate")
    await eng.resume()
    await eng.queue_idle()

    assert ("primary::GLM-5.3-Flash-2.5bpw", True) in built
    assert ("primary::Qwen4-35B-A3B", True) in built


def test_per_model_parallel_overrides_limiter_and_background_width():
    srv = ModelServer(
        "slip", "Slipstream", "http://router:8080/v1", parallel=4,
        model_parallel={"Qwen4-35B-A3B": 8},
    )
    rc.remember_router_status(srv, rc.parse_router_status(TWO_NODE_STATUS))

    assert ms.configured_parallel(srv, "GLM-5.3-Flash-2.5bpw") == 4
    assert ms.configured_parallel(srv, "Qwen4-35B-A3B") == 8
    assert ms.configured_parallel(srv, "qwen4-35b-a3b") == 8

    sem_glm = ms.limiter_for(srv, "GLM-5.3-Flash-2.5bpw")
    sem_qwen = ms.limiter_for(srv, "Qwen4-35B-A3B")
    assert sem_glm is not sem_qwen
    assert sem_glm._value == 4
    assert sem_qwen._value == 8

    assert ms.background_width(
        srv, srv, orchestrator_model="GLM-5.3-Flash-2.5bpw", subagent_model="Qwen4-35B-A3B"
    ) == 8
    assert ms.concurrent_budget(srv, 10, 131072, model="Qwen4-35B-A3B") == (8, 131072)
    assert ms.concurrent_budget(srv, 10, 131072, model="GLM-5.3-Flash-2.5bpw") == (4, 131072)


def test_server_load_spare_and_reply_slots_respect_coexisting_models():
    import contextvars

    srv = ModelServer(
        "slip", "Slipstream", "http://router:8080/v1", parallel=4,
        model_parallel={"Qwen4-35B-A3B": 8},
    )
    rc.remember_router_status(srv, rc.parse_router_status(TWO_NODE_STATUS))

    def run_check():
        # Another active run with a GLM orchestrator + 1 Qwen worker branch
        other_ctx = contextvars.copy_context()
        other_tok = other_ctx.run(lambda: ms.SERVER_LOAD.register_run(srv, model="GLM-5.3-Flash-2.5bpw"))
        other_branch = other_ctx.run(lambda: ms.SERVER_LOAD.branch(srv, model="Qwen4-35B-A3B"))
        other_ctx.run(other_branch.__enter__)

        # Current run: GLM orchestrator + 4 Qwen worker branches
        tok = ms.SERVER_LOAD.register_run(srv, model="GLM-5.3-Flash-2.5bpw")
        branches = [ms.SERVER_LOAD.branch(srv, model="Qwen4-35B-A3B") for _ in range(4)]
        try:
            for b in branches:
                b.__enter__()
            # Qwen's 8 slots: only the other run's 1 Qwen branch counts (neither GLM orchestrator conflicts!)
            assert ms.spare_slots(srv, model="Qwen4-35B-A3B") == 7
            # GLM's 4 slots: our 4 Qwen branches do NOT block GLM replies; only the other run's GLM orchestrator counts!
            assert ms.reply_slots(srv, model="GLM-5.3-Flash-2.5bpw") == 3
        finally:
            for b in branches:
                b.__exit__(None, None, None)
            ms.SERVER_LOAD.release(tok)
            other_ctx.run(lambda: other_branch.__exit__(None, None, None))
            ms.SERVER_LOAD.release(other_tok)

    contextvars.copy_context().run(run_check)


def test_node_hints_export_and_reload_round_trip():
    rc.set_node_hint("slip", "GLM-5.3-Flash-2.5bpw", "chip")
    rc.set_node_hint("slip", "Qwen4-35B-A3B", "chap")
    exported = rc.export_node_hints()
    assert exported == {
        "slip::glm-5.3-flash-2.5bpw": "chip",
        "slip::qwen4-35b-a3b": "chap",
    }
    rc.reset_node_hints()
    assert rc.get_node_hint("slip", "Qwen4-35B-A3B") == ""
    rc.load_node_hints(exported)
    assert rc.get_node_hint("slip", "GLM-5.3-Flash-2.5bpw") == "chip"
    assert rc.get_node_hint("slip", "Qwen4-35B-A3B") == "chap"


async def test_maybe_prewarm_model_starts_stopped_coexisting_model_without_evicting(monkeypatch):
    srv = ModelServer("slip", "Slipstream", "http://router:8080/v1", parallel=4)
    rc.remember_router_status(srv, rc.parse_router_status(TWO_NODE_STATUS))

    loaded: list[tuple[str, list[str] | None]] = []

    async def fake_load(server, model_id, nodes=None, **kw):
        loaded.append((model_id, nodes))
        return True, {"ok": True}, 200

    monkeypatch.setattr(rc, "load_router_model", fake_load)

    # Stopped coexisting model with free capacity on spark-beta → pre-warmed!
    assert rc.maybe_prewarm_model(srv, "Qwen4-35B-A3B", avoid_model="GLM-5.3-Flash-2.5bpw") is True
    # Deduplicated while in flight
    assert rc.maybe_prewarm_model(srv, "Qwen4-35B-A3B", avoid_model="GLM-5.3-Flash-2.5bpw") is False
    # Non-coexisting 2-node model → never pre-warmed
    assert rc.maybe_prewarm_model(srv, "Big-2Node", avoid_model="GLM-5.3-Flash-2.5bpw") is False
    # Already-ready model → skipped
    assert rc.maybe_prewarm_model(srv, "GLM-5.3-Flash-2.5bpw") is False

    await asyncio.sleep(0)
    assert loaded == [("Qwen4-35B-A3B", ["spark-beta"])]

    # When target node lacks unheld memory, never pre-warm (avoids evicting another loaded model)
    tight = copy.deepcopy(TWO_NODE_STATUS)
    tight["nodes"]["spark-beta"]["held_gb"] = 100.0
    rc.remember_router_status(srv, rc.parse_router_status(tight))
    assert rc.maybe_prewarm_model(srv, "Qwen4-35B-A3B", avoid_model="GLM-5.3-Flash-2.5bpw") is False


def test_patch_model_parallel_endpoint_persists_and_clears(monkeypatch):
    from glyph import server

    saved = copy.deepcopy(server.LLM_SETTINGS)
    server.LLM_SETTINGS["model_servers"] = [
        {"id": "slip", "name": "Slipstream", "base_url": "http://router:8080/v1", "parallel": 2},
    ]
    server.LLM_SETTINGS["base_url"] = "http://router:8080/v1"
    try:
        with TestClient(server.app) as c:
            res = c.patch(
                "/api/model-servers/slip/model-parallel",
                json={"model": "Qwen4-35B-A3B", "parallel": 8},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["ok"] is True
            assert body["parallel"] == 8
            assert body["model_parallel"] == {"Qwen4-35B-A3B": 8}

            srv = ms.servers_from_settings(server.LLM_SETTINGS)[0]
            assert ms.configured_parallel(srv, "Qwen4-35B-A3B") == 8
            assert ms.configured_parallel(srv, "GLM-5.3-Flash-2.5bpw") == 2

            # Clear back to server default
            clr = c.patch(
                "/api/model-servers/slip/model-parallel",
                json={"model": "Qwen4-35B-A3B", "parallel": None},
            )
            assert clr.status_code == 200
            assert clr.json()["model_parallel"] == {}
            assert clr.json()["parallel"] == 2
    finally:
        server.LLM_SETTINGS.clear()
        server.LLM_SETTINGS.update(saved)


async def test_load_retry_supports_long_spark_cold_load_and_stops_on_cancel(monkeypatch):
    from glyph.agent.llm import OllamaClient

    assert sum(OllamaClient._LOAD_RETRY_BACKOFF_S) >= 40.0

    client = OllamaClient(model="GLM-5.3-Flash-2.5bpw", base_url="http://router:8080/v1")
    # Fast schedule for test execution
    monkeypatch.setattr(client, "_LOAD_RETRY_BACKOFF_S", (0.01, 0.01, 0.01, 0.01, 0.01))

    attempts = 0

    async def flaky(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 6:
            raise RuntimeError("503 model is loading")
        return {"content": "ready", "reasoning": "", "tool_calls": [], "finish_reason": "stop", "usage": {}}

    monkeypatch.setattr(client, "_stream_once", flaky)
    res = await client._stream_with_load_retry([], None, None, None, None, {})
    assert res["content"] == "ready"
    assert attempts == 6

    # Stop cancels immediately during retry wait
    attempts = 0
    monkeypatch.setattr(client, "_LOAD_RETRY_BACKOFF_S", (10.0,))
    stopped = {"flag": False}

    async def always_loading(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        stopped["flag"] = True
        raise RuntimeError("503 model is loading")

    monkeypatch.setattr(client, "_stream_once", always_loading)
    with pytest.raises(RuntimeError, match="is loading"):
        await client._stream_with_load_retry([], None, None, None, lambda: stopped["flag"], {})
    assert attempts == 1


def test_llm_speed_isolates_coexisting_models_and_peaks():
    from glyph.agent import llm as _llm

    srv = ModelServer("slip", "Slipstream", "http://router:8080/v1", parallel=4,
                      model_parallel={"Qwen4-35B-A3B": 8})
    rc.remember_router_status(srv, rc.parse_router_status(TWO_NODE_STATUS))

    _llm._llm_calls.clear()
    _llm._reset_speed_samples()
    try:
        _llm._llm_set("g1", "GLM-5.3-Flash-2.5bpw", "running", "slip", server_obj=srv)
        _llm._llm_set("q1", "Qwen4-35B-A3B", "running", "slip", server_obj=srv)
        _llm._llm_set("q2", "Qwen4-35B-A3B", "running", "slip", server_obj=srv)
        _llm._llm_set("q3", "Qwen4-35B-A3B", "running", "slip", server_obj=srv)

        assert _llm._llm_calls["g1"]["peak"] == 1
        assert _llm._llm_calls["q1"]["peak"] == 3
        assert _llm._llm_calls["q2"]["peak"] == 3
        assert _llm._llm_calls["q3"]["peak"] == 3

        _llm.record_speed("slip", "GLM-5.3-Flash-2.5bpw", 38.0, 500, streams=1)
        _llm.record_speed("slip", "Qwen4-35B-A3B", 62.0, 220, streams=3)

        sp = _llm.llm_speed()["slip"]
        assert "models" in sp
        assert sp["models"]["GLM-5.3-Flash-2.5bpw"]["tok_s"] == 38.0
        assert sp["models"]["GLM-5.3-Flash-2.5bpw"]["streams"] == 1
        assert sp["models"]["Qwen4-35B-A3B"]["tok_s"] == 62.0
        assert sp["models"]["Qwen4-35B-A3B"]["streams"] == 3
    finally:
        _llm._llm_calls.clear()
        _llm._reset_speed_samples()
