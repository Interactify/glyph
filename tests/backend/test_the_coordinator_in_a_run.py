"""The coordinator in a real walk (spec 2026-10-02 §2, §4): asked at every settle, before a blocked
task's card, when the person speaks and once at the end — and code keeps the guarantees."""
import asyncio
import re

import pytest

from glyph.agent import coordinator as co
from glyph.agent import events as ev
from glyph.agent.llm import AssistantTurn
from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base

LEAF_SAYS = ("Built it.\n\nREPORT\noutcome: done\nvalidation: ran the tests\nblockers: none\n"
             "follow-ups: none")
INSTRUCTION = "Put summary.py in lib/, where the check looks."


class _Leaf:
    """Every leaf answers with a report; the task each run was given is kept."""
    model = "m"

    def __init__(self):
        self.prompts: list[str] = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        self.prompts.append(next((str(m.get("content") or "") for m in messages
                                  if m.get("role") == "user"), ""))
        return AssistantTurn(content=LEAF_SAYS, tool_calls=[], usage={})

    def use_profile(self, name):
        pass


class _Writes(_Leaf):
    """A leaf that leaves a file behind, so the delivery census finds the plan produced something."""

    def __init__(self, work):
        super().__init__()
        self.work = work

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        (self.work / f"out{len(self.prompts)}.py").write_text("x = 1\n")
        return await super().complete(messages, tools, on_token, on_reasoning, should_stop, **kw)


def _the_coordinator(monkeypatch, decide, seen_kw=None):
    """The real Coordinator, RUN STATE and tools; only the model's turn is scripted: `decide(task,
    registry)` calls tools as a model would and returns its final text."""
    def _scripted(**kw):
        if seen_kw is not None:
            seen_kw.append(kw)

        async def _turn(task, registry, emit, history):
            text = await decide(task, registry)
            if text:
                emit(ev.AssistantMessageComplete(content=text))
        return _turn
    monkeypatch.setattr(co, "agent_turn", _scripted)


async def _call(registry, name, **args):
    t = registry.get(name)
    return await t.run(t.args_model(**args))


async def _walk(db, tmp_path, monkeypatch, *, ids=("a", "b"), reject=lambda nid, n: False,
                approvals=None, leaf=None, said=(), tree=None, factory=None, runs=1, between=None,
                on_engine=None):
    from glyph.agent.engine import Engine
    from glyph.knowledge.store import KnowledgeStore
    from glyph.server import LLM_SETTINGS, project_dir
    from glyph.tools.base import ToolRegistry

    work = tmp_path / "code"
    work.mkdir()
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))
    await db.set_session_brief("s1", "GOAL: a small shop library.")
    bp = BlueprintStore(resolve_blueprint_base(str(work), project_dir("p1"), "s1"))
    if tree is None:
        bp.write_node("s1", TaskNode(id="root", title="root", children=list(ids)))
        for i in ids:
            bp.write_node("s1", TaskNode(id=i, title=f"Task {i}", parent="root"))
    else:
        for n in tree:
            bp.write_node("s1", n)
    leaf = leaf or _Leaf()
    seen: list = []
    eng = Engine(db=db, llm_factory=factory or (lambda model=None: leaf),
                 registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                 store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                 broadcast=seen.append, llm_settings=LLM_SETTINGS, approvals=approvals,
                 verify_enabled=lambda: True)
    verdicts: dict[str, int] = {}

    async def verifier(history, *, task="", acceptance="", node_id="", **_):
        verdicts[node_id] = verdicts.get(node_id, 0) + 1
        if reject(node_id, verdicts[node_id]):
            return False, "REJECTED — lib/summary.py is missing"
        return True, "APPROVED"

    monkeypatch.setattr(eng, "_make_verifier", lambda *a, **k: verifier)
    eng.verdicts = verdicts
    if on_engine is not None:
        on_engine(eng)
    eng.start()
    for q in said:
        eng.say_to_running_plan("s1", q)
    for r in range(runs):
        if r and between is not None:
            between(eng, bp)
        await eng.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
        await eng.queue_idle(timeout=60)
    return eng, bp, seen, leaf


async def _rows(db, role):
    return [r["content"] for r in await db.get_messages("s1") if r["role"] == role]


def _cards(eng, nid):
    return list(eng._blocked_cards.values()).count(("s1", nid))


async def test_every_settle_and_the_end_get_a_turn_and_its_word_is_kept(db, tmp_path, monkeypatch):
    asked: list[str] = []

    async def decide(task, registry):
        asked.append(task)
        return "On course."

    _the_coordinator(monkeypatch, decide)
    await _walk(db, tmp_path, monkeypatch)
    events = [re.search(r"^## What just happened\n(.*)$", t, re.M).group(1) for t in asked]
    assert events == ['Task a "Task a" — done.', 'Task b "Task b" — done.',
                      "The walk has ended: every task is settled. Done this walk: 2; blocked: 0."]
    assert await _rows(db, "lead") == ["On course."] * 3


async def test_the_turn_runs_on_its_own_client_at_low_effort(db, tmp_path, monkeypatch):
    # Spec §2: the main model at reasoning effort "low" — on a client of its own, so the run's
    # effort is untouched.
    class _Client(_Leaf):
        def __init__(self):
            super().__init__()
            self.effort = None

        def set_effort(self, value):
            self.effort = value

    made: list[_Client] = []

    def factory(model=None):
        made.append(_Client())
        return made[-1]

    kws: list[dict] = []

    async def decide(task, registry):
        return ""

    _the_coordinator(monkeypatch, decide, seen_kw=kws)
    await _walk(db, tmp_path, monkeypatch, factory=factory)
    assert len(kws) == 1, "one coordinator per walk"
    coord_llm = kws[0]["llm"]
    assert coord_llm.effort == "low"
    assert [c for c in made if c is not coord_llm and c.effort == "low"] == [], \
        "no other client of the run was turned down"


async def test_a_blocked_task_is_revised_and_its_next_run_hears_the_instruction(db, tmp_path,
                                                                                monkeypatch):
    from glyph.agent.approval import ApprovalManager

    async def decide(task, registry):
        if 'Task a "Task a" — blocked.' in task:
            res = await _call(registry, "plan_revise_task", id="a", instruction=INSTRUCTION)
            assert res["ok"] is True, res
            return "Task a looked for the file in lib/; told it to put it there."
        return ""

    _the_coordinator(monkeypatch, decide)
    leaf = _Leaf()
    # Rejected until a run of it has been told the instruction — however many retries that took.
    told = lambda: any(INSTRUCTION in p for p in leaf.prompts)
    eng, bp, seen, leaf = await _walk(db, tmp_path, monkeypatch, approvals=ApprovalManager(), leaf=leaf,
                                      reject=lambda nid, n: nid == "a" and not told())
    a = bp.get_node("s1", "a")
    assert a.status == "done" and a.retry_note == ""
    # Said as what it is — a revision after a failed attempt, with why it failed — and said once.
    heard = [p for p in leaf.prompts if INSTRUCTION in p]
    assert len(heard) == 1
    assert ("[Glyph · coordinator_revision]\nGlyph's coordinator revised this task after its "
            "previous attempt failed:\nREJECTED — lib/summary.py is missing\n"
            f"For this attempt: {INSTRUCTION}") in heard[0]
    assert "PREVIOUS ATTEMPT FAILED — fix this:\n" + INSTRUCTION not in heard[0]
    assert _cards(eng, "a") == 0
    assert any(n.startswith("🧭 Glyph rewrote task 'Task a' (a) and put it back in line")
               for n in await _rows(db, "note"))


async def test_a_stopped_attempt_keeps_the_instruction_for_the_next_run(db, tmp_path, monkeypatch):
    # The instruction lives until an attempt that heard it is judged: a Stop is not a verdict.
    holder: dict = {}

    class _StopsFirst(_Leaf):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                           should_stop=None, **kw):
            out = await super().complete(messages, tools, on_token, on_reasoning, should_stop, **kw)
            if len(self.prompts) == 1:
                holder["eng"].request_stop("s1")           # the person presses Stop mid-task
            return out

    leaf = _StopsFirst()
    tree = [TaskNode(id="root", title="root", children=["a"]),
            TaskNode(id="a", title="Task a", parent="root", retry_note=INSTRUCTION,
                     retry_failed="the check found no lib/summary.py")]

    async def decide(task, registry):
        return ""

    _the_coordinator(monkeypatch, decide)
    seen_after_stop: dict = {}

    def between(eng, bp):
        n = bp.get_node("s1", "a")
        seen_after_stop["a"] = (n.status, n.retry_note)

    # Run 2: the first attempt is rejected once, so a retry shows the instruction is not said twice.
    eng, bp, seen, leaf = await _walk(db, tmp_path, monkeypatch, leaf=leaf, tree=tree, runs=2,
                                      between=between, reject=lambda nid, n: nid == "a" and n == 1,
                                      on_engine=lambda e: holder.update(eng=e))
    assert seen_after_stop["a"] == ("todo", INSTRUCTION)
    heard = [p for p in leaf.prompts if INSTRUCTION in p]
    assert len(heard) == 2, leaf.prompts                  # run 1's attempt and run 2's — once each
    retries = [p for p in leaf.prompts if "[Glyph · leaf_retry_feedback]" in p]
    assert len(retries) == 1 and INSTRUCTION not in retries[0]
    a = bp.get_node("s1", "a")
    assert a.status == "done" and a.retry_note == ""


async def test_a_blocked_task_left_alone_gets_its_card_as_before(db, tmp_path, monkeypatch):
    from glyph.agent.approval import ApprovalManager

    async def decide(task, registry):
        return "Task a needs you."

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, approvals=ApprovalManager(),
                                   reject=lambda nid, n: nid == "a")
    assert bp.get_node("s1", "a").status == "blocked" and _cards(eng, "a") == 1
    assert bp.get_node("s1", "b").status == "done"
    assert (await db.get_session("s1"))["status"] == "blocked"


async def test_ask_person_raises_the_card_once(db, tmp_path, monkeypatch):
    from glyph.agent.approval import ApprovalManager

    async def decide(task, registry):
        if 'Task a "Task a" — blocked.' in task:
            res = await _call(registry, "ask_person", task_id="a",
                              question="Should summary.py live in lib/ or next to cart.py?")
            assert res == {"ok": True, "asked": "decision card", "task_id": "a"}
        return ""

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, approvals=ApprovalManager(),
                                   reject=lambda nid, n: nid == "a")
    assert _cards(eng, "a") == 1
    cards = [e for e in seen if (e or {}).get("type") == "blocked_task"]
    assert len(cards) == 1 and "Should summary.py live in lib/" in cards[0]["feedback"]


async def test_every_turn_may_ask_the_person_again(db, tmp_path, monkeypatch):
    # The per-turn ask cap lives on the tool: the tools are built anew for every turn.
    results: list[dict] = []

    async def decide(task, registry):
        for _ in range(2):
            results.append(await _call(registry, "ask_person", question="Is the shop for one user?"))
        return ""

    _the_coordinator(monkeypatch, decide)
    from glyph.agent.approval import ApprovalManager
    await _walk(db, tmp_path, monkeypatch, approvals=ApprovalManager())
    assert len(results) == 6 and all(r.get("ok") for r in results), results


async def test_a_task_cancelled_after_its_card_settles_and_its_card_goes(db, tmp_path, monkeypatch):
    from glyph.agent.approval import ApprovalManager

    async def decide(task, registry):
        if 'Task b "Task b" — done.' in task:
            res = await _call(registry, "plan_cancel_task", id="a",
                              reason="Nothing in the plan needs a summary in lib/.")
            assert res["ok"] is True, res
        return ""

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, approvals=ApprovalManager(),
                                   leaf=_Writes(tmp_path / "code"), reject=lambda nid, n: nid == "a")
    a = bp.get_node("s1", "a")
    assert a.status == "cancelled" and a.cancel_reason == "Nothing in the plan needs a summary in lib/."
    assert _cards(eng, "a") == 0
    assert (await db.get_session("s1"))["status"] == "done"


async def test_a_cancel_that_completes_a_milestone_gets_it_judged_like_any_completion(
        db, tmp_path, monkeypatch):
    # The cancel rolls `m` up to done at a boundary that is not `a`'s own block: only the tool's
    # status hook announces it. Announced, it is owed its judgement from that moment (as a leaf's
    # done would make it) and the sweep judges it.
    from glyph.agent.approval import ApprovalManager
    at_c: dict = {}

    async def decide(task, registry):
        if 'Task b "Task b" — done.' in task:
            res = await _call(registry, "plan_cancel_task", id="a", reason="b covers it.")
            assert res["ok"] is True, res
        if 'Task c "Task c" — done.' in task:
            from glyph.server import project_dir
            s = BlueprintStore(resolve_blueprint_base(str(tmp_path / "code"), project_dir("p1"), "s1"))
            m = s.get_node("s1", "m")
            at_c["m"] = (m.status, m.unjudged)
        return ""

    _the_coordinator(monkeypatch, decide)
    tree = [TaskNode(id="root", title="root", children=["m", "c"]),
            TaskNode(id="m", title="Milestone", parent="root", acceptance="The shop sums up.",
                     children=["a", "b"]),
            TaskNode(id="a", title="Task a", parent="m"),
            TaskNode(id="b", title="Task b", parent="m"),
            TaskNode(id="c", title="Task c", parent="root")]
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, approvals=ApprovalManager(), tree=tree,
                                   leaf=_Writes(tmp_path / "code"), reject=lambda nid, n: nid == "a")
    # Owed its judgement from the moment it rolled up, exactly as a done leaf's roll-up makes it.
    assert at_c["m"] == ("done", "the run ended before it was judged")
    assert eng.verdicts.get("m") == 1, "and judged"
    assert bp.get_node("s1", "m").unjudged == ""
    assert (await db.get_session("s1"))["status"] == "done"


async def test_stop_plan_halts_after_the_task_and_says_why(db, tmp_path, monkeypatch):
    async def decide(task, registry):
        if 'Task a "Task a" — done.' in task:
            await _call(registry, "stop_plan", reason="the brief changed under the run")
            return "Stopping: the brief changed."
        return ""

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch)
    assert bp.get_node("s1", "a").status == "done" and bp.get_node("s1", "b").status == "todo"
    assert (await db.get_session("s1"))["status"] == "halted"
    assert ("⏹ Glyph stopped the plan: the brief changed under the run. Run the plan again to "
            "continue where it stopped.") in await _rows(db, "note")


async def test_a_blocked_task_whose_retries_are_spent_goes_to_the_person(db, tmp_path, monkeypatch):
    # A rewrite that leaves the task failing for the same reason changed nothing: the next one is
    # refused and the task is the person's (spec §2, and 2026-10-14's same-cause loop) — the walk
    # does not retry it without bound. Every attempt here is rejected for the same reason.
    from glyph.agent.approval import ApprovalManager
    from glyph.agent.coordinator_tools import PER_TASK_ACTIONS
    results: list[dict] = []

    async def decide(task, registry):
        if 'Task a "Task a" — blocked.' in task:
            results.append(await _call(registry, "plan_revise_task", id="a", instruction=INSTRUCTION))
        return ""

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, leaf = await _walk(db, tmp_path, monkeypatch, approvals=ApprovalManager(),
                                      reject=lambda nid, n: nid == "a")
    assert [r["ok"] for r in results] == [True, False]
    assert "same reason" in results[-1]["error"]
    assert bp.get_node("s1", "a").status == "blocked" and _cards(eng, "a") == 1
    # The last instruction was heard and judged: it is not handed to the next run again.
    assert bp.get_node("s1", "a").retry_note == ""
    assert (await db.get_session("s1"))["status"] == "blocked"


async def test_a_retry_from_the_card_counts_against_the_task_too(db, tmp_path, monkeypatch):
    # The person answers a's card with Retry while the walk runs; a runs again and blocks again.
    # That retry was one of the task's PER_TASK_ACTIONS: the coordinator has one revise left, not two.
    from glyph.agent.approval import ApprovalManager
    from glyph.server import project_dir
    results: list[dict] = []
    blocks = {"n": 0}

    async def decide(task, registry):
        if 'Task a "Task a" — blocked.' in task:
            blocks["n"] += 1
            if blocks["n"] > 1:
                results.append(await _call(registry, "plan_revise_task", id="a",
                                           instruction=INSTRUCTION))
        if 'Task b "Task b" — done.' in task:
            s = BlueprintStore(resolve_blueprint_base(str(tmp_path / "code"), project_dir("p1"), "s1"))
            s.set_status("s1", "a", "todo")                  # the card's Retry, as the server applies it
        return ""

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, approvals=ApprovalManager(),
                                   reject=lambda nid, n: nid == "a")
    assert [r["ok"] for r in results] == [True, False], results
    assert "already been revised or split 2 times" in results[-1]["error"]
    assert bp.get_node("s1", "a").status == "blocked"


class _Talks(_Leaf):
    def __init__(self, fail_first=False):
        super().__init__()
        self.fail_first, self.coordinator_calls = fail_first, 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        state = next((str(m.get("content") or "") for m in messages if m.get("role") == "user"
                      and str(m.get("content") or "").startswith("RUN STATE")), None)
        if state is None:
            return await super().complete(messages, tools, on_token, on_reasoning, should_stop, **kw)
        self.coordinator_calls += 1
        if self.fail_first and self.coordinator_calls == 1:
            raise RuntimeError("the model fell over")
        if "Hvordan går det?" in state:
            return AssistantTurn(content="Begge opgaver er i gang.", tool_calls=[], usage={})
        return AssistantTurn(content="Planen kører.", tool_calls=[], usage={})


@pytest.mark.real_coordinator
async def test_a_message_during_the_run_is_answered_by_the_coordinator_and_kept(db, tmp_path,
                                                                               monkeypatch):
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, leaf=_Talks(), said=["Hvordan går det?"])
    assert "Begge opgaver er i gang." in await _rows(db, "assistant")
    assert bp.get_node("s1", "b").status == "done", "and answering did not cost the run"


@pytest.mark.real_coordinator
async def test_a_turn_that_fell_over_is_asked_again_at_the_next_boundary(db, tmp_path, monkeypatch):
    talk = _Talks(fail_first=True)
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, leaf=talk, said=["Hvordan går det?"])
    assert talk.coordinator_calls >= 2
    assert "Begge opgaver er i gang." in await _rows(db, "assistant")


async def test_a_blocked_task_whose_turn_times_out_still_gets_its_card(db, tmp_path, monkeypatch):
    # Review Focus 1.
    from glyph.agent.approval import ApprovalManager
    monkeypatch.setattr(co, "TURN_TIMEOUT_S", 0.05)

    async def decide(task, registry):
        await asyncio.sleep(5)
        return "never said"

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, approvals=ApprovalManager(),
                                   reject=lambda nid, n: nid == "a")
    assert _cards(eng, "a") == 1
    assert any(n.startswith("⚠ Glyph could not look over 'Task a' (it took longer than 0.05 s)")
               for n in await _rows(db, "note"))
    assert bp.get_node("s1", "b").status == "done"


async def test_a_walk_that_ends_with_a_question_open_keeps_it_open_and_says_so(db, tmp_path,
                                                                               monkeypatch):
    # Review Focus 5.
    from glyph.agent.approval import ApprovalManager
    ends: list[str] = []

    async def decide(task, registry):
        if 'Task a "Task a" — blocked.' in task:
            await _call(registry, "ask_person", task_id="a", question="Should summary.py live in lib/?")
        if "## What just happened\nThe walk has ended" in task:
            ends.append(task)
        return ""

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, ids=("a",), approvals=ApprovalManager(),
                                   reject=lambda nid, n: True)
    assert len(ends) == 1
    assert "## Waiting on the person (a decision card is open)\n- a — Task a" in ends[0]
    assert "- Should summary.py live in lib/? (on task 'a')" in ends[0]
    assert _cards(eng, "a") == 1
    assert (await db.get_session("s1"))["status"] == "blocked"


# ── Fix round 1 ──────────────────────────────────────────────────────────────────────────────────

async def test_an_attempt_that_never_reached_its_model_keeps_the_instruction(db, tmp_path,
                                                                             monkeypatch):
    # The leaf's first run could not reach the model: that is no verdict on work that heard the
    # instruction, so the retry is told it again — and only a judged attempt settles it.
    class _Unreachable(_Leaf):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                           should_stop=None, **kw):
            out = await super().complete(messages, tools, on_token, on_reasoning, should_stop, **kw)
            if len(self.prompts) == 1:
                raise ConnectionRefusedError(61, "Connection refused")
            return out

    async def decide(task, registry):
        return ""

    _the_coordinator(monkeypatch, decide)
    leaf = _Unreachable()
    tree = [TaskNode(id="root", title="root", children=["a"]),
            TaskNode(id="a", title="Task a", parent="root", retry_note=INSTRUCTION)]
    eng, bp, seen, leaf = await _walk(db, tmp_path, monkeypatch, leaf=leaf, tree=tree)
    assert len(leaf.prompts) >= 2, leaf.prompts
    assert INSTRUCTION in leaf.prompts[0] and INSTRUCTION in leaf.prompts[1], leaf.prompts
    a = bp.get_node("s1", "a")
    assert a.status == "done" and a.retry_note == ""


async def test_a_message_the_end_turn_could_not_answer_is_answered_as_its_own_request(
        db, tmp_path, monkeypatch):
    # The walk is over when the end turn fails, so "the next boundary" would be a promise nobody
    # keeps: the message is queued as an ordinary request of the session and the Notice says so.
    runs: list[tuple[str, str]] = []

    def on_engine(e):
        orig = e._run

        async def _run(item):
            runs.append((item.run_mode, item.text))
            return await orig(item)
        e._run = _run

    holder: dict = {}

    async def decide(task, registry):
        if 'Task b "Task b" — done.' in task:
            await holder["eng"].user_said("s1", "p1", "Hvordan går det?")
        if "## The person said" in task:
            raise RuntimeError("the model fell over")
        return ""

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, leaf = await _walk(db, tmp_path, monkeypatch,
                                      on_engine=lambda e: (holder.update(eng=e), on_engine(e)))
    notes = await _rows(db, "note")
    end = [n for n in notes if n.startswith("⚠ Glyph could not look over the end of the walk")]
    assert end == ["⚠ Glyph could not look over the end of the walk (RuntimeError: the model fell "
                   "over) — the plan run has ended, so your message is answered as a request of its "
                   "own, next in this session's queue."], notes
    assert not any("the plan carries on" in n for n in end)
    assert runs == [("execute_plan", "Execute the plan."), ("normal", "Hvordan går det?")]
    users = [c for c in await _rows(db, "user") if c == "Hvordan går det?"]
    assert len(users) == 1, "said once in the conversation, not written again by the queue"


async def test_a_message_kept_when_the_end_turn_cannot_queue_it_says_so(db, tmp_path, monkeypatch):
    holder: dict = {}

    async def decide(task, registry):
        if 'Task b "Task b" — done.' in task:
            await holder["eng"].user_said("s1", "p1", "Hvordan går det?")
        if "## The person said" in task:
            raise RuntimeError("the model fell over")
        return ""

    def on_engine(e):
        holder["eng"] = e
        orig = e.enqueue

        async def _enqueue(session_id, project_id, text, **kw):
            if kw.get("run_mode", "normal") == "normal":
                raise RuntimeError("the queue is gone")
            return await orig(session_id, project_id, text, **kw)
        e.enqueue = _enqueue

    _the_coordinator(monkeypatch, decide)
    await _walk(db, tmp_path, monkeypatch, on_engine=on_engine)
    notes = await _rows(db, "note")
    assert ("⚠ Glyph could not look over the end of the walk (RuntimeError: the model fell over) — "
            "the plan run has ended and your message was not answered; please send it again.") in notes


async def test_work_added_at_the_last_boundary_runs_in_this_walk(db, tmp_path, monkeypatch):
    holder: dict = {}

    async def decide(task, registry):
        if 'Task b "Task b" — done.' in task:
            await holder["eng"].user_said("s1", "p1", "Add a README task, please.")
        if "## The person said" in task:
            res = await _call(registry, "plan_add_task", id="c", title="Task c")
            assert res["ok"] is True, res
            return "Added it."
        return ""

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, leaf = await _walk(db, tmp_path, monkeypatch, on_engine=lambda e: holder.update(eng=e))
    assert bp.get_node("s1", "c").status == "done"


async def test_a_stop_at_the_last_boundary_is_a_halt_with_its_reason(db, tmp_path, monkeypatch):
    holder: dict = {}

    async def decide(task, registry):
        if 'Task b "Task b" — done.' in task:
            await holder["eng"].user_said("s1", "p1", "Stop there.")
        if "## The person said" in task:
            await _call(registry, "stop_plan", reason="the person asked to stop")
            return "Stopping."
        return ""

    _the_coordinator(monkeypatch, decide)
    # A leaf that writes, so the delivery census has nothing to say about the status.
    await _walk(db, tmp_path, monkeypatch, leaf=_Writes(tmp_path / "code"),
                on_engine=lambda e: holder.update(eng=e))
    assert (await db.get_session("s1"))["status"] == "halted"
    assert ("⏹ Glyph stopped the plan: the person asked to stop. Run the plan again to continue "
            "where it stopped.") in await _rows(db, "note")


async def test_a_task_marked_done_during_its_turn_gets_no_card(db, tmp_path, monkeypatch):
    from glyph.agent.approval import ApprovalManager
    from glyph.server import project_dir

    async def decide(task, registry):
        if 'Task a "Task a" — blocked.' in task:
            s = BlueprintStore(resolve_blueprint_base(str(tmp_path / "code"), project_dir("p1"), "s1"))
            s.set_status("s1", "a", "done")                  # the person pressed Mark done meanwhile
        return ""

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, approvals=ApprovalManager(),
                                   reject=lambda nid, n: nid == "a")
    assert bp.get_node("s1", "a").status == "done"
    assert not [e for e in seen if (e or {}).get("type") == "blocked_task"]


async def test_after_a_stop_a_blocked_task_goes_straight_to_its_card(db, tmp_path, monkeypatch):
    # The coordinator stopped the plan at a split; the task then blocks on its way out. Nothing is
    # asked of a coordinator that has stopped: the task gets its card.
    from glyph import config
    from glyph.agent.approval import ApprovalManager
    kinds: list[str] = []

    class _Splits(_Leaf):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                           should_stop=None, **kw):
            await super().complete(messages, tools, on_token, on_reasoning, should_stop, **kw)
            return AssistantTurn(content=config.SPLIT_SENTINEL + " too big", tool_calls=[], usage={})

    async def decide(task, registry):
        m = re.search(r'^Task \S+ "(.*)" — (\w+)\.$', task, re.M)
        if m:
            kinds.append(m.group(2))
            if m.group(2) == "split":
                await _call(registry, "stop_plan", reason="it keeps outgrowing its context")
        return ""

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, ids=("a",), leaf=_Splits(),
                                   approvals=ApprovalManager())
    assert "split" in kinds and "blocked" not in kinds, kinds
    assert bp.get_node("s1", "a").status == "blocked" and _cards(eng, "a") == 1


async def test_a_message_that_arrives_during_the_end_turn_is_answered_as_its_own_request(
        db, tmp_path, monkeypatch):
    # Review Focus 4 at the end: the running turn does not answer it, and there is no next boundary.
    runs: list[tuple[str, str]] = []
    holder: dict = {}

    def on_engine(e):
        holder["eng"] = e
        orig = e._run

        async def _run(item):
            runs.append((item.run_mode, item.text))
            return await orig(item)
        e._run = _run

    async def decide(task, registry):
        if "## What just happened\nThe walk has ended" in task:
            await holder["eng"].user_said("s1", "p1", "One more thing?")
        return ""

    _the_coordinator(monkeypatch, decide)
    await _walk(db, tmp_path, monkeypatch, on_engine=on_engine)
    assert ("💬 Your message reached the plan after its last boundary — the plan run has ended, so "
            "your message is answered as a request of its own, next in this session's queue.") in \
        await _rows(db, "note")
    assert runs == [("execute_plan", "Execute the plan."), ("normal", "One more thing?")]
    assert [c for c in await _rows(db, "user") if c == "One more thing?"] == ["One more thing?"]


# ── Fix round 2 ──────────────────────────────────────────────────────────────────────────────────

def _recording_runs(runs, holder=None):
    def on_engine(e):
        if holder is not None:
            holder["eng"] = e
        orig = e._run

        async def _run(item):
            runs.append((item.run_mode, item.text))
            return await orig(item)
        e._run = _run
    return on_engine


async def test_a_message_that_lands_as_the_plan_mark_goes_is_still_answered(db, tmp_path, monkeypatch):
    # The last moment a message can reach the mailbox is the instant before the plan mark goes. It
    # is drained in the same step — nothing can slip in between and be dropped with the mailbox.
    runs: list = []
    holder: dict = {}

    class _Spy(set):
        fired = False

        def discard(self, sid):
            if sid == "s1" and sid in self and not _Spy.fired:
                _Spy.fired = True
                holder["eng"].say_to_running_plan("s1", "Typed at the very end.")
            return super().discard(sid)

    def on_engine(e):
        _recording_runs(runs, holder)(e)
        e._plan_sessions = _Spy()

    async def decide(task, registry):
        return ""

    _the_coordinator(monkeypatch, decide)
    await _walk(db, tmp_path, monkeypatch, on_engine=on_engine)
    assert runs == [("execute_plan", "Execute the plan."), ("normal", "Typed at the very end.")]
    assert ("💬 Your message reached the plan after its last boundary — the plan run has ended, so "
            "your message is answered as a request of its own, next in this session's queue.") in \
        await _rows(db, "note")


async def test_a_message_waiting_when_the_person_pressed_stop_is_said_unanswered(db, tmp_path,
                                                                                 monkeypatch):
    # Stop means stop: no new run is started for it, and the person is told plainly.
    runs: list = []
    holder: dict = {}

    class _StopsWithAMessage(_Leaf):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                           should_stop=None, **kw):
            out = await super().complete(messages, tools, on_token, on_reasoning, should_stop, **kw)
            if len(self.prompts) == 1:
                await holder["eng"].user_said("s1", "p1", "Hvordan går det?")
                holder["eng"].request_stop("s1")
            return out

    async def decide(task, registry):
        return ""

    _the_coordinator(monkeypatch, decide)
    await _walk(db, tmp_path, monkeypatch, leaf=_StopsWithAMessage(),
                on_engine=_recording_runs(runs, holder))
    assert runs == [("execute_plan", "Execute the plan.")]
    notes = await _rows(db, "note")
    assert ("💬 The run was stopped before your message was answered — send it again to have it "
            "answered.") in notes, notes
    assert not any("after its last boundary" in n for n in notes)


async def test_a_message_the_end_turn_gave_back_on_a_stop_is_said_unanswered(db, tmp_path,
                                                                             monkeypatch):
    # The end turn took the message, a Stop came while it ran, and the message went back: it did not
    # arrive "after the last boundary", and no run is started for it.
    runs: list = []
    holder: dict = {}

    async def decide(task, registry):
        if "## The person said" in task and "Nothing finished" in task:
            await holder["eng"].user_said("s1", "p1", "And the second thing?")
            return "First answered."
        if "## What just happened\nThe walk has ended" in task and "## The person said" in task:
            holder["eng"].request_stop("s1")
            return "too late"
        if 'Task b "Task b" — done.' in task:
            await holder["eng"].user_said("s1", "p1", "First thing?")
        return ""

    _the_coordinator(monkeypatch, decide)
    await _walk(db, tmp_path, monkeypatch, on_engine=_recording_runs(runs, holder))
    assert runs == [("execute_plan", "Execute the plan.")]
    notes = await _rows(db, "note")
    assert ("💬 The run was stopped before your message was answered — send it again to have it "
            "answered.") in notes, notes
    assert not any("after its last boundary" in n for n in notes)


async def test_a_pause_asked_for_in_a_run_that_halted_does_not_stop_the_next_run(db, tmp_path,
                                                                                 monkeypatch):
    # arm_pause_after_task: "disarmed automatically when it fires, so the next run is not stopped by
    # a stale request". A halt ended this run before the pause fired: the request does not outlive it.
    holder: dict = {}

    async def decide(task, registry):
        if 'Task a "Task a" — done.' in task:
            await holder["eng"].arm_pause_after_task("s1")
            await _call(registry, "stop_plan", reason="the brief changed under the run")
        return ""

    _the_coordinator(monkeypatch, decide)
    eng, bp, seen, _ = await _walk(db, tmp_path, monkeypatch, on_engine=lambda e: holder.update(eng=e))
    assert (await db.get_session("s1"))["status"] == "halted"
    assert eng.is_pause_armed("s1") is False


# ── what outlived the project lead: its notes, and an honest halt ─────────────────────────────────

async def test_the_coordinators_notes_survive_a_refresh(db, tmp_path):
    from glyph.agent.engine import Engine

    eng = Engine.__new__(Engine)
    eng.db = db
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await eng._persist("s1", [ev.LeadNote(comment="Third identical failure.", outcome="blocked",
                                          task="03a", halt=True)])
    lead = [r for r in await db.get_messages("s1") if r["role"] == "lead"]
    assert lead and "Third identical failure." in lead[0]["content"]


def test_a_halted_plan_does_not_report_itself_as_broken():
    from glyph.agent.engine import _plan_end_status
    assert _plan_end_status({"complete": True}) == "done"
    assert _plan_end_status({"complete": False, "paused": True}) == "paused"
    assert _plan_end_status({"complete": False, "halted": True}) == "halted"
    assert _plan_end_status({"complete": False}) == "blocked"


def test_a_halt_does_not_file_a_red_failure_notification():
    import inspect
    from glyph.agent import engine as eng_mod
    src = inspect.getsource(eng_mod)
    i = src.index('if (not summary["complete"] and not summary.get("paused")')
    assert 'not summary.get("halted")' in src[i:i + 200]
