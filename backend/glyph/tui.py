"""Fullscreen Textual TUI for `glyph chat`.

A scrollable conversation log, a live streaming area, an input, and a persistent
status bar (model · context used/limit/% · live elapsed timer). Slash commands and
Ctrl-C to interrupt the running task. Shares state with the desktop app via the
same backend.
"""
from __future__ import annotations

import json
import time

import httpx
from rich.markdown import Markdown
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.widgets import Input, RichLog, Static

from glyph import config
from glyph.persistence.answers import is_own_answer

BASE = f"http://{config.SERVER_HOST}:{config.SERVER_PORT}"
WS = f"ws://{config.SERVER_HOST}:{config.SERVER_PORT}/ws"
DEFAULT_PROJECT = "default"


class GlyphTUI(App):
    CSS = """
    Screen { background: #0c1011; }
    #log { height: 1fr; background: #0c1011; padding: 0 1; }
    #draft { height: auto; max-height: 10; color: #9fe9dc; padding: 0 1; }
    #prompt { background: #14191b; border: tall #233033; color: #e3eaec; }
    #prompt:focus { border: tall #2dd4bf; }
    #status { dock: bottom; height: 1; background: #0a0f10; color: #88989c; padding: 0 1; }
    """
    BINDINGS = [("ctrl+c", "stop", "Stop / Quit")]

    def __init__(self, project_id: str, session_id: str):
        super().__init__()
        self.project_id = project_id
        self.session_id = session_id
        self.running = False
        self.run_start = 0.0
        self.used = 0
        self.limit = 0
        self.model = ""
        self.answer = ""
        self.reasoning = ""

    def compose(self) -> ComposeResult:
        yield RichLog(id="log", wrap=True, markup=False, highlight=False)
        yield Static("", id="draft")
        yield Input(id="prompt", placeholder="Type a task…  (/help · Ctrl-C to interrupt)")
        yield Static("", id="status")

    def on_mount(self) -> None:
        self.query_one("#prompt", Input).focus()
        self._load_history()
        self.ws_worker()
        self.set_interval(1.0, self._refresh_status)
        self._refresh_status()

    def _log(self) -> RichLog:
        return self.query_one("#log", RichLog)

    def _render_draft(self) -> None:
        # dim chain-of-thought above the (cyan) answer-in-progress
        out = Text()
        if self.reasoning:
            tail = "\n".join(self.reasoning.splitlines()[-5:])  # last 5 lines
            out.append("💭 " + tail + "\n", style="#5b6b6f italic")
        out.append(self.answer + "▌", style="#9fe9dc")
        self.query_one("#draft", Static).update(out)

    def _load_history(self) -> None:
        try:
            rows = httpx.get(f"{BASE}/api/sessions/{self.session_id}/messages", timeout=10).json()
        except Exception:
            rows = []
        log = self._log()
        for r in rows:
            if r["role"] == "user":
                log.write(Text(f"› {r['content']}", style="bold"))
            elif is_own_answer(r):              # not a sub-agent's row on this session
                log.write(Markdown(r["content"]))
            elif r.get("role") == "error" and not r.get("delegation_id"):
                # the run's own failure, as the live run_error line says it
                log.write(Text(f"  error: {r.get('content', '')}", style="#e0686b"))

    def _refresh_status(self) -> None:
        ctx = f"ctx {self.used:,}/{self.limit:,} ({round(self.used / self.limit * 100)}%)" if self.limit else "ctx —"
        model = f"  ·  {self.model}" if self.model else ""
        timer = f"  ·  ⏱ {int(time.time() - self.run_start)}s  ·  thinking…" if self.running and self.run_start else ""
        self.query_one("#status", Static).update(Text(f"{ctx}{model}{timer}", style="#88989c"))

    @work(exclusive=True)
    async def ws_worker(self) -> None:
        import asyncio

        import websockets

        while True:
            try:
                async with websockets.connect(WS) as ws:
                    async for raw in ws:
                        e = json.loads(raw)
                        if e.get("session_id") in (self.session_id, None):
                            self._handle(e)
            except Exception:
                await asyncio.sleep(2)  # backend down/dropped — reconnect

    def _handle(self, e: dict) -> None:
        t = e.get("type")
        log = self._log()
        if t == "run_started":
            self.running = True
            self.run_start = time.time()
            self.answer = ""
            self.reasoning = ""
            self.model = e.get("model") or self.model
            self.query_one("#draft", Static).update("")
        elif t == "assistant_token":
            self.answer += e["delta"]
            self._render_draft()
        elif t == "reasoning_token":
            self.reasoning += e["delta"]
            self._render_draft()
        elif t == "tool_call_start":
            if e.get("tool") not in ("checklist", "plan"):   # "plan": its name in older sessions
                log.write(Text(f"  → {e['tool']} {e.get('args_raw', '')[:80]}", style="#5fbfae"))
        elif t == "tool_call_result":
            if e.get("tool") in ("checklist", "plan"):
                steps = (e.get("result") or {}).get("steps", [])
                marks = {"done": "✓", "active": "▶", "pending": "·"}
                log.write(Text("  checklist: " + "  ".join(f"{marks.get(s['status'], '·')} {s['text']}" for s in steps), style="#2dd4bf"))
            else:
                mark = "✓" if e.get("ok") else "✗"
                ms = e.get("ms")
                log.write(Text(f"  {mark} {e['tool']}: {e.get('summary', '')}" + (f" ({ms}ms)" if ms is not None else ""),
                               style="#2dd4bf" if e.get("ok") else "#e0686b"))
        elif t == "assistant_message_complete":
            self.query_one("#draft", Static).update("")
            log.write(Markdown(e["content"]))
            if self.run_start:
                log.write(Text(f"  {(time.time() - self.run_start):.1f}s", style="dim"))
        elif t == "context_usage":
            self.used = e["used"]
            self.limit = e["limit"]
        elif t == "context_compressed":
            log.write(Text("  [context compressed]", style="dim"))
        elif t == "approval_requested":
            log.write(Text(f"  ⚠ approve in the app: {e.get('command', '')}", style="#d4a72d"))
        elif t == "run_error":
            self.running = False
            self.query_one("#draft", Static).update("")
            log.write(Text(f"  error: {e.get('message', '')}", style="#e0686b"))
        elif t == "run_finished":
            self.running = False
            self.query_one("#draft", Static).update("")
        self._refresh_status()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        self.query_one("#prompt", Input).value = ""
        if not text:
            return
        if text.startswith("/"):
            await self._slash(text)
            return
        self._log().write(Text(f"› {text}", style="bold"))
        try:
            async with httpx.AsyncClient() as c:
                await c.post(f"{BASE}/api/sessions/{self.session_id}/tasks", json={"text": text}, timeout=15)
        except Exception as ex:
            self._log().write(Text(f"  failed to send: {ex}", style="#e0686b"))

    async def _slash(self, text: str) -> None:
        cmd, *rest = text[1:].split()
        arg = " ".join(rest)
        log = self._log()
        async with httpx.AsyncClient() as c:
            if cmd in ("quit", "exit"):
                self.exit()
            elif cmd == "help":
                log.write(Text("/new [title] · /sessions · /switch <id> · /model <cat> · /compress · /stop · /quit", style="dim"))
            elif cmd == "new":
                s = (await c.post(f"{BASE}/api/projects/{self.project_id}/sessions", json={"title": arg or "CLI chat"})).json()
                await self._switch(s["id"])
            elif cmd == "sessions":
                for s in (await c.get(f"{BASE}/api/projects/{self.project_id}/sessions")).json():
                    mark = "→" if s["id"] == self.session_id else " "
                    log.write(Text(f" {mark} {s['id'][:8]}  {s['status']:<8} {s['title']}", style="dim"))
            elif cmd == "switch" and arg:
                ss = (await c.get(f"{BASE}/api/projects/{self.project_id}/sessions")).json()
                m = next((s for s in ss if s["id"].startswith(arg)), None)
                if m:
                    await self._switch(m["id"])
                else:
                    log.write(Text("unknown session", style="#e0686b"))
            elif cmd == "model" and arg:
                await c.patch(f"{BASE}/api/sessions/{self.session_id}", json={"category": arg})
                log.write(Text(f"model category: {arg}", style="dim"))
            elif cmd == "compress":
                await c.post(f"{BASE}/api/sessions/{self.session_id}/compress")
                log.write(Text("compressing…", style="dim"))
            elif cmd == "stop":
                await c.post(f"{BASE}/api/sessions/{self.session_id}/stop")
            else:
                log.write(Text("unknown command — /help", style="dim"))

    async def _switch(self, sid: str) -> None:
        self.session_id = sid
        self.answer = ""
        self.running = False
        self._log().clear()
        self.query_one("#draft", Static).update("")
        self._load_history()
        self._refresh_status()

    def action_stop(self) -> None:
        if self.running:
            try:
                httpx.post(f"{BASE}/api/sessions/{self.session_id}/stop", timeout=5)
            except Exception:
                pass
        else:
            self.exit()


def run_chat(project_id: str | None, session_id: str | None) -> None:
    project_id = project_id or DEFAULT_PROJECT
    if not session_id:
        session_id = httpx.post(f"{BASE}/api/projects/{project_id}/sessions",
                                json={"title": "CLI chat"}, timeout=15).json()["id"]
    GlyphTUI(project_id, session_id).run()
