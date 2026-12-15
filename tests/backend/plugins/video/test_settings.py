"""Video's one setting on the wire in both directions, and the registry it produces. A client that
does not know the field (an older frontend, the CLI before this) must not switch video off."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from glyph import server
from glyph.media import discovery


@pytest.fixture(autouse=True)
def _restore(monkeypatch):
    monkeypatch.setitem(server.LLM_SETTINGS, "video_gen_enabled",
                        server.LLM_SETTINGS.get("video_gen_enabled"))
    discovery.reset()
    yield
    discovery.reset()


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    return TestClient(server.app)


def test_video_is_off_by_default(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as c:
        assert c.get("/api/settings").json()["video_gen_enabled"] is False


def test_video_round_trips_and_survives_a_restart(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as c:
        body = c.get("/api/settings").json()
        body["video_gen_enabled"] = True
        assert c.put("/api/settings", json=body).json()["ok"] is True
        assert asyncio.run(c.app.state.db.get_setting("llm_video_gen_enabled")) == "1"
    server.LLM_SETTINGS["video_gen_enabled"] = False          # forget it, as a restart would
    with _client(monkeypatch, tmp_path) as c:                 # same database: the LOAD path runs
        assert c.get("/api/settings").json()["video_gen_enabled"] is True


def test_a_client_that_omits_the_field_keeps_the_stored_value(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as c:
        body = c.get("/api/settings").json()
        body["video_gen_enabled"] = True
        assert c.put("/api/settings", json=body).json()["ok"] is True
        body.pop("video_gen_enabled")
        assert c.put("/api/settings", json=body).json()["ok"] is True
        assert c.get("/api/settings").json()["video_gen_enabled"] is True
        assert asyncio.run(c.app.state.db.get_setting("llm_video_gen_enabled")) == "1"
        body["video_gen_enabled"] = False
        assert c.put("/api/settings", json=body).json()["ok"] is True
        assert c.get("/api/settings").json()["video_gen_enabled"] is False


def test_the_tool_is_registered_only_when_switched_on(monkeypatch):
    monkeypatch.setattr(server, "mcp_manager", None)
    monkeypatch.setitem(server.LLM_SETTINGS, "video_gen_enabled", False)
    assert "video" not in server.build_registry(None, None).names()
    monkeypatch.setitem(server.LLM_SETTINGS, "video_gen_enabled", True)
    reg = server.build_registry(None, None)
    assert "video" in reg.names()
    assert reg.get("video").files is reg.get("files")


def test_no_server_offering_video_means_no_tool(monkeypatch):
    """Known, not guessed: only once every server has answered without a video model."""
    import httpx
    from glyph.model_servers import servers_from_settings
    monkeypatch.setattr(server, "mcp_manager", None)
    monkeypatch.setitem(server.LLM_SETTINGS, "video_gen_enabled", True)
    servers = servers_from_settings(server.LLM_SETTINGS)
    t = httpx.MockTransport(lambda req: httpx.Response(200, json={"data": [{"id": "q", "kind": "llm"}]}))
    asyncio.run(discovery.find("video", servers, transport=t))
    assert "video" not in server.build_registry(None, None).names()


def test_the_plugin_is_declared_with_its_evidence():
    from glyph.plugins import builtin
    from glyph.plugins.contract import RunFacts
    from glyph.plugins.video import PLUGIN
    assert PLUGIN in builtin.PLUGINS
    assert PLUGIN.name == "video" and PLUGIN.on_request == ("video",)

    def failing(f):
        return [n for n, check in PLUGIN.needs if not check(f)]
    assert failing(RunFacts())[0] == "video generation is not turned on"
    assert failing(RunFacts(video_gen_on=True, registered=frozenset({"video"}),
                            disabled_tools=frozenset({"video"}))) == [
        "the video tool is switched off for this project"]
    assert failing(RunFacts(video_gen_on=True)) == ["no model server offers a video model"]
    assert failing(RunFacts(video_gen_on=True, registered=frozenset({"video"}))) == []


async def test_facts_carry_the_switch():
    from glyph.plugins.facts import gather_run_facts

    class _Store:
        def list_skills(self):
            return []
    for on in (True, False):
        f = await gather_run_facts(None, _Store(), project_id="", session={},
                                   settings={"video_gen_enabled": on}, engine="", parts=0,
                                   has_root=False, spare_slots=0)
        assert f.video_gen_on is on
