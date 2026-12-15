"""BrowserTool opens its browser in the agent-browser container, and falls back to a local HEADLESS
browser — once announced, with the real reason — when the container does not answer.

Fakes only: no Docker, no Playwright driver, no Chromium. Every fake page implements `is_closed()`
and every fake browser `is_connected()` — without them `_ensure_page` reads the page as closed and
launches a real browser behind the fake (memory: fake-page-reads-as-closed).
"""
from __future__ import annotations

import json

import pytest

from glyph.tools import browser_container as bc
from glyph.tools.browser import BrowserArgs, BrowserTool


class FakePage:
    def __init__(self):
        self.url = "about:blank"
        self.handlers: dict = {}

    def is_closed(self):
        return False

    def on(self, event, fn):
        self.handlers.setdefault(event, []).append(fn)

    async def close(self):
        pass


class FakeContext:
    def __init__(self):
        self.pages: list = []
        self.routes: list = []

    async def new_page(self):
        page = FakePage()
        self.pages.append(page)
        return page

    def on(self, event, fn):
        pass

    async def route(self, pattern, handler):
        self.routes.append((pattern, handler))


class FakeBrowser:
    def __init__(self, kind, log):
        self.kind = kind
        self.connected = True
        self.contexts: list = []
        self.log = log

    def is_connected(self):
        return self.connected

    async def new_context(self, **kw):
        ctx = FakeContext()
        self.contexts.append(ctx)
        return ctx

    async def close(self):
        self.log.append(f"browser.close:{self.kind}")
        self.connected = False


class FakeChromium:
    def __init__(self, log, connect_error: str | None = None):
        self.log = log
        self.connect_error = connect_error
        self.launches: list[dict] = []
        self.connects: list[tuple[str, dict]] = []
        self.browsers: list[FakeBrowser] = []

    async def launch(self, **kw):
        self.launches.append(kw)
        b = FakeBrowser("local", self.log)
        self.browsers.append(b)
        return b

    async def connect(self, endpoint, **kw):
        self.connects.append((endpoint, kw))
        if self.connect_error:
            raise RuntimeError(self.connect_error)
        b = FakeBrowser("container", self.log)
        self.browsers.append(b)
        return b


class FakePlaywright:
    def __init__(self, chromium, log):
        self.chromium = chromium
        self.log = log

    async def stop(self):
        self.log.append("pw.stop")


@pytest.fixture
def world(monkeypatch):
    """The container world, auto mode: `answer` says whether the container answers, `started`
    records background starts."""
    monkeypatch.setenv("GLYPH_AGENT_BROWSER", "auto")
    monkeypatch.setattr(bc, "_announced", None)
    monkeypatch.setattr(bc, "last_status", None)
    monkeypatch.setattr(bc, "last_probe", None, raising=False)
    monkeypatch.setattr(bc, "_live_fallbacks", 0, raising=False)
    monkeypatch.setattr(bc, "_told_once", set(), raising=False)
    state = {"answer": True, "started": 0, "heard": []}

    async def answering(timeout=1.5, *, probe=None):
        return state["answer"]

    def schedule_start():
        state["started"] += 1

    monkeypatch.setattr(bc, "answering", answering)
    monkeypatch.setattr(bc, "schedule_start", schedule_start)
    return state


def _session(state):
    """Stand in for the engine: a session's bus that hears the person's notices."""
    def hook(sentence):
        state["heard"].append(sentence)
        return True
    return bc.announcer.set(hook)


def _tool(log, connect_error=None):
    chromium = FakeChromium(log, connect_error)
    t = BrowserTool()
    t._pw = FakePlaywright(chromium, log)
    return t, chromium


async def test_container_answering_connects_and_never_launches(world):
    t, chromium = _tool([])
    await t._ensure_page()
    assert len(chromium.connects) == 1 and chromium.launches == []
    assert chromium.connects[0][0] == bc.endpoint()
    assert t.browser_mode == "container"
    assert world["heard"] == []
    assert world["started"] == 0


async def test_connect_asks_for_a_headful_browser_and_the_hosts_loopback(world):
    t, chromium = _tool([])
    await t._ensure_page()
    _, kw = chromium.connects[0]
    assert json.loads(kw["headers"]["x-playwright-launch-options"]) == {"headless": False}
    assert "<loopback>" in kw["expose_network"].split(",")
    assert kw["timeout"] == 20000


async def test_docker_down_falls_back_to_headless_and_schedules_a_start(world, monkeypatch):
    world["answer"] = False
    monkeypatch.setattr(bc, "last_status", "docker-down")
    _session(world)
    t, chromium = _tool([])
    await t._ensure_page()
    assert chromium.connects == []
    assert chromium.launches == [{"headless": True}]
    assert t.browser_mode == "local"
    assert world["started"] == 1
    assert len(world["heard"]) == 1 and "because Docker is not running" in world["heard"][0]


async def test_connect_failure_falls_back_with_its_own_reason(world):
    _session(world)
    t, chromium = _tool([], connect_error=(
        "BrowserType.connect: WebSocket error: 428 Precondition Required\n"
        "Playwright version mismatch"))
    await t._ensure_page()
    assert len(chromium.connects) == 1
    assert chromium.launches == [{"headless": True}]
    assert "version mismatch" in world["heard"][0]
    assert world["started"] == 1


async def test_local_mode_launches_headless_without_a_notice(world, monkeypatch):
    monkeypatch.setenv("GLYPH_AGENT_BROWSER", "local")
    _session(world)
    t, chromium = _tool([])
    await t._ensure_page()
    assert chromium.launches == [{"headless": True}] and chromium.connects == []
    assert t.browser_mode == "local" and world["heard"] == []
    assert world["started"] == 0


@pytest.mark.parametrize("path", ["local", "docker-down", "connect-error", "container"])
async def test_nothing_on_the_host_is_ever_headful(world, monkeypatch, path):
    if path == "local":
        monkeypatch.setenv("GLYPH_AGENT_BROWSER", "local")
    if path == "docker-down":
        world["answer"] = False
    t, chromium = _tool([], connect_error="boom" if path == "connect-error" else None)
    await t._ensure_page()
    for kw in chromium.launches:
        assert kw.get("headless") is True
        assert not any(str(a).startswith("--window-") for a in (kw.get("args") or []))
    if path == "container":
        assert chromium.launches == []


async def test_each_tool_gets_its_own_connection_and_context(world):
    log: list = []
    a, ca = _tool(log)
    b, cb = _tool(log)
    await a._ensure_page()
    await b._ensure_page()
    assert len(ca.connects) == 1 and len(cb.connects) == 1
    assert a._browser is not b._browser
    assert a._context is not b._context
    assert len(ca.browsers[0].contexts) == 1 and len(cb.browsers[0].contexts) == 1


async def test_a_disconnected_browser_is_replaced_not_reused(world):
    t, chromium = _tool([])
    await t._ensure_page()
    first = t._browser
    first.connected = False                        # the container restarted under it
    t._page = None                                 # its page went with it
    await t._ensure_page()
    assert t._browser is not first
    assert len(chromium.connects) == 2
    assert t._page is not None and t._pages == [t._page]


async def test_a_disconnected_browser_with_a_live_looking_page_is_still_replaced(world):
    t, chromium = _tool([])
    await t._ensure_page()
    first = t._browser
    first.connected = False
    t._page.is_closed = lambda: True               # Playwright marks the pages closed on disconnect
    await t._ensure_page()
    assert t._browser is not first and len(chromium.connects) == 2


async def test_the_notice_is_told_to_the_session_once(world, monkeypatch):
    world["answer"] = False
    monkeypatch.setattr(bc, "last_status", "docker-down")
    _session(world)
    t, _ = _tool([])
    await t._ensure_page()
    t2, _ = _tool([])
    await t2._ensure_page()                  # nothing changed: not told again
    assert len(world["heard"]) == 1


async def test_a_notice_nobody_heard_leaves_the_gate_open(world, monkeypatch):
    # I3: the first browser in the process may have no session (a server helper): it must not use
    # the notice up, or the agent's own browser falls back in silence for the rest of the process.
    world["answer"] = False
    monkeypatch.setattr(bc, "last_status", "docker-down")
    t, _ = _tool([])
    await t._ensure_page()                   # no announcer: nobody heard it
    _session(world)
    t2, _ = _tool([])
    await t2._ensure_page()
    assert len(world["heard"]) == 1 and "Docker is not running" in world["heard"][0]


async def test_a_second_fallback_after_the_container_came_back_is_told_again(world, monkeypatch):
    # I5: through `_ensure_page`, not by calling note_container() by hand.
    monkeypatch.setattr(bc, "last_status", "docker-down")
    _session(world)
    world["answer"] = False
    a, _ = _tool([])
    await a._ensure_page()
    await a.close()
    world["answer"] = True
    b, _ = _tool([])
    await b._ensure_page()                   # the container answers again
    assert b.browser_mode == "container"
    world["answer"] = False
    c, _ = _tool([])
    await c._ensure_page()                   # Docker quit again
    assert len(world["heard"]) == 2


async def test_the_notice_never_reaches_the_model(world, monkeypatch):
    world["answer"] = False
    monkeypatch.setattr(bc, "last_status", "docker-down")
    _session(world)
    t, _ = _tool([])

    async def dispatch(args):
        return {"ok": True, "action_done": args.action}

    async def after(args, result):
        return result
    monkeypatch.setattr(t, "_dispatch", dispatch)
    monkeypatch.setattr(t, "_after_action", after)
    res = await t.run(BrowserArgs(action="wait"))
    assert "headless" not in str(res) and "person_notice" not in res
    assert len(world["heard"]) == 1


# ---- I4: a browser that went away under the agent is replaced — and the agent is told -------------

def _stub_actions(t, monkeypatch, calls=None):
    async def dispatch(args):
        if calls is not None:
            calls.append(args.action)
        return {"ok": True, "action_done": args.action}

    async def after(args, result):
        return result
    monkeypatch.setattr(t, "_dispatch", dispatch)
    monkeypatch.setattr(t, "_after_action", after)


async def test_a_restart_is_told_to_the_model_and_stale_handles_are_gone(world, monkeypatch):
    t, chromium = _tool([])
    _stub_actions(t, monkeypatch)
    await t.run(BrowserArgs(action="wait"))
    t._handles = ["stale-handle"]
    t._dialog_answer = {"accept": True, "page": t._page, "live": False, "skipped": 0}
    t._opened = ["x"]
    t._browser.connected = False             # the container restarted
    res = await t.run(BrowserArgs(action="wait"))
    assert "restarted" in res["browser_restarted"]
    assert "cookies" in res["browser_restarted"] and "sign-in" in res["browser_restarted"]
    assert t._handles == [] and t._dialog_answer is None and t._opened == []
    assert len(chromium.connects) == 2
    again = await t.run(BrowserArgs(action="wait"))
    assert "browser_restarted" not in again  # told once


async def test_a_restart_signs_in_again_before_the_action(world, monkeypatch):
    t, _ = _tool([])
    calls: list = []
    _stub_actions(t, monkeypatch, calls)
    signed: list = []

    async def sign_in(args):
        signed.append(args.account)
        t._signed_in_as = args.account
        return {"ok": True, "signed_in_as": args.account}
    monkeypatch.setattr(t, "_sign_in", sign_in)
    await t.run(BrowserArgs(action="wait"))
    t._signed_in_as = "dev"
    t._browser.connected = False
    res = await t.run(BrowserArgs(action="wait"))
    assert signed == ["dev"] and calls == ["wait", "wait"]
    assert "signed in again as 'dev'" in res["browser_restarted"]


async def test_a_restart_whose_sign_in_fails_does_nothing_and_says_so(world, monkeypatch):
    t, _ = _tool([])
    calls: list = []
    _stub_actions(t, monkeypatch, calls)

    async def sign_in(args):
        return {"ok": False, "error": "no password field appeared"}
    monkeypatch.setattr(t, "_sign_in", sign_in)
    await t.run(BrowserArgs(action="wait"))
    t._signed_in_as = "dev"
    t._browser.connected = False
    res = await t.run(BrowserArgs(action="click", element_index=3))
    assert res["ok"] is False and "signing in again as 'dev' failed" in res["error"]
    assert calls == ["wait"]                 # the click never ran on the login page


# ---- I6: a host only this machine reaches is opened in a local browser, once --------------------

class _BlindPage(FakePage):
    def __init__(self, error):
        super().__init__()
        self.error = error
        self.gone: list = []

    async def goto(self, url, **kw):
        self.gone.append(url)
        raise RuntimeError(f"Page.goto: {self.error} at {url}")

    async def wait_for_load_state(self, *a, **k):
        pass


@pytest.mark.parametrize("error", ["net::ERR_NAME_NOT_RESOLVED", "net::ERR_CERT_AUTHORITY_INVALID"])
async def test_a_host_only_this_machine_reaches_is_opened_locally(world, monkeypatch, error):
    _session(world)
    log: list = []
    t, chromium = _tool(log)
    await t._ensure_page()
    assert t.browser_mode == "container"
    blind = _BlindPage(error)
    t._page, t._pages = blind, [blind]

    async def resolves(host):
        return host == "myshop.test"
    monkeypatch.setattr(BrowserTool, "_resolves_here", staticmethod(resolves))
    local_pages: list = []

    class _LocalPage(FakePage):
        async def goto(self, url, **kw):
            local_pages.append(url)
            self.url = url
            return type("R", (), {"status": 200})()

        async def wait_for_load_state(self, *a, **k):
            pass

        async def title(self):
            return "shop"

    async def launch(**kw):
        chromium.launches.append(kw)
        b = FakeBrowser("local", log)

        async def new_context(**k):
            ctx = FakeContext()

            async def new_page():
                return _LocalPage()
            ctx.new_page = new_page
            return ctx
        b.new_context = new_context
        return b
    chromium.launch = launch

    async def read(offset=0):
        return {"ok": True, "text": "the shop"}

    async def no_consent():
        return False
    monkeypatch.setattr(t, "_read", read)
    monkeypatch.setattr(t, "_dismiss_consent", no_consent)
    monkeypatch.setattr(t, "_after_action", lambda args, result: _same(result))
    res = await t.run(BrowserArgs(action="navigate", url="https://myshop.test/"))
    assert res["ok"] is True, res
    assert chromium.launches == [{"headless": True}]
    assert local_pages == ["https://myshop.test/"]
    assert t.browser_mode == "local" and "browser.close:container" in log
    assert "moved to this machine" in res["browser_switched"]
    assert len(world["heard"]) == 1 and "myshop.test" in world["heard"][0]


async def _same(result):
    return result


async def test_a_host_this_machine_cannot_resolve_either_is_not_retried(world, monkeypatch):
    t, chromium = _tool([])
    await t._ensure_page()
    blind = _BlindPage("net::ERR_NAME_NOT_RESOLVED")
    t._page, t._pages = blind, [blind]

    async def resolves(host):
        return False
    monkeypatch.setattr(BrowserTool, "_resolves_here", staticmethod(resolves))
    with pytest.raises(RuntimeError, match="ERR_NAME_NOT_RESOLVED"):
        await t._navigate(BrowserArgs(action="navigate", url="https://nowhere.invalid/"))
    assert chromium.launches == [] and t.browser_mode == "container"


async def test_close_disconnects_then_stops_the_driver(world):
    log: list = []
    t, _ = _tool(log)
    await t._ensure_page()
    await t.close()
    assert log == ["browser.close:container", "pw.stop"]
    assert t._browser is None and t._pw is None


async def test_a_connect_cancelled_mid_way_is_reaped(world):
    import asyncio
    log: list = []
    t, chromium = _tool(log)

    async def slow_connect(endpoint, **kw):
        await asyncio.sleep(0.3)
        b = FakeBrowser("container", log)
        return b
    chromium.connect = slow_connect
    t._launch_timeout = 0.05
    with pytest.raises((asyncio.TimeoutError, asyncio.CancelledError)):
        await t._ensure_page()
    assert t._browser is None
    for _ in range(40):
        await asyncio.sleep(0.05)
        if "browser.close:container" in log:
            break
    assert "browser.close:container" in log


# ---- wiring: every registry a run builds lets go of its OWN container browser ----------------------

async def test_every_registry_a_run_builds_closes_its_own_container_browser(world, db, tmp_path):
    """A run builds a registry for itself and one per sub-agent, and each BrowserTool holds its own
    container Chromium. A sub-agent's must be let go when the sub-agent ends — by its own release
    path, BEFORE the run's end-of-run sweep — or a long run holds one container Chromium per
    sub-agent at once, and the container's eight slots run out. Driven through a real Engine."""
    from glyph.agent.engine import Engine
    from glyph.agent.llm import AssistantTurn, ToolCall
    from glyph.builtin.tools import DelegateTool
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry

    log: list = []
    tools: list = []

    class _ContainerBrowser(BrowserTool):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._pw = FakePlaywright(FakeChromium(log), log)
            self.tag = f"reg{len(tools)}"
            tools.append(self)

        async def close(self):
            if self._browser is not None:
                log.append(f"close:{self.tag}")
            await super().close()

    def registry_factory(store=None, disabled=None):
        disabled = set(disabled or set())
        return ToolRegistry([t for t in (DelegateTool(), _ContainerBrowser()) if t.name not in disabled])

    class _LLM:
        """Answers each run from its own script: the delegate returns at once (background, 9/10),
        so the orchestrator and its sub-agent ask in turns that interleave."""
        def __init__(self):
            self.scripts = {
                "main": [AssistantTurn("", [ToolCall("c1", "delegate", json.dumps({"task": "open the page"}))]),
                         AssistantTurn("All done.", [])],             # the orchestrator's wrap-up
                "sub": [AssistantTurn("", [ToolCall("b1", "browser", json.dumps({"action": "wait", "ms": 1}))]),
                        AssistantTurn("Looked at it.", [])],          # the sub-agent's answer
            }
            self.i = {"main": 0, "sub": 0}

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            first = next((m for m in messages if m.get("role") == "user"), {})
            who = "sub" if str(first.get("content", "")).strip() == "open the page" else "main"
            turns = self.scripts[who]
            t = turns[min(self.i[who], len(turns) - 1)]
            self.i[who] += 1
            return t

    llm = _LLM()
    await db.create_project("p1", "P", root_dir="")
    await db.create_session("s1", "p1", "S")
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm, registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    before_sweep: dict = {}
    _sweep = engine._close_run_browsers

    async def _spy():
        before_sweep.setdefault("log", list(log))
        return await _sweep()
    engine._close_run_browsers = _spy

    engine.start()
    await engine.enqueue("s1", "p1", "open the page with a helper")
    await engine.resume()
    await engine.queue_idle()

    opened = [t for t in tools if t.browser_mode == "container"]
    assert opened, "no registry opened a container browser — the test is not exercising the path"
    assert before_sweep.get("log") is not None, "the run never reached its end-of-run teardown"
    for t in opened:
        assert f"close:{t.tag}" in before_sweep["log"], (
            f"{t.tag}'s container browser was still open when the run ended "
            f"(closed before the sweep: {before_sweep['log']})")
        assert log.count(f"close:{t.tag}") == 1
