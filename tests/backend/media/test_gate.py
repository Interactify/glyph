"""Chat and video cannot share the router's memory today: a video stops the chat model and chat
waits for the render. Glyph holds its own chat calls in its own queue instead of a hanging HTTP
request, so nothing times out and the person can see why it is waiting."""
import asyncio

import pytest

from glyph.media import gate


@pytest.fixture(autouse=True)
def _exclusive(monkeypatch):
    gate.set_exclusive_check(lambda sid: sid == "chip")
    yield
    gate.set_exclusive_check(lambda sid: False)
    gate._reset_for_tests()


async def test_chat_waits_while_a_video_renders():
    order = []
    async def render():
        async with gate.video("chip"):
            order.append("video-start"); await asyncio.sleep(0.2); order.append("video-end")
    async def chat():
        await asyncio.sleep(0.05)
        async with gate.chat("chip"):
            order.append("chat")
    await asyncio.gather(render(), chat())
    assert order == ["video-start", "video-end", "chat"]


async def test_a_video_waits_for_running_chat():
    order = []
    async def chat():
        async with gate.chat("chip"):
            order.append("chat-start"); await asyncio.sleep(0.2); order.append("chat-end")
    async def render():
        await asyncio.sleep(0.05)
        async with gate.video("chip"):
            order.append("video")
    await asyncio.gather(chat(), render())
    assert order == ["chat-start", "chat-end", "video"]


async def test_a_waiting_video_is_not_starved_by_new_chat():
    order = []
    async def long_chat():
        async with gate.chat("chip"):
            await asyncio.sleep(0.2); order.append("chat1-end")
    async def render():
        await asyncio.sleep(0.05)
        async with gate.video("chip"):
            order.append("video")
    async def late_chat():
        await asyncio.sleep(0.1)          # arrives while the video is waiting
        async with gate.chat("chip"):
            order.append("chat2")
    await asyncio.gather(long_chat(), render(), late_chat())
    assert order == ["chat1-end", "video", "chat2"]


async def test_another_server_is_unaffected():
    async with gate.video("chip"):
        async with asyncio.timeout(0.5):
            async with gate.chat("mac"):
                pass


async def test_one_video_at_a_time_even_when_not_exclusive():
    gate.set_exclusive_check(lambda sid: False)
    inside = []
    async def render(n):
        async with gate.video("chip"):
            inside.append(n); assert len(inside) == 1; await asyncio.sleep(0.05); inside.pop()
    await asyncio.gather(render(1), render(2))


async def test_not_exclusive_lets_chat_run_beside_video():
    gate.set_exclusive_check(lambda sid: False)
    async with gate.video("chip"):
        async with asyncio.timeout(0.5):
            async with gate.chat("chip"):
                pass


async def test_a_cancelled_waiter_leaves_the_gate_clean():
    async with gate.video("chip"):
        t = asyncio.create_task(gate.chat("chip").__aenter__())
        await asyncio.sleep(0.05); t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    async with asyncio.timeout(0.5):
        async with gate.chat("chip"):
            pass


async def test_a_cancelled_waiting_video_lets_chat_through():
    """A writer waiting for readers blocks new readers (its priority). Cancelled while it waits, it
    must take that block with it — or every later chat call on the server waits forever."""
    async with gate.chat("chip"):
        t = asyncio.create_task(gate.video("chip").__aenter__())
        await asyncio.sleep(0.05)
        assert gate.waiting("chip") == "video"
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    assert gate.waiting("chip") is None
    async with asyncio.timeout(0.5):
        async with gate.chat("chip"):
            pass
        async with gate.video("chip"):
            pass


async def test_an_error_inside_releases_the_gate():
    with pytest.raises(RuntimeError):
        async with gate.video("chip"):
            raise RuntimeError("router died")
    with pytest.raises(RuntimeError):
        async with gate.chat("chip"):
            raise RuntimeError("model died")
    async with asyncio.timeout(0.5):
        async with gate.video("chip"):
            pass
        async with gate.chat("chip"):
            pass


async def test_waiting_video_and_rendering_report_the_writer():
    assert gate.waiting("chip") is None and gate.rendering("chip") is None
    async with gate.video("chip", session_id="s1"):
        assert gate.waiting("chip") == "video"
        r = gate.rendering("chip")
        assert r["session_id"] == "s1" and r["started_at"] > 0
        assert gate.waiting("mac") is None and gate.rendering("mac") is None
    assert gate.waiting("chip") is None and gate.rendering("chip") is None


def test_the_default_check_is_never_exclusive():
    gate.set_exclusive_check(None)
    assert gate.exclusive("chip") is False


async def test_a_failing_check_fails_open():
    """Every chat call in Glyph passes through the check; a broken discovery must not stop chat."""
    def boom(sid):
        raise RuntimeError("discovery broke")
    gate.set_exclusive_check(boom)
    assert gate.exclusive("chip") is False
    async with asyncio.timeout(0.5):
        async with gate.chat("chip"):
            pass


async def test_with_no_video_chat_never_suspends():
    """Zero cost while no video exists: entering and leaving chat() completes without ever yielding
    to the event loop — driven by hand, the coroutine finishes on its first step. Holds even while
    a (non-exclusive) video holds the server."""
    gate.set_exclusive_check(lambda sid: False)

    def runs_without_suspending(coro):
        try:
            coro.send(None)
        except StopIteration:
            return True
        coro.close()
        return False

    async with gate.video("chip"):
        cm = gate.chat("chip")
        assert runs_without_suspending(cm.__aenter__())
        assert runs_without_suspending(cm.__aexit__(None, None, None))
    cm = gate.chat("mac")
    assert runs_without_suspending(cm.__aenter__())
    assert runs_without_suspending(cm.__aexit__(None, None, None))
    # Every chat call is counted (a server may turn exclusive while it runs), so a server gets one
    # state on its first call — and none after it.
    before = dict(gate._states)
    cm = gate.chat("mac")
    assert runs_without_suspending(cm.__aenter__())
    assert runs_without_suspending(cm.__aexit__(None, None, None))
    assert gate._states == before, "a server's later calls allocate no state"
    assert gate._state("mac").readers == 0 and gate._state("chip").readers == 0


async def test_a_chat_that_entered_before_the_server_was_exclusive_still_holds_off_a_video():
    """Video switched on in Settings, the first moments after boot, or concurrent_kinds flipping
    false: a chat call already streaming was never counted, and a video started beside it."""
    exclusive = [False]
    gate.set_exclusive_check(lambda sid: exclusive[0] and sid == "chip")
    order = []

    async def chat():
        async with gate.chat("chip"):
            order.append("chat-start")
            exclusive[0] = True                   # discovery's read lands mid-stream
            await asyncio.sleep(0.2)
            order.append("chat-end")

    async def render():
        await asyncio.sleep(0.05)
        async with gate.video("chip"):
            order.append("video-start")
    await asyncio.gather(chat(), render())
    assert order == ["chat-start", "chat-end", "video-start"]


async def test_state_belongs_to_the_loop_it_was_made_in():
    """TestClient makes a loop per test; a waiter list from a dead loop must never be reused."""
    async with gate.video("chip"):
        pass
    st = gate._state("chip")
    loop = asyncio.get_running_loop()

    def other_loop():
        async def go():
            async with asyncio.timeout(0.5):
                async with gate.video("chip"):
                    return gate._state("chip")
        return asyncio.run(go())

    other = await loop.run_in_executor(None, other_loop)
    assert other is not st
    assert gate._state("chip") is st


# ---- complete() waits in Glyph's queue -----------------------------------------------------------

@pytest.fixture
def fresh_limiter(monkeypatch):
    from glyph import model_servers
    monkeypatch.setattr(model_servers, "_limiters", {})
    monkeypatch.setattr(model_servers, "default_server",
                        lambda: model_servers.ModelServer("chip", "Chip", "", "", 1))


async def test_complete_waits_on_the_gate_as_waiting_video(monkeypatch, fresh_limiter):
    from glyph.agent import llm as _llm

    async def instant(self, *a, **kw):
        return {"content": "x", "reasoning": "", "tool_calls": [], "finish_reason": "stop",
                "usage": {"prompt": 10, "completion": 1, "prompt_last": 10},
                "looped": False}

    monkeypatch.setattr(_llm.OllamaClient, "_stream_with_load_retry", instant)
    monkeypatch.setattr(_llm, "_llm_calls", {})
    c = _llm.OllamaClient("m", base_url="http://127.0.0.1:1/v1", api_key="k")

    async with gate.video("chip"):
        blocked = asyncio.create_task(c.complete([{"role": "user", "content": "a"}], []))
        await asyncio.sleep(0.2)
        assert not blocked.done(), "a chat call does not reach the router while a video renders"
        states = [(v["state"], v["server"]) for v in _llm._llm_calls.values()]
        assert states == [("waiting_media", "chip")]
    turn = await blocked

    assert _llm._llm_calls == {}
    assert turn.usage["wait_ms"] >= 150, "the time held by the video is queueing"
    assert turn.usage["gen_ms"] < turn.usage["wait_ms"], "and none of it is charged to generating"


async def test_complete_with_no_video_is_queued_as_before(monkeypatch, fresh_limiter):
    from glyph.agent import llm as _llm
    seen = []

    async def instant(self, *a, **kw):
        seen.extend(v["state"] for v in _llm._llm_calls.values())
        return {"content": "x", "reasoning": "", "tool_calls": [], "finish_reason": "stop",
                "usage": {"prompt": 5, "completion": 1, "prompt_last": 5},
                "looped": False}

    sets = []
    real_set = _llm._llm_set
    monkeypatch.setattr(_llm, "_llm_set", lambda cid, m, s, srv="": (sets.append(s), real_set(cid, m, s, srv)))
    monkeypatch.setattr(_llm.OllamaClient, "_stream_with_load_retry", instant)
    monkeypatch.setattr(_llm, "_llm_calls", {})
    gate.set_exclusive_check(lambda sid: False)
    c = _llm.OllamaClient("m", base_url="http://127.0.0.1:1/v1", api_key="k")
    turn = await c.complete([{"role": "user", "content": "a"}], [])
    assert sets == ["queued", "running"], "no extra queue broadcast when no video exists"
    assert seen == ["running"]
    assert turn.usage["wait_ms"] < 50


async def test_a_cancel_aimed_at_the_caller_as_it_gives_up_is_not_swallowed():
    """Stop's branch cancel, the tool clock or shutdown can land in the very tick the held call sees
    Stop: winding down the gate entry must not eat it, or the cancelled task returns as if nothing
    happened (reviewer's repro: returned False with cancelling() == 1)."""
    import contextlib
    from glyph.agent import llm as _llm
    me: list[asyncio.Task] = []

    def stopped() -> bool:
        asyncio.get_running_loop().call_soon(me[0].cancel)
        return True

    async def held():
        async with contextlib.AsyncExitStack() as stack:
            return await _llm._enter_unless_stopped(stack, gate.chat("chip"), stopped)

    async with gate.video("chip"):
        t = asyncio.ensure_future(held())
        me.append(t)
        with pytest.raises(asyncio.CancelledError):
            await t
    assert gate._state("chip").readers == 0 and gate.waiting("chip") is None


# ---- per (server, model): a model that fits beside the video neither waits nor blocks it ----------

def _per_model(sid, model=None):
    """chip serves `qwen` beside the video; every other model on chip (glm, an unlisted one, or a
    call that names none) shares memory with it and must wait."""
    return sid == "chip" and model != "qwen"


async def test_a_model_that_cannot_run_beside_the_video_waits():
    gate.set_exclusive_check(_per_model)
    order = []

    async def render():
        async with gate.video("chip"):
            order.append("video-start"); await asyncio.sleep(0.2); order.append("video-end")

    async def glm():
        await asyncio.sleep(0.05)
        assert gate.waiting("chip", "glm") == "video"
        async with gate.chat("chip", "glm"):
            order.append("glm")
    await asyncio.gather(render(), glm())
    assert order == ["video-start", "video-end", "glm"]


async def test_a_model_that_fits_beside_the_video_neither_waits_nor_blocks_it():
    gate.set_exclusive_check(_per_model)
    order = []

    async def qwen_long():
        async with gate.chat("chip", "qwen"):
            order.append("qwen1-start"); await asyncio.sleep(0.2); order.append("qwen1-end")

    async def render():
        await asyncio.sleep(0.05)
        async with gate.video("chip"):
            order.append("video-start")
            assert gate.waiting("chip", "qwen") is None
            async with asyncio.timeout(0.5):
                async with gate.chat("chip", "qwen"):
                    order.append("qwen2")
            await asyncio.sleep(0.3)
            order.append("video-end")
    await asyncio.gather(qwen_long(), render())
    assert order == ["qwen1-start", "video-start", "qwen2", "qwen1-end", "video-end"]


async def test_a_waiting_video_blocks_new_exclusive_calls_but_not_concurrent_ones():
    gate.set_exclusive_check(_per_model)
    order = []

    async def glm_long():
        async with gate.chat("chip", "glm"):
            await asyncio.sleep(0.2); order.append("glm1-end")

    async def render():
        await asyncio.sleep(0.05)
        async with gate.video("chip"):
            order.append("video")

    async def late():
        await asyncio.sleep(0.1)                 # the video is waiting for glm1 now
        async with asyncio.timeout(0.05):
            async with gate.chat("chip", "qwen"):
                order.append("qwen")
        async with gate.chat("chip", "glm"):
            order.append("glm2")
    await asyncio.gather(glm_long(), render(), late())
    assert order == ["qwen", "glm1-end", "video", "glm2"]


async def test_a_call_naming_no_model_is_the_servers_default():
    gate.set_exclusive_check(_per_model)
    async with gate.video("chip"):
        assert gate.waiting("chip") == "video" and gate.waiting("chip", "unlisted") == "video"
        t = asyncio.create_task(gate.chat("chip").__aenter__())
        await asyncio.sleep(0.05)
        assert not t.done()
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    assert gate._state("chip").readers == 0


async def test_a_check_written_for_the_server_alone_still_works():
    """A check that takes only the server answers the same for every model."""
    gate.set_exclusive_check(lambda sid: sid == "chip")
    assert gate.exclusive("chip", "qwen") is True and gate.exclusive("mac", "qwen") is False


async def test_complete_passes_its_model_to_the_gate(monkeypatch, fresh_limiter):
    from glyph.agent import llm as _llm

    async def instant(self, *a, **kw):
        return {"content": "x", "reasoning": "", "tool_calls": [], "finish_reason": "stop",
                "usage": {"prompt": 5, "completion": 1, "prompt_last": 5},
                "looped": False}

    monkeypatch.setattr(_llm.OllamaClient, "_stream_with_load_retry", instant)
    monkeypatch.setattr(_llm, "_llm_calls", {})
    gate.set_exclusive_check(_per_model)
    qwen = _llm.OllamaClient("qwen", base_url="http://127.0.0.1:1/v1", api_key="k")
    glm = _llm.OllamaClient("glm", base_url="http://127.0.0.1:1/v1", api_key="k")

    async with gate.video("chip"):
        async with asyncio.timeout(0.5):
            await qwen.complete([{"role": "user", "content": "a"}], [])
        held = asyncio.create_task(glm.complete([{"role": "user", "content": "a"}], []))
        await asyncio.sleep(0.1)
        assert not held.done()
        assert [(v["model"], v["state"]) for v in _llm._llm_calls.values()] == [("glm", "waiting_media")]
    await held


# ── the writer's kind (images from the server, 2026-10-10) ──────────────────────────────────────

async def test_a_model_waits_only_for_the_kind_it_cannot_sit_beside():
    # m fits beside a video, not beside an image; the server's default (model None) follows m, as
    # discovery's does: no flag reads as exclusive
    gate.set_exclusive_check(lambda s, model, kind: kind == "image" and model in (None, "m"))
    async with gate.media("s", "video"):
        assert gate.waiting("s", "m") is None
        async with gate.chat("s", "m"):
            pass                                    # not held
    entered = asyncio.Event()

    async def call():
        async with gate.chat("s", "m"):
            entered.set()
    async with gate.media("s", "image"):
        assert gate.waiting("s", "m") == "image"
        t = asyncio.create_task(call())
        await asyncio.sleep(0.02)
        assert not entered.is_set()                 # held while the image renders
    await asyncio.wait_for(t, 1)
    assert entered.is_set()


async def test_an_image_waits_for_a_video_on_the_same_server():
    gate.set_exclusive_check(lambda s, model, kind: True)
    order = []

    async def render(kind, hold):
        async with gate.media("s", kind):
            order.append(f"{kind}-in")
            await asyncio.sleep(hold)
            order.append(f"{kind}-out")
    v = asyncio.create_task(render("video", 0.05))
    await asyncio.sleep(0.01)
    i = asyncio.create_task(render("image", 0.0))
    await asyncio.wait_for(asyncio.gather(v, i), 1)
    assert order == ["video-in", "video-out", "image-in", "image-out"]


async def test_rendering_names_its_kind():
    gate.set_exclusive_check(lambda s, model, kind: True)
    async with gate.media("s", "image", session_id="abc"):
        r = gate.rendering("s")
        assert (r["kind"], r["session_id"]) == ("image", "abc")
    assert gate.rendering("s") is None


async def test_a_two_argument_check_still_works_for_every_kind():
    gate.set_exclusive_check(lambda s, model=None: s == "s")
    async with gate.media("s", "image"):
        assert gate.waiting("s", "anything") == "image"
