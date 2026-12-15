"""A computer-use rig for tests: the fake driver behind a real `McpManager`, a real `Controller`, a
real `ApprovalManager`, and a `ComputerTool` bound the way the engine binds it. Nothing here can
reach the desktop: the manager is in-memory and the daemon starter is a counter."""
from __future__ import annotations

import asyncio

from glyph.agent import events as ev
from glyph.agent.approval import ApprovalManager
from glyph.agent.engine import _PROMPT_EVENT_TYPES, unattended_decision
from glyph.mcp.manager import McpManager
from glyph.plugins.computer.control import Controller
from glyph.plugins.computer.tool import ComputerTool
from tests.backend.plugins.computer.fake_cua import FakeState, make_fake_cua


class Rig:
    def __init__(self, state: FakeState | None = None, approvals: ApprovalManager | None = None):
        self.state = state or FakeState()
        self.managers: list[McpManager] = []
        self.events: list[dict] = []
        self.approvals = approvals or ApprovalManager()
        self.daemon_calls = 0
        self.controller = Controller(manager_factory=self._factory, ensure_daemon=self._daemon)

    async def _factory(self) -> McpManager:
        mgr = McpManager.in_memory({"cua-driver": make_fake_cua(self.state)})
        self.managers.append(mgr)
        return mgr

    async def _daemon(self) -> None:
        self.daemon_calls += 1

    def emit_for(self, sid: str):
        def emit(event) -> None:
            data = event.model_dump()
            data["session_id"] = sid
            self.events.append(data)
            if data.get("type") in _PROMPT_EVENT_TYPES:
                self.approvals.note_prompt(data)
        return emit

    def tool(self, sid: str = "s1", *, attended: bool = True, vision: bool = True,
             kind: str = "normal") -> ComputerTool:
        t = ComputerTool(self.controller)
        emit = self.emit_for(sid)

        def refuse(what: str) -> bool:
            allow, said = unattended_decision("computer")
            emit(ev.Notice(message=f"{'⚙' if allow else '⛔'} {said}: {what[:200]}"))
            return allow

        t.bind_run(session_id=sid, kind=kind, emit=emit, approvals=self.approvals,
                   attended=lambda: attended, refuse_unattended=refuse, vision=lambda: vision)
        return t

    def of(self, type_: str, sid: str | None = None) -> list[dict]:
        return [e for e in self.events if e["type"] == type_ and (sid is None or e["session_id"] == sid)]

    async def call(self, tool: ComputerTool, **args) -> dict:
        return await tool.run(tool.args_model(**args))

    async def answer_next_card(self, allow: bool, *, timeout: float = 5.0) -> dict:
        """Wait for the next unanswered app card and answer it."""
        async with asyncio.timeout(timeout):
            while True:
                pending = [p for p in self.approvals.pending()
                           if p.get("type") == "app_access_requested"]
                if pending:
                    card = pending[0]
                    self.approvals.resolve(card["id"], allow)
                    return card
                await asyncio.sleep(0.01)

    async def open(self, tool: ComputerTool, app: str, *, allow: bool = True, **extra) -> dict:
        task = asyncio.create_task(self.call(tool, action="open", app=app, **extra))
        answer = asyncio.create_task(self.answer_next_card(allow))
        done, _ = await asyncio.wait({task, answer}, return_when=asyncio.FIRST_COMPLETED)
        if task in done:                     # no card was needed (already granted) or refused
            answer.cancel()
            return task.result()
        return await task

    async def close(self) -> None:
        await self.controller.shutdown()
        for m in self.managers:
            await m.shutdown()


async def settled(rig: Rig, task: asyncio.Task, *, timeout: float = 10.0) -> None:
    """Wait until the call has either raised its card or finished — never a fixed sleep: under a
    loaded parallel suite the connect and the reads before the card take longer than any guess."""
    async with asyncio.timeout(timeout):
        while not (rig.of("app_access_requested") or task.done()):
            await asyncio.sleep(0.01)
