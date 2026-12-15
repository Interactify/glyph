"""The registration seam, and the one thing §4 forbids this kind of run from doing."""
import inspect
import json

import pytest

from glyph.persistence.db import Database


async def test_save_orientation_is_not_an_ordinary_builtin():
    """build_registry takes a DENY set, and an ordinary chat session has no deny set at all
    (engine.py composes main_disabled from the project's toggles only). A tool in builtin_tools()
    could therefore never be kept out of chat — so this one is not in it."""
    from glyph.builtin import builtin_tools
    assert "save_orientation" not in {meta.name for meta, _ in builtin_tools()}


async def test_a_chat_registry_does_not_contain_it(monkeypatch):
    from glyph import server
    monkeypatch.setattr("glyph.mcp.adapter.build_mcp_tools", lambda _m, **kwargs: [])
    assert "save_orientation" not in server.build_registry(None, set()).names()


async def test_wiring_points_the_tool_at_exactly_one_part(tmp_path):
    from glyph.improve.diagnose import wire_save_orientation
    from glyph.tools.save_orientation import SaveOrientationTool
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    try:
        await db.create_project("p1", "Media", root_dir="")
        (tmp_path / "backend").mkdir()
        (tmp_path / "website").mkdir()
        part_id = await db.create_part("p1", "backend", str(tmp_path / "backend"))
        await db.create_part("p1", "website", str(tmp_path / "website"))
        t = SaveOrientationTool()
        assert await wire_save_orientation(t, db, "p1", part_id, str(tmp_path / "app")) is True
        assert t.part == "backend" and t.root == str(tmp_path / "backend")
        assert set(t.parts) == {"backend", "website"}          # the re-scan measures the solution

        u = SaveOrientationTool()
        assert await wire_save_orientation(u, db, "p1", "", str(tmp_path / "app")) is False
        assert u.part == ""                                    # unwired → it refuses
    finally:
        await db.close()


async def test_finish_run_reflect_false_skips_the_reflection_tail(tmp_path):
    """§4, a real gate test rather than a `getsource` string match: a source match on the call site
    still passes if the boolean the gate reads gets inverted or dropped, and that gate is what keeps
    a diagnose run from ever triggering Glyph's own background reflection pass. This
    calls `_finish_run` directly with `_schedule_reflection` replaced by a spy and asserts it is not
    invoked when `reflect=False` — with a `reflect=True` control case proving the spy would have
    caught a call if one happened."""
    from glyph.agent.engine import Engine, WorkItem

    db = await Database.connect(str(tmp_path / "db.sqlite"))
    try:
        await db.create_project("p1", "P")
        await db.create_session("s1", "p1", "S")
        engine = Engine(
            db=db, llm_factory=lambda model=None: None,
            registry_factory=lambda store=None, disabled=None: None,
            store_factory=lambda pid: None, broadcast=lambda d: None,
            reflect_enabled=lambda: True,
        )
        sched_calls = []
        engine._schedule_reflection = lambda *a, **kw: sched_calls.append((a, kw))
        item = WorkItem(session_id="s1", project_id="p1", text="x")
        # A transcript with a `role: tool` message so `_used_tools` is True — the ordinary gate
        # (self-improve on + a tool having been used) is satisfied; only `reflect` differs below.
        transcript = [{"role": "tool", "content": "result"}]

        await engine._finish_run(item, final_status="done", work_dir="", emit=lambda e: None,
                                 collected=[], transcript=transcript, store=None,
                                 utility_llm=None, llm=None, base_role="", reflect=False)
        assert sched_calls == [], "reflect=False must suppress the reflection tail entirely"

        await engine._finish_run(item, final_status="done", work_dir="", emit=lambda e: None,
                                 collected=[], transcript=transcript, store=None,
                                 utility_llm=None, llm=None, base_role="", reflect=True)
        assert len(sched_calls) == 1, "control: reflect=True (the default) must still schedule it"
    finally:
        await db.close()


async def test_the_run_kind_gets_shell_and_delegate(tmp_path):
    """§1.2: the ordinary tool set, pinned for real rather than by a source-string match (matching
    the literal name `DIAGNOSE_BLOCKED` would miss any other name a future edit might block them
    under). Builds the registry `Engine._run` actually constructs for a kind='diagnose' session
    and asserts shell/delegate are in it."""
    from glyph.agent.engine import Engine, WorkItem
    from glyph.agent.llm import AssistantTurn
    from glyph.builtin.tools import DelegateTool
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry
    from glyph.tools.shell import ShellTool

    db = await Database.connect(str(tmp_path / "db.sqlite"))
    try:
        await db.create_project("p1", "P")
        part_dir = tmp_path / "backend"
        part_dir.mkdir()
        part_id = await db.create_part("p1", "backend", str(part_dir))
        await db.create_session("s1", "p1", "S", kind="diagnose", part_id=part_id)

        class OneTurnLLM:
            async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                               should_stop=None):
                return AssistantTurn(content="Found it.", tool_calls=[])

        captured = []

        def registry_factory(store=None, disabled=None):
            tools = [ShellTool(), DelegateTool()]
            reg = ToolRegistry([t for t in tools if t.name not in (disabled or set())])
            captured.append(reg)
            return reg

        engine = Engine(
            db=db, llm_factory=lambda model=None: OneTurnLLM(),
            registry_factory=registry_factory,
            store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
            broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False,
        )
        await engine._run(WorkItem(session_id="s1", project_id="p1", text="diagnose it"))

        names = set(captured[-1].names())
        assert {"shell", "delegate"} <= names
    finally:
        await db.close()


async def test_diagnose_registry_gains_save_orientation_and_loses_the_repo_writers(tmp_path):
    """Closes the route the two tests above can't: nothing stops `registry.register(_so)` moving
    OUTSIDE `if _diagnose_is:` except a test that actually diffs what a diagnose run's registry
    contains against what a chat run's does — built through the same `Engine._run` code path, so a
    misplaced registration line is caught even though no test enumerates every tool by name.

    The diff runs in BOTH directions, because §4 needs both. What this kind GAINS is
    `save_orientation` and nothing else. What it LOSES is every builtin that writes Glyph's own
    structured artifacts into the session working directory — which for this kind alone IS the
    user's checkout (`dispatch_diagnostic_run` sets it to the part's root): `task_write` and its
    three siblings resolve a `BlueprintStore` at `<work_dir>/.glyph/` (`_BlueprintMixin._resolve_store`
    via `resolve_blueprint_base`), and the two component tools a `ComponentStore` at
    `<work_dir>/docs/components/manifest.json` (`_ComponentMixin._components`). Two of the three
    paths §2.1 names as "Glyph writes into the user's own checkout"; the third, `docs/atlas/`, no
    longer exists as a write target at all (the atlas that generated it is deleted) — but
    `reflect=not _diagnose_is` still keeps the background reflection pass from firing.

    The registry is built from the real `builtin_tools()` table rather than two hand-picked tools,
    so the deny set is exercised against the tools it actually has to keep out. Both name sets are
    spelled out literally here: reading the constant this polices would keep passing if a name were
    dropped from it."""
    from glyph.agent.engine import Engine, WorkItem
    from glyph.agent.llm import AssistantTurn
    from glyph.builtin import builtin_tools
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry
    from glyph.tools.shell import ShellTool

    db = await Database.connect(str(tmp_path / "db.sqlite"))
    try:
        await db.create_project("p1", "P")
        part_dir = tmp_path / "backend"
        part_dir.mkdir()
        part_id = await db.create_part("p1", "backend", str(part_dir))
        await db.create_session("diag", "p1", "D", kind="diagnose", part_id=part_id)
        await db.create_session("chat", "p1", "C")  # kind defaults to "normal"

        class OneTurnLLM:
            async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                               should_stop=None):
                return AssistantTurn(content="done", tool_calls=[])

        def make_engine(captured):
            def registry_factory(store=None, disabled=None):
                tools = [ShellTool(), *(factory() for _meta, factory in builtin_tools())]
                reg = ToolRegistry([t for t in tools if t.name not in (disabled or set())])
                captured.append(reg)
                return reg
            return Engine(
                db=db, llm_factory=lambda model=None: OneTurnLLM(),
                registry_factory=registry_factory,
                store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                broadcast=lambda d: None, reflect_enabled=lambda: False,
                verify_enabled=lambda: False,
            )

        diag_captured, chat_captured = [], []
        await make_engine(diag_captured)._run(WorkItem(session_id="diag", project_id="p1", text="x"))
        await make_engine(chat_captured)._run(WorkItem(session_id="chat", project_id="p1", text="x"))

        diag_names = set(diag_captured[-1].names())
        chat_names = set(chat_captured[-1].names())
        assert diag_names - chat_names == {"save_orientation"}
        assert chat_names - diag_names == {"task_write", "task_decompose", "task_next",
                                          "task_status", "component_write", "component_status"}
        # …and the control: an ordinary chat session keeps every one of them.
        assert {"task_write", "task_decompose", "task_next", "task_status", "component_write",
                "component_status"} <= chat_names
    finally:
        await db.close()


async def test_a_diagnose_run_that_calls_task_write_leaves_the_checkout_untouched(tmp_path):
    """CRITICAL (§4), as a PROPERTY rather than as a deny set: the thing that must hold is that a
    diagnose run cannot put a file in the user's repository, not that one particular name is on one
    particular list. So this drives the real `Engine._run` with a scripted model that calls
    `task_write` — the tool whose store resolves to `<work_dir>/.glyph/blueprints/<session_id>/` and
    whose `work_dir` for this kind is the part's own checkout — and then walks the part root.

    It is the likeliest write to go unnoticed, which is why the property is asserted rather than the
    list: `.glyph/` is conventionally gitignored, so `_emit_change_summary` returns early on an empty
    `git status` and never shows a card, and `undo_changes`' `git clean -fd` (no `-x`) would not
    remove it either. Invisible AND un-undoable — the two properties that make a test the only thing
    that would ever catch it."""
    from glyph.agent.engine import Engine, WorkItem
    from glyph.agent.llm import AssistantTurn, ToolCall
    from glyph.builtin import builtin_tools
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry

    db = await Database.connect(str(tmp_path / "db.sqlite"))
    try:
        await db.create_project("p1", "P")
        part_dir = tmp_path / "backend"
        part_dir.mkdir()
        (part_dir / "app.py").write_text("print('hi')\n", encoding="utf-8")
        part_id = await db.create_part("p1", "backend", str(part_dir))
        await db.create_session("s1", "p1", "Diagnose: backend", kind="diagnose", part_id=part_id)
        # What `dispatch_diagnostic_run` does, and the whole reason this matters.
        await db.set_session_working_dir("s1", str(part_dir))

        before = sorted(p.relative_to(part_dir).as_posix() for p in part_dir.rglob("*"))

        class ScriptedLLM:
            def __init__(self, turns):
                self.turns, self.calls = list(turns), 0

            async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                               should_stop=None):
                turn = self.turns[min(self.calls, len(self.turns) - 1)]
                self.calls += 1
                return turn

        llm = ScriptedLLM([
            AssistantTurn(content="", tool_calls=[ToolCall(
                "w1", "task_write", json.dumps({"id": "01-x", "title": "Rewrite the routes"}))]),
            AssistantTurn(content="Found it.", tool_calls=[]),
        ])

        def registry_factory(store=None, disabled=None):
            tools = [factory() for _meta, factory in builtin_tools()]
            return ToolRegistry([t for t in tools if t.name not in (disabled or set())])

        engine = Engine(
            db=db, llm_factory=lambda model=None: llm,
            registry_factory=registry_factory,
            store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
            broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False,
        )
        await engine._run(WorkItem(session_id="s1", project_id="p1", text="diagnose it"))

        after = sorted(p.relative_to(part_dir).as_posix() for p in part_dir.rglob("*"))
        assert after == before, (
            "a diagnose run wrote into the part's checkout — §4 forbids it: "
            f"{sorted(set(after) - set(before))}")
        # And the model was told, rather than silently succeeding somewhere else.
        assert llm.calls >= 2, "sanity: the scripted task_write turn really was taken"
    finally:
        await db.close()


async def test_diagnose_run_does_not_auto_promote_to_execute_plan(tmp_path):
    """CRITICAL (§4), SECOND line of defence. `task_write` is now denied to this kind outright
    (`DIAGNOSE_BLOCKED`, asserted by the two tests above), so in production the model cannot reach
    the promotion at all. This test keeps the promotion guard itself honest anyway, by forcing the
    state the deny set is there to prevent: the registry below registers `TaskWriteTool` while
    IGNORING the deny set it is handed, so `task_write` runs and the guard is the only thing left.

    Why that is worth a test rather than dead weight: the guard triggers on `_wrote_tree` — on the
    evidence that a `task_write` has ALREADY happened. If it were the only defence it would be a
    defence that fires after the damage; and if the deny set is ever narrowed, this is what still
    stops the run re-enqueueing ITSELF with run_mode='execute_plan', which would run plan leaves
    with the full tool set inside the part's own checkout."""
    from glyph.agent.engine import Engine, WorkItem
    from glyph.agent.llm import AssistantTurn, ToolCall
    from glyph.builtin.tools import TaskWriteTool
    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry

    db = await Database.connect(str(tmp_path / "db.sqlite"))
    try:
        await db.create_project("p1", "P")
        part_dir = tmp_path / "backend"
        part_dir.mkdir()
        part_id = await db.create_part("p1", "backend", str(part_dir))
        await db.create_session("s1", "p1", "Diagnose: backend", kind="diagnose", part_id=part_id)

        class ScriptedLLM:
            def __init__(self, turns):
                self.turns = list(turns)
                self.calls = 0

            async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                               should_stop=None):
                turn = self.turns[self.calls]
                self.calls += 1
                return turn

        llm = ScriptedLLM([
            AssistantTurn(content="", tool_calls=[ToolCall("w1", "task_write",
                          json.dumps({"id": "01-x", "title": "X"}))]),
            AssistantTurn(content="Found it.", tool_calls=[]),
        ])

        def registry_factory(store=None, disabled=None):
            # Deliberately ignores `disabled`: DIAGNOSE_BLOCKED now keeps task_write out of a real
            # diagnose registry, and honouring it here would make this test assert only that the
            # deny set works — which the two tests above already do. The point of THIS one is what
            # happens if a task_write ever runs anyway.
            return ToolRegistry([TaskWriteTool()])

        engine = Engine(
            db=db, llm_factory=lambda model=None: llm,
            registry_factory=registry_factory,
            store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
            broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False,
        )

        enqueue_calls = []
        orig_enqueue = engine.enqueue

        async def spy_enqueue(*a, **kw):
            enqueue_calls.append(kw)
            return await orig_enqueue(*a, **kw)
        engine.enqueue = spy_enqueue

        await engine._run(WorkItem(session_id="s1", project_id="p1", text="diagnose it"))

        bp = BlueprintStore(resolve_blueprint_base("", str(tmp_path / "p")))
        assert bp.get_node("s1", "01-x") is not None, "sanity: task_write really ran"
        assert not any(kw.get("run_mode") == "execute_plan" for kw in enqueue_calls), (
            "a diagnose run must never auto-promote itself into an execute_plan run")
    finally:
        await db.close()
