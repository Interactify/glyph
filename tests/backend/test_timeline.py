"""Full session rehydration: _persist writes the whole timeline (thoughts, reasoning, tool
calls with results, notices, screenshots) and get_timeline reads it back in order."""
import json

import glyph.persistence.screenshots as shots
from glyph.agent import events as ev
from glyph.agent.engine import Engine
from glyph.persistence.db import Database


def _eng(db):
    e = Engine.__new__(Engine)  # bypass __init__; _persist only needs .db
    e.db = db
    return e


async def _session(tmp_path, monkeypatch):
    monkeypatch.setattr(shots, "_ROOT", tmp_path / "shots")  # isolate screenshot files
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    return d


async def test_persist_builds_full_ordered_timeline(tmp_path, monkeypatch):
    d = await _session(tmp_path, monkeypatch)
    await d.add_message("u1", "s1", "user", "fix det", seq=await d.next_seq("s1"))
    events = [
        ev.ReasoningToken(delta="lad mig "),
        ev.ReasoningToken(delta="tænke"),
        ev.AssistantToken(delta="Jeg kører en test"),
        ev.ToolCallStart(id="t1", tool="shell", args_raw='{"command":"pytest"}'),
        ev.Screenshot(b64="aGk=", caption="forside"),  # base64("hi")
        ev.ToolCallResult(id="t1", tool="shell", ok=True,
                          summary="📷 pytest: 3 passed", result={"ok": True}, ms=1200),
        ev.Notice(message="🔍 Verificerer…"),
        ev.AssistantMessageComplete(content="Færdig — alt grønt.", reasoning="event-CoT"),
    ]
    await _eng(d)._persist("s1", events)

    tl = await d.get_timeline("s1")
    assert [(i["kind"], i.get("role") or i.get("tool")) for i in tl] == [
        ("message", "user"), ("message", "thought"), ("tool", "shell"),
        ("message", "note"), ("message", "assistant"),
    ]
    tool = next(i for i in tl if i["kind"] == "tool")
    assert tool["summary"] == "📷 pytest: 3 passed"
    assert tool["ms"] == 1200 and tool["has_screenshot"] == 1
    assert json.loads(tool["result_json"]) == {"ok": True}
    assert next(i for i in tl if i.get("role") == "thought")["content"] == "Jeg kører en test"
    # streamed reasoning wins over the (possibly empty) event field
    assert next(i for i in tl if i.get("role") == "assistant")["reasoning"] == "lad mig tænke"
    assert (tmp_path / "shots" / "s1" / "t1.png").read_bytes() == b"hi"


async def test_thoughts_excluded_from_model_history(tmp_path, monkeypatch):
    # note/thought rows must not pollute the LLM context on resume (only user/assistant do).
    d = await _session(tmp_path, monkeypatch)
    await _eng(d)._persist("s1", [
        ev.AssistantToken(delta="tænker højt"),
        ev.ToolCallStart(id="t1", tool="shell", args_raw="{}"),
        ev.ToolCallResult(id="t1", tool="shell", ok=True, summary="ok", result={"ok": True}),
        ev.Notice(message="en note"),
        ev.AssistantMessageComplete(content="svar"),
    ])
    roles = [m["role"] for m in await d.get_messages("s1")]
    assert "thought" in roles and "note" in roles          # persisted for the UI
    convo = [r for r in roles if r in ("user", "assistant")]
    assert convo == ["assistant"]                           # but only assistant feeds the model


async def test_knowledge_events_persist_as_learned_rows(tmp_path, monkeypatch):
    d = await _session(tmp_path, monkeypatch)
    await _eng(d)._persist("s1", [
        ev.KnowledgeUsed(skills=["git-flow"], memory=3),
        ev.KnowledgeLearned(skills=["ny-skill"], memory=["et faktum"]),
        ev.AssistantMessageComplete(content="ok"),
    ])
    learned = [i for i in await d.get_timeline("s1") if i.get("role") == "learned"]
    assert learned[0]["content"] == "Used: git-flow · 3 remembered facts"
    assert learned[1]["content"] == "Learned: ny-skill; et faktum"


async def test_next_seq_monotonic_across_tables(tmp_path, monkeypatch):
    d = await _session(tmp_path, monkeypatch)
    s1 = await d.next_seq("s1"); await d.add_message("m1", "s1", "user", "x", seq=s1)
    s2 = await d.next_seq("s1"); await d.add_tool_event("t1", "s1", "shell", "", "{}", True, seq=s2)
    s3 = await d.next_seq("s1")
    assert (s1, s2, s3) == (1, 2, 3)


async def test_delete_session_removes_screenshot_files(tmp_path, monkeypatch):
    d = await _session(tmp_path, monkeypatch)
    assert shots.save_screenshot("s1", "t1", "aGk=") is True
    assert (tmp_path / "shots" / "s1" / "t1.png").is_file()
    await d.delete_session("s1")
    assert not (tmp_path / "shots" / "s1").exists()
