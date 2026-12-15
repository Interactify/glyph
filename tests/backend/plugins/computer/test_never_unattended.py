"""Computer use never runs unattended: not through the tool, not through the approval backstop, and
not in the registry of a session nobody is watching."""
from __future__ import annotations

import pytest

from glyph.agent.approval import UNATTENDED_ANSWERS, ApprovalManager
from tests.backend.plugins.computer.harness import Rig


async def test_an_unattended_call_is_refused_with_a_notice_and_no_card():
    rig = Rig()
    try:
        tool = rig.tool("s1", attended=False)
        res = await rig.call(tool, action="open", app="Calculator")
        assert res["ok"] is False
        notices = rig.of("notice")
        assert notices and notices[0]["message"].startswith("⛔ refused to operate an app")
        assert rig.of("app_access_requested") == []
        assert rig.state.calls == []
        assert rig.daemon_calls == 0 and rig.managers == []      # the driver was never reached
    finally:
        await rig.close()


async def test_an_unbound_tool_refuses():
    from glyph.plugins.computer.control import Controller
    from glyph.plugins.computer.tool import ComputerTool
    tool = ComputerTool(Controller(manager_factory=None, ensure_daemon=None))
    res = await tool.run(tool.args_model(action="open", app="Calculator"))
    assert res["ok"] is False and "not available" in res["error"]


async def test_the_backstop_answers_an_app_card_no():
    assert UNATTENDED_ANSWERS["app_access_requested"] is False
    am = ApprovalManager(unattended=lambda s: True)
    am.note_prompt({"id": "c1", "type": "app_access_requested", "session_id": "s1"})
    assert await am.request("c1") is False


@pytest.mark.parametrize("kind, unattended", [("scheduled", False), ("normal", True),
                                              ("ideas", False)])
async def test_the_engine_registry_leaves_it_out(db, tmp_path, monkeypatch, kind, unattended):
    """Through the engine's real registry path, with the driver 'installed' and a controller on
    the host: a session nobody is watching, or of a kind that may not act, has no `computer`."""
    from glyph import server
    from glyph.agent.engine import Engine
    from glyph.knowledge.store import KnowledgeStore
    from glyph.plugins.computer import driver
    from glyph.plugins.computer.control import Controller

    monkeypatch.setattr(driver, "installed", lambda: True)
    monkeypatch.setattr(server, "computer_controller",
                        Controller(manager_factory=None, ensure_daemon=None))
    monkeypatch.setattr(server, "mcp_manager", None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one", kind=kind)
    eng = Engine(db=db, llm_factory=lambda model=None: None,
                 registry_factory=server.build_registry,
                 store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
                 broadcast=lambda e: None, llm_settings=server.LLM_SETTINGS)
    await eng.load_unattended()
    if unattended:
        await eng.set_unattended("s1", True)
    _facts, reg = await eng.facts_and_registry("s1", project_id="p1", task_text="open Calculator",
                                               track=False)
    assert "computer" not in reg.names()
    # and the same path, for a normal attended session, does have it
    await db.create_session("s2", "p1", "two", kind="normal")
    _facts, reg2 = await eng.facts_and_registry("s2", project_id="p1", task_text="x", track=False)
    assert "computer" in reg2.names()
