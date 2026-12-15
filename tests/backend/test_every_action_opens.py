"""Every action can be opened to see what ran and what happened.

What the backend owes that: a sub-agent's steps written when it finishes rather than up to an hour
later, a step's command kept even when a flush lands between its start and its result, a live step
saying it took a screenshot, and a check saying what it ran — not only its name.
"""
import json

from glyph.agent import events as ev
from glyph.agent.accept_runner import run_checks, run_project_regression
from glyph.agent.engine import Engine, should_flush_now
from glyph.persistence.db import Database
import glyph.persistence.screenshots as shots


def _eng(db):
    e = Engine.__new__(Engine)
    e.db = db
    return e


async def _session(tmp_path, monkeypatch):
    monkeypatch.setattr(shots, "_ROOT", tmp_path / "shots")
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    return d


def test_a_sub_agent_that_finishes_is_written_at_once():
    """Its thread is the only place its steps and report can be read, and it used to wait for the
    task boundary AFTER verification — 18 to 64 minutes on a real session, lost if the process died."""
    assert should_flush_now("delegation_complete", shot_seen=False) is True
    # One write per sub-agent: its ordinary steps still wait.
    assert should_flush_now("tool_call_result", shot_seen=False) is False


async def test_a_step_whose_start_and_result_land_in_different_flushes_keeps_its_command(tmp_path, monkeypatch):
    d = await _session(tmp_path, monkeypatch)
    e = _eng(d)
    carried: dict = {}
    await e._persist("s1", [ev.ToolCallStart(id="t1", tool="shell", args_raw='{"command": "npm test"}')],
                     start_args=carried)
    await e._persist("s1", [ev.ToolCallResult(id="t1", tool="shell", ok=True, summary="exit 0",
                                              result={"ok": True, "exit_code": 0, "stdout": "12 passed"})],
                     start_args=carried)
    row = (await d.get_tool_events("s1"))[0]
    assert json.loads(row["args_json"]) == {"command": "npm test"}
    assert carried == {}, "a written step's arguments are not held for the rest of the run"


async def test_the_run_hands_every_flush_the_same_carried_arguments():
    import inspect
    import re
    src = re.sub(r"\s+", " ", inspect.getsource(Engine._run))
    # (the carried stream buffers are held behaviourally: test_parallel_final_fixes'
    # test_a_run_flushing_mid_stream_keeps_the_siblings_thought_whole)
    assert "self._persist(item.session_id, new, start_args=_start_args" in src


async def test_a_live_step_says_it_took_a_screenshot():
    from glyph.agent.llm import AssistantTurn, ToolCall
    from glyph.agent.loop import run_agent
    from glyph.tools.base import Tool, ToolRegistry
    from pydantic import BaseModel

    class _A(BaseModel):
        action: str = ""

    class _Browser(Tool):
        name, description, args_model = "browser", "fake", _A

        async def run(self, args):
            return {"ok": True, "action_done": args.action, "screenshot_b64": "aGk="}

    turns = [AssistantTurn(content="", tool_calls=[ToolCall("c1", "browser", '{"action": "screenshot"}')])]

    class _LLM:
        async def complete(self, *a, **kw):
            return turns.pop(0) if turns else AssistantTurn(content="done", tool_calls=[])

    got = []
    await run_agent("x", _LLM(), ToolRegistry([_Browser()]), got.append, max_steps=0, verify_before_done=False)
    result = next(e for e in got if isinstance(e, ev.ToolCallResult))
    assert result.has_screenshot is True
    assert "screenshot_b64" not in result.result


async def test_a_check_records_what_it_ran(tmp_path):
    async def cmd(c):
        return (0, "ok") if "good" in c else (1, "boom")

    async def http(url):
        return 200
    (tmp_path / "index.html").write_text("<h1>x</h1>", encoding="utf-8")
    out = await run_checks(
        [{"type": "command", "cmd": "npm run good", "name": "g"},
         {"type": "command", "command": "npm run bad", "name": "b"},
         {"type": "file_exists", "path": "index.html"},
         {"type": "file_contains", "path": "index.html", "text": "x"},
         {"type": "http_ok", "url": "http://localhost:5173/"}],
        str(tmp_path), run_command=cmd, http_get=http)
    r = out["results"]
    assert r[0]["command"] == "npm run good", "a PASSING check names its command too"
    assert r[1]["command"] == "npm run bad"
    assert r[2]["path"] == "index.html" and r[3]["path"] == "index.html"
    assert r[4]["url"] == "http://localhost:5173/"


async def test_a_regression_check_records_what_it_ran():
    async def after(c):
        return (0, "") if c == "pytest" else (1, "failed")

    async def baseline(c):
        return (0, "")
    out = await run_project_regression([{"cmd": "pytest", "name": "tests"}, {"cmd": "npm test", "name": "js"}],
                                       run_after=after, run_baseline=baseline)
    assert [x["command"] for x in out["results"]] == ["pytest", "npm test"]


async def test_a_checklist_result_is_the_checklist_as_that_call_left_it():
    """The result was the tool's live list, and a result is written at a later flush: 142 of 229
    saved rows showed ticks from calls made after them, so an opened step said work was done that
    was not done yet."""
    from glyph.tools.checklist import ChecklistArgs, ChecklistTool
    t = ChecklistTool()
    first = await t.run(ChecklistArgs(steps=["a", "b", "c"]))
    second = await t.run(ChecklistArgs(done=0))
    await t.run(ChecklistArgs(done=1))
    assert [s["status"] for s in first["steps"]] == ["active", "pending", "pending"]
    assert [s["status"] for s in second["steps"]] == ["done", "active", "pending"]


def test_a_sub_agent_is_linked_to_the_plan_task_it_works_on():
    """A task guessed its sub-agent as whatever was running — the verifier, or a chat sub-agent —
    and showed their steps as its own. The worker and its verification now say which task."""
    import inspect
    import re
    src = re.sub(r"\s+", " ", inspect.getsource(Engine._run))
    assert "title=node.title, node_id=node.id)" in src
    # node_id=node.id is passed to multiple calls (runner, verifier, activities) followed by either
    # `,` (if more args follow) or `)` (if it's the last arg). Count tolerates added parameters.
    assert len(re.findall(r"node_id=node\.id[,)]", src)) >= 4, "the worker and every verifier call carry the task"
    assert "ev.DelegationStarted(id=did, employee=\"\", task=title or subtask, node_id=node_id," in src
    vsrc = re.sub(r"\s+", " ", inspect.getsource(Engine._make_verifier))
    assert "\"Verification\", emit, node_id=node_id," in vsrc      # its row, via _open_judge_row
    jsrc = re.sub(r"\s+", " ", inspect.getsource(Engine._open_judge_row))
    # `[,)]`: tolerates an added parameter after it (a second opinion's answer anchor), as above.
    assert re.search(r"title=title, seq=await self\.db\.next_seq\(session_id\), node_id=node_id, "
                     r"playbook=playbook[,)]", jsrc)
    assert "ev.DelegationStarted(id=did, employee=\"\", task=title, node_id=node_id," in jsrc


async def test_the_link_is_kept_and_read_back_on_reload(tmp_path):
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "T")
    await d.add_delegation("w1", "s1", None, "the whole prompt", title="Build the map", node_id="n7")
    await d.add_delegation("chat", "s1", None, "look something up")
    items = {i["id"]: i for i in await d.get_timeline("s1") if i["kind"] == "delegation"}
    assert items["w1"]["node_id"] == "n7"
    assert items["chat"]["node_id"] == ""


async def test_the_plan_tells_the_tab_the_moment_a_task_is_linked_to_its_sub_agent(tmp_path):
    """Written to disk right after the sub-agent returns, but broadcast only at the next status
    change — so for the whole verification the Plan tab did not know which sub-agent the task had."""
    from glyph.agent.plan_executor import execute_plan
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path))
    store.write_node("s", TaskNode(id="root", title="root", children=["a"]))
    store.write_node("s", TaskNode(id="a", title="A", parent="root"))
    order = []

    async def run_leaf(node, feedback, escalate=False):
        order.append("ran")
        return "d1", "done"

    async def verify_leaf(node, result):
        order.append("verify")
        return True, "ok"

    async def on_blocked(node, feedback):
        pass

    await execute_plan(store, "s", run_leaf, verify_leaf, on_blocked, lambda nid, st: None,
                       on_delegation_recorded=lambda nid: order.append(f"linked:{nid}"))
    assert order.index("linked:a") > order.index("ran")
    assert order.index("linked:a") < order.index("verify")


def test_every_write_of_a_run_carries_the_start_arguments():
    import inspect
    import re
    src = re.sub(r"\s+", " ", inspect.getsource(Engine._run))
    assert src.count("self._persist(") == src.count("start_args=_start_args")
