"""Image generation's settings on the wire, the status a person sees, the registry they produce and
who may use the tool — asserted on what the app actually built. Since 2026-10-10 images come from a
model server's image model: one switch, nothing else to configure."""
import asyncio
import os

import pytest
from fastapi.testclient import TestClient

from glyph import server
from glyph.media import discovery
from glyph.media.discovery import Found
from glyph.model_servers import ModelServer
from glyph.plugins.images import routes as image_routes

KEYS = ("image_gen_enabled",)


@pytest.fixture(autouse=True)
def _restore(monkeypatch):
    """LLM_SETTINGS is a process global; a PUT here must not leak into later tests."""
    for k in KEYS:
        monkeypatch.setitem(server.LLM_SETTINGS, k, server.LLM_SETTINGS.get(k))


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    return TestClient(server.app)


def test_image_settings_default_off(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as c:
        s = c.get("/api/settings").json()
    assert s["image_gen_enabled"] is False


def test_the_switch_round_trips_and_survives_a_restart(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as c:
        body = c.get("/api/settings").json()
        body.update(image_gen_enabled=True)
        assert c.put("/api/settings", json=body).json()["ok"] is True
        assert asyncio.run(c.app.state.db.get_setting("llm_image_gen_enabled")) == "1"
    server.LLM_SETTINGS["image_gen_enabled"] = False         # forget it, as a restart would
    with _client(monkeypatch, tmp_path) as c:                # same database: the LOAD path runs
        assert c.get("/api/settings").json()["image_gen_enabled"] is True


def test_a_client_that_omits_the_field_keeps_the_stored_value(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as c:
        body = c.get("/api/settings").json()
        body["image_gen_enabled"] = True
        assert c.put("/api/settings", json=body).json()["ok"] is True
        body.pop("image_gen_enabled")
        assert c.put("/api/settings", json=body).json()["ok"] is True
        assert c.get("/api/settings").json()["image_gen_enabled"] is True
        assert asyncio.run(c.app.state.db.get_setting("llm_image_gen_enabled")) == "1"
        body["image_gen_enabled"] = False
        assert c.put("/api/settings", json=body).json()["ok"] is True
        assert c.get("/api/settings").json()["image_gen_enabled"] is False


def test_the_removed_image_keys_are_gone_from_the_wire():
    fields = server.SettingsBody.model_fields
    assert not {"image_gen_url", "image_gen_api_key", "image_gen_model"} & set(fields)


def test_status_names_the_image_model_and_server(monkeypatch, tmp_path):
    srv = ModelServer("primary", "Primary", "http://router.invalid/v1", "", 4)

    async def found(kind, servers, **kw):
        assert kind == "image"
        return Found(server=srv, model="Qwen-Image-2.1", exclusive=True, waiting_models=["GLM-5.3-Flash"])
    monkeypatch.setattr(image_routes.discovery, "find", found)
    monkeypatch.setitem(server.LLM_SETTINGS, "image_gen_enabled", True)
    with _client(monkeypatch, tmp_path) as c:
        out = c.get("/api/images/status").json()
    assert (out["enabled"], out["model"], out["server"]["name"]) == (True, "Qwen-Image-2.1", "Primary")
    assert out["waiting_models"] == ["GLM-5.3-Flash"] and out["exclusive"] is True


def test_status_reports_the_old_local_folder_once_so_it_can_be_deleted(monkeypatch, tmp_path):
    old = tmp_path / "home" / "images" / "models"
    old.mkdir(parents=True)
    (old / "x.bin").write_bytes(b"0123456789")

    async def none(kind, servers, **kw):
        return None
    monkeypatch.setattr(image_routes.discovery, "find", none)
    with _client(monkeypatch, tmp_path) as c:
        out = c.get("/api/images/status").json()
    assert out["leftover"] == {"path": str(tmp_path / "home" / "images"), "bytes": 10}


def _registry(monkeypatch, enabled: bool):
    monkeypatch.setitem(server.LLM_SETTINGS, "image_gen_enabled", enabled)
    monkeypatch.setattr("glyph.mcp.adapter.build_mcp_tools", lambda manager, **kw: [])
    return server.build_registry(None, set())


def test_the_tool_exists_only_when_switched_on(monkeypatch):
    assert "image" not in _registry(monkeypatch, False).names()
    assert "image" in _registry(monkeypatch, True).names()


def test_the_tool_writes_through_the_registrys_own_files_tool(monkeypatch):
    reg = _registry(monkeypatch, True)
    assert reg.get("image").files is reg.get("files")


def test_it_is_outside_the_core_and_one_find_tool_away(monkeypatch):
    from glyph.agent.engine import TOP_LEVEL_CORE, expose_core
    reg = expose_core(_registry(monkeypatch, True), TOP_LEVEL_CORE)
    assert "image" not in {s["function"]["name"] for s in reg.schemas()}
    assert "image" in reg.get("find_tool").description


def test_a_planning_run_may_not_make_images():
    """PLAN_MODE_BLOCKED is module-level (glyph.agent.engine) — the ONE place `_run` and
    `Engine.facts_and_registry` (a session's plugin listing, outside a run) both read it from."""
    from glyph.agent.engine import PLAN_MODE_BLOCKED
    assert "image" in PLAN_MODE_BLOCKED


async def test_the_verifier_gets_no_image_tool(db, tmp_path):
    from glyph.agent.engine import Engine
    from glyph.agent.llm import AssistantTurn
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry

    class LLM:
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            return AssistantTurn("APPROVED\nfine", [])

    disabled_sets: list[set] = []

    def factory(store=None, disabled=None):
        disabled_sets.append(set(disabled or ()))
        return ToolRegistry([])

    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    engine = Engine(db=db, llm_factory=lambda model=None: LLM(), registry_factory=factory,
                    store_factory=lambda pid: store, broadcast=lambda d: None,
                    llm_settings=server.LLM_SETTINGS)
    verifier = engine._make_verifier(project_id="p1", session_id="s1", store=store, main_model="m",
                                     disabled_tools=set(), limit=8192, sub_cap=5, emit=lambda ev: None)
    await verifier([])
    assert disabled_sets and "image" in disabled_sets[-1]


async def test_research_sub_agents_get_no_image_tool(db, tmp_path):
    from glyph.agent.engine import Engine
    from glyph.agent.llm import AssistantTurn
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry

    turns = [AssistantTurn("only-one-question", []), AssistantTurn("finding (http://a)", []),
             AssistantTurn("## Resume\nx\n## Kilder\n- http://a", []), AssistantTurn("", [])]

    class LLM:
        calls = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            turn = turns[min(LLM.calls, len(turns) - 1)]
            LLM.calls += 1
            return turn

    disabled_sets: list[set] = []

    def factory(store=None, disabled=None):
        disabled_sets.append(set(disabled or ()))
        return ToolRegistry([])

    await db.create_project("p1", "P", root_dir="")
    await db.create_session("s1", "p1", "S")
    engine = Engine(db=db, llm_factory=lambda model=None: LLM(), registry_factory=factory,
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False)
    engine.start()
    await engine.enqueue("s1", "p1", "research emne", deep_research=True, depth="hurtig")
    await engine.resume()
    await engine.queue_idle()
    research = [d for d in disabled_sets if "skills" in d]   # "skills" marks the research sub-registry
    assert research and all("image" in d for d in research)


def test_the_old_folder_is_measured_off_the_event_loop(monkeypatch, tmp_path):
    """Tens of thousands of files in the old venv and weights: walked in a thread, never on the loop."""
    import asyncio as _asyncio
    used = []
    real = _asyncio.to_thread

    async def spy(fn, *a, **kw):
        used.append(getattr(fn, "__name__", ""))
        return await real(fn, *a, **kw)
    monkeypatch.setattr(image_routes.asyncio, "to_thread", spy)

    async def none(kind, servers, **kw):
        return None
    monkeypatch.setattr(image_routes.discovery, "find", none)
    with _client(monkeypatch, tmp_path) as c:
        c.get("/api/images/status")
    assert "leftover" in used
