"""The only honest asymmetry between this run and a person typing the command is that the user
cannot see it. The feed is the answer — so it has to carry the commands and the reasoning, not just
a spinner."""
import pytest

from glyph.persistence.db import Database


def test_the_buffer_is_capped_and_rehydratable():
    from glyph.improve import diagnose
    diagnose.clear_log("p1")
    for i in range(diagnose.LOG_CAP + 10):
        diagnose.log("p1", f"line {i}")
    lines = diagnose.log_lines("p1")
    assert len(lines) == diagnose.LOG_CAP
    assert lines[-1]["text"] == f"line {diagnose.LOG_CAP + 9}"
    assert lines[0]["text"] == "line 10"          # the oldest fell off, not the newest


def test_a_line_says_whether_the_run_is_still_going():
    from glyph.improve import diagnose
    diagnose.clear_log("p1")
    sent: list = []
    diagnose.log("p1", "working", broadcast=sent.append)
    diagnose.log("p1", "done", kind="success", live=False, broadcast=sent.append)
    assert [e["type"] for e in sent] == ["diagnose_progress", "diagnose_progress"]
    assert sent[0]["project_id"] == "p1" and sent[0]["live"] is True
    assert sent[1]["live"] is False and sent[1]["line"]["kind"] == "success"


def test_the_narrator_shows_the_commands_and_the_reasoning():
    from glyph.improve import diagnose
    diagnose.clear_log("p1")
    sent: list = []
    narrate = diagnose.narrator("p1", sent.append)
    narrate({"type": "tool_call_start", "tool": "shell",
             "args_raw": '{"command": "grep -rn prefix app/Providers"}'})
    narrate({"type": "assistant_message_complete",
             "content": "RouteServiceProvider wraps routes/api.php in ->prefix('api').",
             "internal": False})
    narrate({"type": "run_error", "message": "the model could not respond"})
    texts = [line["text"] for line in diagnose.log_lines("p1")]
    assert any("shell" in t and "grep -rn prefix" in t for t in texts)
    assert any("RouteServiceProvider" in t for t in texts)
    assert diagnose.log_lines("p1")[-1]["kind"] == "error"


def test_the_narrator_ignores_a_sub_agents_chatter_but_keeps_its_commands():
    """A delegated investigation's tool calls are what the user wants to watch. Its final message is
    a report to the orchestrator, not a finding — the orchestrator's own message is."""
    from glyph.improve import diagnose
    diagnose.clear_log("p1")
    narrate = diagnose.narrator("p1", None)
    narrate({"type": "assistant_message_complete", "content": "I looked into it.",
             "delegation_id": "abc", "internal": False})
    narrate({"type": "tool_call_start", "tool": "files", "args_raw": '{"path": "x"}',
             "delegation_id": "abc"})
    texts = [line["text"] for line in diagnose.log_lines("p1")]
    assert not any("I looked into it" in t for t in texts)
    assert any("files" in t for t in texts)


def test_the_narrator_never_raises_on_a_malformed_payload():
    """`emit()` always hands narrate a real dict today, so this is dormant — until a later task wires
    the narrator into a live emit() with less controlled input. The docstring's promise ("no risk of
    raising into a run") has to hold now, not just for the shapes exercised above."""
    from glyph.improve import diagnose
    diagnose.clear_log("p1")
    narrate = diagnose.narrator("p1", None)
    narrate(None)
    narrate("not a dict")
    narrate(object())
    assert diagnose.log_lines("p1") == []


async def test_the_integrations_endpoint_replays_the_feed(tmp_path, monkeypatch):
    from glyph import server
    from glyph.improve import diagnose
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "Media", root_dir="")
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    diagnose.clear_log("p1")
    diagnose.log("p1", "Diagnosing backend")
    try:
        res = await server.get_integrations("p1")
        assert [line["text"] for line in res["diagnose_log"]] == ["Diagnosing backend"]
    finally:
        await db.close()
