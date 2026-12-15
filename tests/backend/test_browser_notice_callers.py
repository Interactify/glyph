"""I3: the headless-fallback notice reaches the person — whoever opened the browser first.

The notice is told through `browser_container.announcer`, which a run sets to its session's event bus
(the engine's `_run`; `run_agent` itself when nothing outer did). The once-gate closes only when a
session heard it. So a browser opened by a caller with no session (a server helper, an autopilot
design review) cannot use the notice up, and a browser opened inside a run — the main loop's, a
sub-agent's, `preview`'s own — says it to that run's session.

Fakes only: Playwright's `async_playwright` is replaced, so no driver and no Chromium start; every
fake page implements `is_closed()` and every fake browser `is_connected()`.
"""
from __future__ import annotations

import json

import pytest

from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.tools import browser_container as bc
from glyph.tools.base import ToolRegistry
from glyph.tools.browser import BrowserTool


class _Page:
    url = "about:blank"

    def is_closed(self):
        return False

    def on(self, *a, **k):
        pass


class _Context:
    async def new_page(self):
        return _Page()

    def on(self, *a, **k):
        pass

    async def route(self, *a, **k):
        pass


class _Browser:
    def is_connected(self):
        return True

    async def new_context(self, **kw):
        return _Context()

    async def close(self):
        pass


class _Chromium:
    def __init__(self):
        self.launches: list = []

    async def launch(self, **kw):
        self.launches.append(kw)
        return _Browser()


class _Pw:
    def __init__(self, chromium):
        self.chromium = chromium

    async def stop(self):
        pass


@pytest.fixture
def docker_down(monkeypatch):
    """Docker is down; every BrowserTool anywhere gets a fake Playwright, and its actions answer
    without a page (the browser START is what is under test)."""
    monkeypatch.setenv("GLYPH_AGENT_BROWSER", "auto")
    monkeypatch.setattr(bc, "_announced", None)
    monkeypatch.setattr(bc, "last_status", "docker-down")
    monkeypatch.setattr(bc, "last_probe", "silent", raising=False)
    monkeypatch.setattr(bc, "_live_fallbacks", 0, raising=False)

    async def silent(timeout=1.5, *, probe=None):
        return False
    monkeypatch.setattr(bc, "answering", silent)
    monkeypatch.setattr(bc, "schedule_start", lambda: None)
    chromium = _Chromium()

    class _Starter:
        async def start(self):
            return _Pw(chromium)
    import playwright.async_api
    monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: _Starter())

    async def dispatch(self, args):
        return {"ok": True, "action_done": args.action, "text": "", "url": "http://127.0.0.1:5173/"}

    async def after(self, args, result):
        return result
    monkeypatch.setattr(BrowserTool, "_dispatch", dispatch)
    monkeypatch.setattr(BrowserTool, "_after_action", after)
    return chromium


class _LLM:
    def __init__(self, turns):
        self.turns = list(turns)
        self.seen: list = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.seen.append(json.dumps(messages, default=str))
        return self.turns[len(self.seen) - 1]


def _notices(events):
    return [e for e in events if e.type == "notice" and "headless" in e.message]


async def _a_loop_browser_run():
    from glyph.agent.loop import run_agent
    events: list = []
    llm = _LLM([
        AssistantTurn("", [ToolCall("b1", "browser", json.dumps({"action": "navigate",
                                                                  "url": "http://127.0.0.1:5173/"}))]),
        AssistantTurn("done", []),
    ])
    browser = BrowserTool()
    try:
        await run_agent("look", llm, ToolRegistry([browser]), events.append)
    finally:
        await browser.close()
    return events, llm


async def test_a_server_helper_first_does_not_use_the_notice_up(docker_down):
    from glyph import server
    await server._capture_page_text("http://127.0.0.1:5173/")      # no session: nobody to tell
    assert docker_down.launches == [{"headless": True}]
    events, llm = await _a_loop_browser_run()
    notices = _notices(events)
    assert len(notices) == 1 and "Docker is not running" in notices[0].message
    assert all("Docker is not running" not in m for m in llm.seen)   # the model never sees it


async def test_a_design_capture_first_does_not_use_the_notice_up(docker_down):
    from glyph import server
    try:
        await server._capture_design("http://127.0.0.1:5173/")
    except Exception:
        pass                                   # its own reading of a stub page is not under test
    assert docker_down.launches, "the helper never opened a browser — the test is not exercising it"
    events, _ = await _a_loop_browser_run()
    assert len(_notices(events)) == 1


async def test_preview_inside_a_run_tells_that_run(docker_down):
    from glyph.agent.loop import run_agent
    from glyph.tools.preview import PreviewTool

    async def status(*a):
        return {"preview": {"url": "http://127.0.0.1:5173/"}}

    preview = PreviewTool(lambda: (["app"], "p1"), status=status, start=status)
    events: list = []
    llm = _LLM([AssistantTurn("", [ToolCall("p1", "preview", "{}")]), AssistantTurn("done", [])])
    await run_agent("look at it", llm, ToolRegistry([preview]), events.append)
    notices = _notices(events)
    assert len(notices) == 1 and "Docker is not running" in notices[0].message


async def test_an_outer_announcer_is_not_replaced_by_run_agent(docker_down):
    # The engine's own (a notice of the RUN, not of a sub-agent) must survive a nested run_agent.
    heard: list = []

    def outer(sentence):
        heard.append(sentence)
        return True
    token = bc.announcer.set(outer)
    try:
        events, _ = await _a_loop_browser_run()
    finally:
        bc.announcer.reset(token)
    assert len(heard) == 1 and _notices(events) == []


async def test_the_engine_tells_the_session_even_from_a_sub_agent(docker_down, db, tmp_path):
    from glyph.agent.engine import Engine
    from glyph.builtin.tools import DelegateTool
    from glyph.knowledge.store import KnowledgeStore

    sent: list = []

    class _Seq:
        def __init__(self):
            self.turns = [
                AssistantTurn("", [ToolCall("c1", "delegate", json.dumps({"task": "open the page"}))]),
                AssistantTurn("", [ToolCall("b1", "browser", json.dumps({"action": "navigate",
                                                                          "url": "http://127.0.0.1:5173/"}))]),
                AssistantTurn("Looked.", []),
                AssistantTurn("Done.", []),
            ]
            self.i = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            t = self.turns[min(self.i, len(self.turns) - 1)]
            self.i += 1
            return t

    llm = _Seq()
    await db.create_project("p1", "P", root_dir="")
    await db.create_session("s1", "p1", "S")
    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=lambda store=None, disabled=None: ToolRegistry(
            [t for t in (DelegateTool(), BrowserTool()) if t.name not in set(disabled or ())]),
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=sent.append, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "open the page with a helper")
    await engine.resume()
    await engine.queue_idle()
    notices = [d for d in sent if d.get("type") == "notice" and "headless" in d.get("message", "")]
    assert len(notices) == 1, notices
    assert notices[0]["session_id"] == "s1"
    assert not notices[0].get("delegation_id"), "a sub-agent's browser told its collapsed thread"
