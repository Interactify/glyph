"""A project's memory can be switched off: Glyph then neither uses nor saves its facts, the person can
still clean them up, and nothing Glyph says reads as "saved" when it was not."""
import os

import pytest
from fastapi.testclient import TestClient

from glyph import server
from glyph.agent.llm import AssistantTurn
from glyph.knowledge.curator import reflect_and_save
from glyph.knowledge.store import KnowledgeStore
from glyph.tools.remember import RememberArgs, RememberTool


@pytest.fixture
def store(tmp_path):
    return KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))


def test_memory_is_on_by_default(store):
    assert store.project_memory_enabled is True


def test_off_leaves_project_facts_out_of_the_prompt(store):
    store.append_memory("P fact", "project")
    store.append_memory("G fact", "global")
    store.set_project_memory(False)
    ctx = store.render_context()
    assert "G fact" in ctx and "P fact" not in ctx
    assert store.context_facts()[1] == 1


def test_off_refuses_a_glyph_write(store):
    store.set_project_memory(False)
    assert store.append_memory("new", "project") is False
    assert "new" not in store.read_memory()["project"]
    assert store.append_memory("g2", "global") is True


def test_off_refuses_a_glyph_replacement(store):
    store.append_memory("Port is 3000", "project")
    store.set_project_memory(False)
    assert store.replace_memory("Port is 3000", "Port is 4000", "project") is False
    assert store.read_memory()["project"] == ["Port is 3000"]


def test_the_person_may_still_edit_while_off(store):
    store.set_project_memory(False)
    assert store.append_memory("mine", "project", by_person=True) is True
    assert "mine" in store.read_memory()["project"]


def test_switching_back_on_restores_the_facts(store, tmp_path):
    store.append_memory("P fact", "project")
    store.set_project_memory(False)
    store.set_project_memory(True)
    assert "P fact" in store.render_context()
    assert not (tmp_path / "p" / "memory.off").exists()


async def test_remember_says_memory_is_off(store):
    store.set_project_memory(False)
    out = await RememberTool(store).run(RememberArgs(rule="x"))
    assert out["ok"] is False
    assert "memory is off for this project" in out["error"]
    out = await RememberTool(store).run(RememberArgs(rule="y", scope="global"))
    assert out["ok"] is True


class _OneShot:
    def __init__(self, content):
        self.content = content

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        return AssistantTurn(content=self.content, tool_calls=[])


async def test_curator_saves_no_project_fact_while_off(store):
    store.set_project_memory(False)
    reply = '{"skills":[],"memory":[{"fact":"Prod host is web1.example.com","tier":"project"}]}'
    saved = await reflect_and_save([{"role": "user", "content": "x"}], _OneShot(reply), store)
    assert store.read_memory()["project"] == []
    assert saved["memory"] == []


@pytest.fixture
def api_store(monkeypatch, tmp_path):
    home = str(tmp_path / "home")
    monkeypatch.setattr(server.config, "GLYPH_HOME", home)
    monkeypatch.setattr(server.config, "GLOBAL_DIR", home)
    return KnowledgeStore(home, os.path.join(home, "projects", "p1"))


def test_knowledge_api_reports_and_sets_the_switch(api_store):
    client = TestClient(server.app)
    assert client.get("/api/knowledge", params={"project_id": "p1"}).json()["memory_enabled"] is True
    res = client.put("/api/projects/p1/memory", json={"enabled": False}).json()
    assert res == {"ok": True, "memory_enabled": False}
    assert client.get("/api/knowledge", params={"project_id": "p1"}).json()["memory_enabled"] is False
    assert api_store.project_memory_enabled is False


def test_memory_panel_edit_works_while_off(api_store):
    api_store.append_memory("old fact", "project")
    api_store.set_project_memory(False)
    client = TestClient(server.app)
    client.put("/api/memory", json={"old_fact": "old fact", "new_fact": "new fact",
                                    "tier": "project", "project_id": "p1"})
    assert api_store.read_memory()["project"] == ["new fact"]


class _Capturing:
    def __init__(self):
        self.messages = None

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.messages = messages
        return AssistantTurn(content='{"skills":[],"memory":[]}', tool_calls=[])


async def test_curator_is_not_shown_project_facts_while_off(store):
    store.append_memory("Secret project fact", "project")
    store.set_project_memory(False)
    llm = _Capturing()
    await reflect_and_save([{"role": "user", "content": "x"}], llm, store)
    assert not any("Secret project fact" in (m.get("content") or "") for m in llm.messages)


# ---- the final review's findings -------------------------------------------------------------

def test_glyph_memory_off_sends_the_switch(monkeypatch, capsys):
    """`glyph memory off` must switch memory off — it once fell through to listing the facts."""
    import httpx
    from glyph import cli
    from tests.backend.test_cli import _stub_client
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json
        calls.append((request.method, request.url.path, request.content and _json.loads(request.content)))
        return httpx.Response(200, json={"ok": True, "memory_enabled": False})

    _stub_client(monkeypatch, handler)
    args = cli.build_parser().parse_args(["memory", "off", "--project", "p1"])
    args.func(args)
    assert calls == [("PUT", "/api/projects/p1/memory", {"enabled": False})]
    assert "project memory off" in capsys.readouterr().out


async def test_remember_tells_the_model_not_to_save_it_globally_instead(store):
    """A weak model refused on the project tier retries with scope=global, which would carry the
    rule into this project (and every other) after all."""
    store.set_project_memory(False)
    out = await RememberTool(store).run(RememberArgs(rule="x"))
    assert "scope=global" in out["error"] and "tell the person" in out["error"].lower()


async def test_start_over_keeps_the_memory_switch(tmp_path):
    """The switch is the person's decision; a reset of what Glyph LEARNED must not undo it."""
    from glyph.persistence.reset import _clear_project_dir
    pdir = tmp_path / "p"
    s = KnowledgeStore(str(tmp_path / "g"), str(pdir))
    s.append_memory("a fact", "project")
    s.set_project_memory(False)
    removed, failed = _clear_project_dir(str(pdir))
    assert not (pdir / "MEMORY.md").exists()
    assert s.project_memory_enabled is False
    assert "memory.off" not in removed and failed == []
