"""The loop changes the image tool needs, tested on stand-in tools so they hold for ANY tool: its own
time bound, progress on its own row, a preview for the person only, and a generated file counting
as work."""
import asyncio
import json

from pydantic import BaseModel

from glyph import config
from glyph.agent import progress
from glyph.agent.events import ToolCallProgress
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import _dispatch, coarse_fingerprint, run_agent
from glyph.tools.base import Tool, ToolRegistry


class _NoArgs(BaseModel):
    pass


class _Sleeper(Tool):
    name = "sleeper"
    description = "sleeps"
    args_model = _NoArgs

    def __init__(self, seconds: float):
        self.seconds = seconds

    async def run(self, args):
        await asyncio.sleep(self.seconds)
        return {"ok": True}


class _Reporter(Tool):
    name = "reporter"
    description = "reports progress"
    args_model = _NoArgs

    async def run(self, args):
        progress.report("step 1/2")
        progress.report("step 2/2")
        return {"ok": True}


class ScriptedLLM:
    def __init__(self, turns):
        self.turns, self.calls = list(turns), 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        turn = self.turns[min(self.calls, len(self.turns) - 1)]
        self.calls += 1
        return turn


def _call(name: str, cid: str = "c1", args: str = "{}") -> AssistantTurn:
    return AssistantTurn(content="", tool_calls=[ToolCall(cid, name, args)])


# ── a tool's own bound ──────────────────────────────────────────────────────────────────────────

async def test_a_tool_with_its_own_bound_is_held_to_it_not_to_the_global_one(monkeypatch):
    monkeypatch.setattr(config, "TOOL_TIMEOUT", 0.05)
    tool = _Sleeper(0.2)
    tool.timeout_s = 2.0
    assert (await _dispatch(ToolRegistry([tool]), ToolCall("c1", "sleeper", "{}")))["ok"] is True


async def test_its_own_bound_still_bounds_it():
    tool = _Sleeper(2.0)
    tool.timeout_s = 0.1
    res = await _dispatch(ToolRegistry([tool]), ToolCall("c1", "sleeper", "{}"))
    assert res["ok"] is False and "timed out after 0.1s" in res["error"]


async def test_a_tool_without_one_keeps_the_global_bound(monkeypatch):
    monkeypatch.setattr(config, "TOOL_TIMEOUT", 0.05)
    res = await _dispatch(ToolRegistry([_Sleeper(0.5)]), ToolCall("c1", "sleeper", "{}"))
    assert res["ok"] is False and "timed out after 0.05s" in res["error"]


# ── progress on its own row ────────────────────────────────────────────────────────────────────

async def test_progress_reaches_the_row_of_the_call_that_reported_it():
    events: list = []
    await _dispatch(ToolRegistry([_Reporter()]), ToolCall("c7", "reporter", "{}"), emit=events.append)
    got = [(e.id, e.tool, e.text) for e in events if e.type == "tool_call_progress"]
    assert got == [("c7", "reporter", "step 1/2"), ("c7", "reporter", "step 2/2")]


def test_reporting_outside_a_run_is_a_no_op():
    progress.report("nobody is listening")


async def test_a_run_carries_progress_from_its_tools():
    events: list = []
    llm = ScriptedLLM([_call("reporter", "c9"), AssistantTurn(content="done", tool_calls=[])])
    await run_agent("go", llm, ToolRegistry([_Reporter()]), events.append, verify_before_done=False)
    assert [e.id for e in events if e.type == "tool_call_progress"] == ["c9", "c9"]


async def test_the_engine_neither_stores_progress_nor_trips_over_it(db, tmp_path):
    from glyph.agent.engine import Engine
    from glyph.knowledge.store import KnowledgeStore

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    llm = ScriptedLLM([_call("reporter", "c1"), AssistantTurn(content="done", tool_calls=[])])
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([_Reporter()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "go")
    await engine.resume()
    await engine.queue_idle()
    assert [r["tool"] for r in await db.get_tool_events("s1")] == ["reporter"]


# ── fix round 1: a sub-agent's progress must carry its delegation ────────────────────────────────

def test_progress_has_a_delegation_id_slot_the_emit_wrapper_can_stamp():
    """The engine's emit wrapper (engine.py ~2260) only stamps `delegation_id` on events that HAVE
    the attribute, and only while it is still None — reproduce that exact rule rather than just
    checking the field exists, since "has the field" and "gets stamped" are different claims."""
    event = ToolCallProgress(id="c1", tool="reporter", text="step 1/2")
    assert hasattr(event, "delegation_id") and event.delegation_id is None
    assert event.model_dump()["delegation_id"] is None

    current_delegation_id = "d1"
    if current_delegation_id and hasattr(event, "delegation_id") and \
            getattr(event, "delegation_id", "skip") is None:
        object.__setattr__(event, "delegation_id", current_delegation_id)
    assert event.delegation_id == "d1"
    assert event.model_dump()["delegation_id"] == "d1"


async def test_a_delegated_sub_agents_progress_is_marked_with_its_delegation(db, tmp_path):
    """The real path, not the rule reproduced in isolation: a `delegate` call spawns a sub-agent
    whose tool reports progress, and the ENGINE's own emit wrapper must stamp that event with the
    delegation's id — never leaving it to land, unmarked, on the orchestrator's own row."""
    from glyph.agent.engine import Engine
    from glyph.builtin.tools import DelegateTool
    from glyph.knowledge.store import KnowledgeStore

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    class _ByRun:
        """Each run from its own script: the delegate returns at once (background, 9/10), so the
        orchestrator's turns and the sub-agent's interleave."""
        def __init__(self):
            self.main = ScriptedLLM([_call("delegate", "c1", json.dumps({"task": "sub go"})),
                                     AssistantTurn(content="done", tool_calls=[])])
            self.sub = ScriptedLLM([_call("reporter", "c9"),
                                    AssistantTurn(content="done", tool_calls=[])])

        async def complete(self, messages, tools, **kw):
            first = next((m for m in messages if m.get("role") == "user"), {})
            run = self.sub if str(first.get("content", "")).strip() == "sub go" else self.main
            return await run.complete(messages, tools, **kw)

    llm = _ByRun()
    broadcast: list = []
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool(), _Reporter()]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=broadcast.append, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "go")
    await engine.resume()
    await engine.queue_idle()
    progress_events = [d for d in broadcast if d.get("type") == "tool_call_progress"]
    assert progress_events, "the sub-agent's reporter tool ran and should have emitted progress"
    assert all(d.get("delegation_id") for d in progress_events)


# ── a preview for the person only; a generated image is work ─────────────────────────────────────

PREVIEW = "UFJFVklFVy1CWVRFUw=="          # base64; the loop never decodes it


class _ImageArgs(BaseModel):
    action: str = ""
    path: str = ""


class _Maker(Tool):
    """Named `image` on purpose: the loop recognises work by tool NAME."""
    description = "stands in for the image tool"
    args_model = _ImageArgs

    def __init__(self, result: dict, name: str = "image"):
        self.result = result
        self.name = name

    async def run(self, args):
        return dict(self.result)


def _make(cid="c1", path="a.png"):
    return _call("image", cid, json.dumps({"action": "generate", "path": path}))


async def test_a_preview_reaches_the_person_and_never_the_model():
    events: list = []
    llm = ScriptedLLM([_make(), AssistantTurn(content="done", tool_calls=[])])
    messages = await run_agent("make it", llm, ToolRegistry([_Maker({"ok": True, "preview_b64": PREVIEW})]),
                               events.append, verify_before_done=False)
    assert [e.b64 for e in events if e.type == "screenshot"] == [PREVIEW]
    result = next(e for e in events if e.type == "tool_call_result")
    assert result.has_screenshot is True               # so the engine saves it under the call's id
    assert "preview_b64" not in result.result
    assert not any(isinstance(m.get("content"), list) for m in messages)
    assert PREVIEW not in json.dumps(messages)


async def test_a_screenshot_still_reaches_the_model():
    llm = ScriptedLLM([_make(), AssistantTurn(content="done", tool_calls=[])])
    messages = await run_agent("look", llm, ToolRegistry([_Maker({"ok": True, "screenshot_b64": PREVIEW})]),
                               lambda e: None, verify_before_done=False)
    assert any(isinstance(m.get("content"), list) for m in messages)


async def test_a_preview_never_lands_in_the_result_of_a_halted_run(monkeypatch):
    monkeypatch.setattr(config, "NOPROGRESS_STOP", 2)
    monkeypatch.setattr(config, "NOPROGRESS_NUDGE", 99)
    events: list = []
    failing = _Maker({"ok": False, "error": "provider down", "preview_b64": PREVIEW})
    turns = [_call("image", f"c{i}", json.dumps({"action": "generate", "path": "a.png", "n": i}))
             for i in range(6)]
    await run_agent("make it", ScriptedLLM(turns), ToolRegistry([failing]), events.append,
                    verify_before_done=False)
    assert any(e.type == "notice" and "Stopped" in e.message for e in events), "the halt path never ran"
    results = [e for e in events if e.type == "tool_call_result"]
    assert results and all("preview_b64" not in r.result for r in results)


async def test_a_generated_image_is_work_the_verifier_is_asked_about():
    judged: list = []

    async def verifier(messages, **kw):
        judged.append(1)
        return True, "looks right"

    llm = ScriptedLLM([_make(), AssistantTurn(content="done", tool_calls=[])])
    await run_agent("make a texture", llm, ToolRegistry([_Maker({"ok": True, "path": "a.png"})]),
                    lambda e: None, verify_before_done=True, verifier=verifier)
    assert judged == [1]


async def test_the_same_result_from_a_tool_of_another_name_is_not_counted():
    judged: list = []

    async def verifier(messages, **kw):
        judged.append(1)
        return True, ""

    llm = ScriptedLLM([_call("painter", "c1", "{}"), AssistantTurn(content="done", tool_calls=[])])
    await run_agent("x", llm, ToolRegistry([_Maker({"ok": True, "path": "a.png"}, name="painter")]),
                    lambda e: None, verify_before_done=True, verifier=verifier)
    assert judged == []


def test_each_image_is_its_own_action_to_the_stuck_counter():
    moss = coarse_fingerprint("image", json.dumps({"action": "generate", "path": "assets/moss.png"}))
    sky = coarse_fingerprint("image", json.dumps({"action": "generate", "path": "assets/sky.png"}))
    assert moss != sky
    assert moss == coarse_fingerprint(
        "image", json.dumps({"action": "generate", "path": "assets/moss.png", "prompt": "another"}))
