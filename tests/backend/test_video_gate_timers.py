"""A chat call queued at the video gate is never counted by a timeout, watchdog or stuck detector.

A `full` video holds its model server ~6 minutes. Every chat call on that server waits at
`gate.chat` inside `llm.complete` (backend/glyph/agent/llm.py:799) — so sub-agents, verifiers,
judges and other sessions' calls may sit there that long, inside whatever clock their caller put
around them. The fix is one mechanism, glyph/agent/offclock.py: while a call waits at the gate,
`off_the_clock()` pauses every `offclock.bounded(...)` around it (and resumes it with exactly what it
had left), credits the tool clock's `HumanWait`, and pauses any `register`ed polling clock. A bound
still fires on a model that is slow once it runs (the tests at the bottom).

AUDIT — every timer that can be running while a run sits in `complete` at the gate (paths are
under backend/glyph; lines as of this commit).

COUNTED THE WAIT — fixed, and one parametrised case below each:
  1. Tool clock, TOOL_TIMEOUT 180 s (config.py:15) or a tool's `timeout_s` (product_check 1800,
     propose_improvements 660, image 900): `_run_bounded_by_work` agent/loop.py:1421, deadline
     extended by `HumanWait.elapsed()` loop.py:1443. Any tool whose run reaches a model call (the
     second check inside propose_improvements, product_check's judges) was cut at 180 s.
     Fix: the gate wait credits `humanwait.current`; HumanWait made reentrant (humanwait.py) so
     concurrent held branches don't end each other's credit.
  2. Coordinator turn, TURN_TIMEOUT_S 240 s (agent/coordinator.py:27), bound at coordinator.py:351
     around the history build + `run_agent`. Fix: `bounded`.
  3. Prompt router, ROUTER_TIMEOUT 20 s (config.py:50) at agent/router.py:30 — the router fell back
     to no category. Fix: `bounded`.
  4. Ending classifier, TIMEOUT_S 90 s (agent/ending.py:58) at ending.py:80. Fix: `bounded`.
  5. Requirements extraction, 600 s, agent/requirements_extract.py:137. Fix: `bounded`.
  6. Deep research orchestration calls (decompose/synthesise/gaps), RESEARCH_ORCH_TIMEOUT 300 s
     (config.py:46) at agent/research.py:264 (`_ask_one`). Fix: `bounded`.
  7. Deep research sub-question inactivity watchdog, RESEARCH_SUBQ_INACTIVITY 180 s of silence
     (config.py:45), `_run_with_inactivity_watchdog` agent/research.py:78/94 — a researcher queued
     behind a video emits nothing and was skipped as "went completely silent". Fix: the watchdog
     registers a `_Held` clock (research.py:86); silence counts from the last held call's release.
  8. Business claims extraction, 600 s, business/extract.py:208. Fix: `bounded`.
  9. Business picture bound, 900 s, `ensure_bounded` business/picture.py:700. Fix: `bounded`.
 10. Second check of findings (judge), SECOND_OPINION_TIMEOUT_S 600 s
     (agent/second_opinion.py:22), agent/engine.py:9215 around `_run_judge`. Fix: `bounded`.
 11. Second opinion on an answer, same bound, engine.py:9321. Fix: `bounded`.
 12. Scope draft from a confirmed ledger, 120 s, engine.py:2866 (now SCOPE_DRAFT_TIMEOUT_S).
     Fix: `bounded`.
 13. Post-task reflection, _REFLECT_TIMEOUT 120 s, engine.py:10355 and its retry at 10368.
     Fix: `bounded`.
 14. "Suggest message" endpoint, 120 s, server.py:4817 (now SUGGEST_COMMIT_TIMEOUT_S).
     Fix: `bounded`.
 15. Autopilot's wait for a fix to finish (the unattended run deadline), 3600 polls x 2 s ≈ 2 h,
     then the run is STOPPED and handed back — server.py:4271. It cannot tell which server the fix
     runs on, so a poll made while any video holds any server is not counted (`gate.any_waiting`,
     server.py:4287). The autopilot lane watchdog (improve/autopilot.py:16,129) counts consecutive
     FAILURES, not time; it only saw a gate wait through the timeouts above.

DOES NOT COUNT THE WAIT:
  - OpenAI client / per-request HTTP timeout: the request is made in `_stream_once`
    (agent/llm.py:536), after the gate is entered. A held call has not sent a request.
  - `_stream_with_load_retry` (llm.py:741): its back-off sleeps run inside the gate and limiter.
  - `wait_ms` / `gen_ms` / `ttft_ms` (llm.py): `_running_at` is read inside the limiter, so
    `gen_ms`, ttft and the writing-speed sample exclude the gate; `wait_ms` includes it, by design
    (Task 1), and is only recorded (loop.py turn_metric, db), never compared to a bound.
  - "No tokens for N s" detector: none exists; the stream's guards (`_looping` llm.py:267, the
    reasoning cap llm.py:591) count characters, not time.
  - Loop stuck/repeat/unproductive guards (loop.py:1855 REPEAT_ABORT, 2360-2363 LOOP_NUDGE/STOP,
    2885 stop-after-attempts) and the coordinator's stuck ending (coordinator.py:330): step and
    repeat counts. A turn held at the gate is one turn whenever it ends.
  - Concurrent-branch poll (loop.py:2042, _BRANCH_POLL_S): a 0.25 s poll for Stop, not a bound.
  - Sub-agents and executor leaves (engine.py:4896, 5304), the verifier (engine.py:9642 →
    `_run_judge`), the architect decomposer (engine.py:9727) and the main run: bounded by step
    caps, no wall clock (`runs_a_subagent`, builtin/tools.py:599).
  - Queue worker: `_project_worker` is revived on death (engine.py:1749), no liveness timer.
    `queue_idle` (engine.py:2531) is test-only (no production caller) and raising while a run is
    held is correct — the queue is busy.
  - Approval/password prompts (approval.py:128, engine.py:2185) and blocked-task expiry
    (_BLOCKED_TIMEOUT 24 h, engine.py:78): time a PERSON, unrelated to a model call.
  - Citation checks (engine.py:8471, 9232, 9349), container checks (7744), foreign-window lookup
    (10252), git/subprocess bounds (engine.py `_git`, whole/*, improve/execute.py, server.py
    2309/2346), shell's own command clock (tools/shell.py:1075): no model call inside them.
  - `business/picture.py:713` (60 s `build_context`): reads sources; the model call comes later,
    under bound 9.
  - Reset's wait for a stop (server.py:1439, 5 s): times Stop taking effect, not a call. A held
    call hears Stop within _GATE_STOP_POLL_S (0.25 s): its own `should_stop`, or the run's
    `gate.run_stopped`, set per run by the engine's worker (engine.py:1983-1990).
  - Unbounded model calls (no clock to fire): the gauntlet critic (server.py:3565), the improve
    endpoints' reviewers/researchers/initiative finder, compaction, the knowledge curator outside
    reflection.
  - Frontend, display only (never ends or fails anything): ConversationPane "thinking… N s"
    (frontend/src/components/ConversationPane.tsx:191) and sub-agent `Elapsed` (615), StatusBar
    `useNow` (StatusBar.tsx:50), QueuePanel model-call elapsed (QueuePanel.tsx:53), IdeCockpit
    `useElapsed` (IdeCockpit.tsx:13). They keep counting through a gate wait; QueuePanel shows the
    call's state as "waiting_media" (Task 1), which is what explains the number.
"""
import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

# Everything the harnesses touch is imported here, not inside them: a first import blocks the loop
# (the server's for longer than HOLD), and the video would be over before the call reached the gate.
import glyph.agent.coordinator  # noqa: F401
import glyph.agent.ending  # noqa: F401
import glyph.agent.loop  # noqa: F401
import glyph.agent.requirements_extract  # noqa: F401
import glyph.agent.research  # noqa: F401
import glyph.agent.router  # noqa: F401
import glyph.agent.second_opinion  # noqa: F401
import glyph.business.extract  # noqa: F401
import glyph.business.picture  # noqa: F401
import glyph.improve.sourcecontrol  # noqa: F401
import glyph.knowledge.blueprint  # noqa: F401
import glyph.knowledge.curator  # noqa: F401
import glyph.knowledge.improve  # noqa: F401
import glyph.knowledge.scope_draft  # noqa: F401
import tests.backend.test_autopilot_ship  # noqa: F401
import tests.backend.test_coordinator  # noqa: F401
from glyph import server  # noqa: F401
from glyph.agent import engine  # noqa: F401
from glyph.agent import events as ev
from glyph.agent import llm as _llm
from glyph.media import gate

BOUND = 0.1          # every timer under test, patched this small
HOLD = 0.4           # how long the video holds the server once a call waits — 2 * BOUND + margin
#: How long a video waits for the first call to reach the gate before the test says so. A
#: wall-clock hold started at the video's start raced the harness's own setup: under -n 6, beside
#: a burst of 37 interpreters (test_plugin_packages), the call reached the gate after the video
#: was nearly over, and the precondition failed though nothing was wrong.
FIRST_WAIT_S = 10.0
#: Set by `record` the moment any call is held at the gate (`_video_holds` hangs its own here).
_ON_FIRST_WAIT: list = []


@pytest.fixture(autouse=True)
def _chip(monkeypatch):
    """Every call goes to "chip", which a video holds exclusively. Yields how long each call
    waited at the gate — the precondition every test below must prove before it means anything."""
    from glyph import model_servers
    monkeypatch.setattr(model_servers, "_limiters", {})
    monkeypatch.setattr(model_servers, "default_server",
                        lambda: model_servers.ModelServer("chip", "Chip", "", "", 1))
    monkeypatch.setattr(_llm, "_llm_calls", {})
    held_since: dict = {}
    waits: list = []
    real_set = _llm._llm_set

    def record(cid, model, state, server="", **kw):
        if state == "waiting_media":
            held_since[cid] = time.monotonic()
            for e in _ON_FIRST_WAIT:
                e.set()
        elif cid in held_since:
            waits.append(time.monotonic() - held_since.pop(cid))
        real_set(cid, model, state, server, **kw)
    monkeypatch.setattr(_llm, "_llm_set", record)
    gate.set_exclusive_check(lambda sid: sid == "chip")
    yield waits
    gate.set_exclusive_check(None)
    gate._reset_for_tests()


def _client(monkeypatch, content: str = "x", seconds: float = 0.0):
    """A real OllamaClient whose model answers `content` after `seconds` — so everything above the
    HTTP request (gate, limiter, bookkeeping) is the real thing."""
    async def answer(self, *a, **kw):
        if seconds:
            await asyncio.sleep(seconds)
        return {"content": content, "reasoning": "", "tool_calls": [], "finish_reason": "stop",
                "usage": {"prompt": 10, "completion": 1, "prompt_last": 10},
                "looped": False}
    monkeypatch.setattr(_llm.OllamaClient, "_stream_with_load_retry", answer)
    return _llm.OllamaClient("m", base_url="http://127.0.0.1:1/v1", api_key="k")


async def _ask(client) -> str:
    turn = await client.complete([{"role": "user", "content": "q"}], [])
    return turn.content


@asynccontextmanager
async def _video_holds(seconds: float = HOLD):
    """A video holds the server; the body starts once it does, so its chat waits. The hold is
    measured from the moment the FIRST call is held at the gate — the precondition is built, not
    hoped for — and a call that never arrives fails the test after FIRST_WAIT_S, saying so."""
    inside, first = asyncio.Event(), asyncio.Event()
    never: list = []
    _ON_FIRST_WAIT.append(first)

    async def render():
        async with gate.video("chip", session_id="other"):
            inside.set()
            try:
                async with asyncio.timeout(FIRST_WAIT_S):
                    await first.wait()
            except TimeoutError:
                never.append(True)
                return
            await asyncio.sleep(seconds)
    t = asyncio.create_task(render())
    await inside.wait()
    try:
        yield
    finally:
        await t
        _ON_FIRST_WAIT.remove(first)
    if never:
        pytest.fail(f"no call reached the video gate within {FIRST_WAIT_S} s of the video starting")


# ---- one harness per timer: arm it with BOUND, run model work through it, return what it said --

async def _tool_clock(mp, tmp_path):
    from glyph.agent import loop

    class Tool:
        async def run(self, args):
            return {"ok": True, "said": await _ask(_client(mp))}
    return await loop._run_bounded_by_work(Tool(), None, BOUND)


async def _coordinator_turn(mp, tmp_path):
    from glyph.agent.coordinator import Event
    from tests.backend.test_coordinator import _coord
    client = _client(mp, "On course.")

    async def run_turn(task, registry, emit, history):
        emit(ev.AssistantMessageComplete(content=await _ask(client)))
    co, _state, _box, seen = _coord(tmp_path, run_turn, timeout_s=BOUND)
    await co.turn(Event(kind="done", node_id="a", title="Summary"))
    return [getattr(e, "message", "") for e in seen if getattr(e, "type", "") == "notice"]


async def _router(mp, tmp_path):
    from glyph import config
    from glyph.agent.router import route_prompt
    mp.setattr(config, "ROUTER_TIMEOUT", BOUND)
    return await route_prompt("fix the bug", [{"name": "code"}], _client(mp, "code"))


async def _ending(mp, tmp_path):
    from glyph.agent.ending import classify_ending
    client = _client(mp, '{"claims_work": true}')
    return await classify_ending(client, "Done — wrote it.", timeout=BOUND)


async def _requirements(mp, tmp_path):
    from glyph.agent.requirements_extract import extract_requirements
    res = await extract_requirements(_client(mp, '{"requirements": []}'), ["Make a shop."],
                                     timeout=BOUND)
    return res.failed


async def _research_call(mp, tmp_path):
    from glyph.agent import research
    return await research._ask_one(_client(mp, "three sub-questions"), "s", "u", timeout=BOUND)


async def _research_silence(mp, tmp_path):
    from glyph.agent import research
    clock = {"t": time.monotonic()}
    client = _client(mp, "a finding")
    return await research._run_with_inactivity_watchdog(
        lambda: _ask(client), lambda: clock["t"], BOUND, poll=0.02)


async def _business_extract(mp, tmp_path):
    from glyph.business.extract import LabeledText, extract_claims
    res = await extract_claims(_client(mp, '{"claims": []}'),
                               [LabeledText("page", "web/index.html", "We sell shoes.")],
                               timeout=BOUND)
    return res.failed


async def _business_picture(mp, tmp_path):
    from glyph.business import picture
    client = _client(mp, "read")

    async def ensure(project_id, parts, project_dir, **kw):
        return await _ask(client)
    mp.setattr(picture, "ensure_picture", ensure)
    return await picture.ensure_bounded("p1", [], str(tmp_path), timeout=BOUND)


class _Engine:
    """What the engine's judge and reflection paths read off `self` — nothing else."""

    def __init__(self, client, reply: str):
        self.client, self.reply = client, reply
        self._stop_sessions: set = set()
        self.broadcasts: list = []
        self._bg_tasks: set = set()
        self._bg_task_owner: dict = {}

        class Db:
            async def set_delegation_result(self, *a, **k):
                return None
        self.db = Db()

    store_factory = staticmethod(lambda pid: None)

    def _second_opinion_registry(self, store, disabled, pid):
        return {}

    def _second_opinion_client(self, run_model, main_model, models=None):
        return self.client, "reviewer"

    async def _open_judge_row(self, *a, **k):
        return None

    def _wire_judge(self, *a, **k):
        return None

    async def _close_registry_browser(self, reg):
        return None

    async def _run_judge(self, did, task, llm, reg, sub_emit, **kw):
        await _ask(llm)
        sub_emit(ev.AssistantMessageComplete(content=self.reply))

    def broadcast(self, data):
        self.broadcasts.append(data)


async def _second_check(mp, tmp_path):
    from glyph.agent import second_opinion
    from glyph.agent.engine import Engine
    from glyph.knowledge.improve import Proposal
    mp.setattr(second_opinion, "SECOND_OPINION_TIMEOUT_S", BOUND)
    eng = _Engine(_client(mp), "- f1: confirmed — it is real")
    finding = Proposal(id="f1", category="bugfix", area="a.py", title="Off by one", rationale="r",
                       planned_change="c", tier="verifiable", source={"file": "a.py", "line": 1},
                       est_risk="low")
    return await Engine._check_batch(eng, "p1", "s1", [finding], [], eng.client, "reviewer",
                                     lambda e: None, current_delegation=None, disabled_tools=set(),
                                     limit=8000, sub_cap=4, main_model="m")


async def _second_opinion(mp, tmp_path):
    from glyph.agent import second_opinion
    from glyph.agent.engine import Engine
    mp.setattr(second_opinion, "SECOND_OPINION_TIMEOUT_S", BOUND)
    eng = _Engine(_client(mp), "It holds.")
    seen: list = []
    item = SimpleNamespace(text="Do it.", session_id="s1", project_id="p1")
    await Engine._second_opinion(eng, item=item, store=None, answer="Done.", tree="", checked=[],
                                 roots=[], run_llm=eng.client, main_model="m", disabled_tools=set(),
                                 limit=8000, sub_cap=4, emit=seen.append)
    return [(e.ok, e.status) for e in seen if getattr(e, "type", "") == "delegation_complete"]


async def _scope_draft(mp, tmp_path):
    from glyph.agent import engine
    from glyph.knowledge import scope_draft
    from glyph.knowledge.blueprint import BlueprintStore
    mp.setattr(engine, "SCOPE_DRAFT_TIMEOUT_S", BOUND)
    client = _client(mp, "a shop")

    def make_drafter(llm):
        async def draft(text):
            return {"purpose": await _ask(llm)}
        return draft
    mp.setattr(scope_draft, "make_drafter", make_drafter)
    item = SimpleNamespace(session_id="s1")
    await engine.Engine._draft_scope_from_ledger(None, item, SimpleNamespace(project_dir=tmp_path),
                                                 client)
    return BlueprintStore(str(tmp_path)).get_scope("s1")["purpose"]["value"]


async def _reflection(mp, tmp_path):
    from glyph.agent import engine
    from glyph.knowledge import curator
    mp.setattr(engine, "_REFLECT_TIMEOUT", BOUND)
    reached: list = []

    async def reflect_and_save(transcript, llm, store, **kw):
        reached.append(await _ask(llm))
    mp.setattr(curator, "reflect_and_save", reflect_and_save)
    eng = _Engine(_client(mp, "learned"), "")
    engine.Engine._schedule_reflection(eng, [{"role": "user", "content": "t"}], None, None,
                                       eng.client, "s1", "p1")
    await asyncio.gather(*eng._bg_tasks)
    skipped = [b for b in eng.broadcasts if "skipped" in str(b.get("message", ""))]
    return reached, skipped


async def _commit_message(mp, tmp_path):
    from glyph import server
    from glyph.improve import sourcecontrol
    mp.setattr(server, "SUGGEST_COMMIT_TIMEOUT_S", BOUND)
    client = _client(mp, "fix: the thing")

    async def root(project_id, want):
        return str(tmp_path), None

    async def suggest(root, paths, llm, run_command):
        return {"ok": True, "message": await _ask(llm)}
    mp.setattr(server, "_source_control_root", root)
    mp.setattr(server, "build_llm", lambda *a, **k: client)
    mp.setattr(sourcecontrol, "suggest_commit_message", suggest)
    return await server.source_control_suggest("p1", server.SuggestCommitBody(paths=["a.py"]))


async def _autopilot_project(mp, tmp_path):
    """Before the video starts: a database and a project take longer to set up than HOLD."""
    from glyph import server
    from glyph.knowledge.improve import ProposalStore
    from tests.backend.test_autopilot_ship import _project, _prop
    _db, pdir, api_root, _web = await _project(tmp_path, mp, server)
    ProposalStore(pdir).save([_prop("1", part="api", status="in_progress")])
    server.app.state.engine.request_stop = lambda sid: None
    return pdir, api_root


async def _autopilot_wait(mp, tmp_path, project):
    from glyph import server
    from glyph.knowledge.improve import ProposalStore
    pdir, api_root = project
    mp.setattr(server, "AUTOPILOT_POLL_S", 0.02)
    mp.setattr(server, "AUTOPILOT_WAIT_POLLS", int(BOUND / 0.02))
    client = _client(mp)

    async def fix_run():                  # the fix's run: one model call, then it delivers
        await _ask(client)
        ProposalStore(pdir).set_status("1", "delivered")
    run = asyncio.create_task(fix_run())
    *_r, wait_terminal, _deliver, _reclaim, _refill, _on_state, _note, _holder = \
        server._autopilot_deps("p1", api_root)
    verdict = await wait_terminal({"id": "1", "category": "dependencies", "part": "api"})
    await run
    return verdict


# (timer, harness, what it says when nothing fired). A harness given as (setup, run) has its setup
# done before the video starts and handed to run.
TIMERS = [
    ("tool clock (TOOL_TIMEOUT)", _tool_clock, {"ok": True, "said": "x"}),
    ("coordinator turn (TURN_TIMEOUT_S)", _coordinator_turn, []),
    ("router (ROUTER_TIMEOUT)", _router, "code"),
    ("ending classifier", _ending, {"claims_work": True}),
    ("requirements extraction", _requirements, "no requirement could be verified against your messages"),
    ("deep research orchestration call", _research_call, "three sub-questions"),
    ("deep research sub-question silence", _research_silence, "a finding"),
    ("business claims extraction", _business_extract, ""),
    ("business picture bound", _business_picture, "read"),
    ("second check of findings (judge)", _second_check, None),
    ("second opinion (judge)", _second_opinion, [(True, "done")]),
    ("scope draft", _scope_draft, "a shop"),
    ("post-task reflection", _reflection, (["learned"], [])),
    ("commit message suggestion", _commit_message, {"ok": True, "message": "fix: the thing"}),
    ("autopilot fix wait", (_autopilot_project, _autopilot_wait), "delivered"),
]


@pytest.mark.parametrize("harness,expected", [(h, e) for _n, h, e in TIMERS],
                         ids=[n for n, _h, _e in TIMERS])
async def test_every_timer_survives_a_gate_wait_longer_than_its_bound(harness, expected, _chip,
                                                                      monkeypatch, tmp_path):
    run, ready = harness, ()
    if isinstance(harness, tuple):
        setup, run = harness
        ready = (await setup(monkeypatch, tmp_path),)
    async with _video_holds():
        said = await run(monkeypatch, tmp_path, *ready)
    # The precondition, proved: a call really sat at the gate for longer than the bound. Without it
    # a harness that blocks the loop (a first import) lets the video end first and passes for free.
    assert _chip and max(_chip) > 2 * BOUND, f"no call waited at the gate past the bound: {_chip}"
    if expected is None:                 # the judge's verdicts: present, and not a timeout
        assert isinstance(said, dict) and set(said) == {"f1"}
    else:
        assert said == expected


# ---- the bound is paused, not removed -----------------------------------------------------------

async def test_a_bound_still_fires_on_a_slow_model(monkeypatch):
    from glyph.agent.offclock import bounded
    client = _client(monkeypatch, seconds=HOLD)
    with pytest.raises(TimeoutError):
        async with bounded(BOUND):
            await _ask(client)


async def test_after_the_wait_the_call_gets_what_was_left_of_its_bound(monkeypatch):
    """Resumed with the remainder, not restarted: 0.06 s of a 0.1 s bound is spent before the call,
    the video holds it, then a 0.06 s model — over what was left, under a fresh bound. A bound that
    restarted after the wait would let this through."""
    from glyph.agent.offclock import bounded
    client = _client(monkeypatch, seconds=0.06)
    started = time.monotonic()
    async with _video_holds():
        with pytest.raises(TimeoutError):
            async with bounded(BOUND):
                await asyncio.sleep(0.06)
                await _ask(client)
    assert time.monotonic() - started >= HOLD, "it fired after the wait, never during it"


async def test_concurrent_held_calls_resume_the_bound_only_when_the_last_gets_through(monkeypatch):
    from glyph.agent.offclock import bounded
    client = _client(monkeypatch)
    async with _video_holds():
        async with bounded(BOUND):
            said = await asyncio.gather(_ask(client), _ask(client), _ask(client))
    assert said == ["x", "x", "x"]


async def test_a_call_that_is_not_held_does_not_pause_anything(monkeypatch):
    """No video, no pause: the gate costs nothing and the bound is untouched."""
    from glyph.agent import offclock
    paused = []

    class Clock:
        def pause(self):
            paused.append(1)

        def resume(self):
            pass
    client = _client(monkeypatch)
    with offclock.register(Clock()):
        await _ask(client)
    assert paused == []


# ---- a new bound around model work must not forget the gate --------------------------------------

_MODEL_WORK = {"complete", "run_agent", "_run_judge", "_run_turn", "reflect_and_save"}


def test_no_model_call_sits_under_a_raw_asyncio_timeout():
    """Each bound fixed above was an `asyncio.timeout` written straight around model work. The next
    one written that way — or as `asyncio.timeout_at`, or `asyncio.wait_for(<model call>)` — would
    time out a call queued behind a video; `offclock.bounded` is the same bound without that.
    Catches the direct shape only — a helper that hides the call is the parametrised test's to
    find."""
    import ast
    import pathlib

    def asyncio_attr(call, names) -> bool:
        return (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr in names and isinstance(call.func.value, ast.Name)
                and call.func.value.id == "asyncio")

    def model_calls(nodes):
        for n in (n for top in nodes for n in ast.walk(top)):
            if isinstance(n, ast.Call):
                f = n.func
                name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                if name in _MODEL_WORK:
                    yield name

    root = pathlib.Path(__file__).resolve().parents[2] / "backend" / "glyph"
    found = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncWith) and any(
                    asyncio_attr(i.context_expr, {"timeout", "timeout_at"}) for i in node.items):
                inside = node.body
            elif asyncio_attr(node, {"wait_for"}) and node.args:
                inside = node.args[:1]
            else:
                continue
            for name in model_calls(inside):
                found.append(f"{path.relative_to(root)}:{node.lineno} ({name})")
    assert found == []


# ---- Stop reaches a call held at the gate --------------------------------------------------------

@asynccontextmanager
async def _video_holds_until_released():
    """A video that holds the server until the body ends — far longer than any test waits."""
    inside, done = asyncio.Event(), asyncio.Event()

    async def render():
        async with gate.video("chip", session_id="other"):
            inside.set()
            await done.wait()
    t = asyncio.create_task(render())
    await inside.wait()
    try:
        yield
    finally:
        done.set()
        await t


def _gate_is_clean():
    st = gate._find("chip")
    return st.readers == 0 and not st.waiters


async def test_the_calls_own_stop_ends_its_wait_at_the_gate(monkeypatch):
    client = _client(monkeypatch)
    stop = []
    async with _video_holds_until_released():
        call = asyncio.create_task(client.complete([{"role": "user", "content": "q"}], [],
                                                   should_stop=lambda: bool(stop)))
        await asyncio.sleep(0.3)
        assert not call.done()
        stop.append(True)
        turn = await asyncio.wait_for(call, 0.5)
        assert (turn.content, turn.tool_calls) == ("", [])
        assert turn.usage["prompt"] == 0, "nothing was sent, so nothing is charged"
        assert _gate_is_clean(), "the abandoned waiter is gone and holds no reader"
        assert _llm._llm_calls == {}


async def test_a_stopped_run_ends_a_held_call_that_passes_no_should_stop(monkeypatch):
    """The bounded orchestration calls (router, ending, judges' extraction…) pass no should_stop;
    the run's own stop, set by the engine per run, reaches them."""
    client = _client(monkeypatch)
    stopped: set = set()
    token = gate.run_stopped.set(lambda: "s1" in stopped)
    try:
        async with _video_holds_until_released():
            call = asyncio.create_task(_ask(client))
            await asyncio.sleep(0.3)
            assert not call.done()
            stopped.add("s1")
            assert await asyncio.wait_for(call, 0.5) == ""
            assert _gate_is_clean()
    finally:
        gate.run_stopped.reset(token)


async def test_request_stop_ends_a_run_held_at_the_gate(monkeypatch, tmp_path):
    """End to end through the engine's queue: a run whose model call sits behind a video, and the
    person's Stop — the run ends now, not when the video does."""
    from glyph.agent.engine import Engine
    from glyph.knowledge.store import KnowledgeStore
    from glyph.persistence.db import Database
    from glyph.tools.base import ToolRegistry
    client = _client(monkeypatch, "done")

    class NoStop:
        """A caller that passes no should_stop — the orchestration calls' shape."""
        model, server = client.model, None

        async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                           should_stop=None, **kw):
            return await client.complete(messages, tools, on_token=on_token,
                                         on_reasoning=on_reasoning, **kw)
    db = await Database.connect(str(tmp_path / "t.db"))
    try:
        await db.create_project("p1", "P")
        await db.create_session("s1", "p1", "one")
        engine = Engine(db=db, llm_factory=lambda model=None: NoStop(),
                        registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"),
                                                                 str(tmp_path / f"p_{pid}")),
                        broadcast=lambda b: None)
        async with _video_holds_until_released():
            engine.start()
            await engine.enqueue("s1", "p1", "task one")
            await engine.resume()
            for _ in range(200):
                if any(c["state"] == "waiting_media" for c in _llm._llm_calls.values()):
                    break
                await asyncio.sleep(0.01)
            else:
                pytest.fail("the run's call never reached the gate")
            engine.request_stop("s1")
            await engine.queue_idle(timeout=1.5)
            assert _gate_is_clean()
    finally:
        await db.close()
