"""Approval manager — the 'boss approves' safety net.

When approval mode is on, risky shell commands pause and wait for the user to
approve or deny. The running task blocks on a future until a REST call resolves
it (or it times out and is denied).

It also remembers the PAYLOAD of each pending prompt (clarify/blocked/approval/
password/…) so the frontend can re-fetch and re-show prompts after a refresh —
a prompt the user must answer must never silently vanish while the run waits.

And it is the BACKSTOP for runs nobody is watching. Each gate in the engine decides for itself what
"no human" means (see `unattended_decision`) and answers before it ever emits a prompt. This is the
net under that: a prompt that reaches `request()` anyway — a call site added later, one missed — is
answered here instead of waiting forever, because in an unattended run "wait for the user" means
"stop the shift until someone happens to look".
"""
from __future__ import annotations

import asyncio
from typing import Callable

from glyph.agent.humanwait import waiting_for_person

#: What each prompt type resolves to when nobody is there to answer. Per type, not one blanket
#: value: each caller unpacks a different shape, so a flat False would hand `clarify` the string
#: "False" and read as a denial where the honest answer is "nobody is here".
UNATTENDED_ANSWERS: dict[str, object] = {
    "approval_requested": True,
    "blocked_task": {"action": "skip"},
    "verify_escalation": "stop",
    "password_requested": "",
    # Computer use is never unattended: an app card nobody is there to see is a no, explicitly.
    "app_access_requested": False,
    "clarify_requested": ("No one is available to answer — this run is unattended. Decide it "
                          "yourself on the evidence you have, and say plainly in your final "
                          "message what you assumed."),
}


class ApprovalManager:
    def __init__(self, unattended: Callable[[str], bool] | None = None):
        self._pending: dict[str, asyncio.Future] = {}
        self._prompts: dict[str, dict] = {}  # id -> event payload, for refresh rehydration
        #: `(session_id) -> bool`: is this a run nobody is watching? Injected by the server so this
        #: module stays free of engine state. None (the default) = every run is attended.
        self.unattended = unattended
        #: `(session_id) -> None`, called whenever a prompt of that session is raised or settled —
        #: every way one enters or leaves `_prompts` goes through `_changed`. The server hangs the
        #: `session_needs_you` broadcast on it. None = nobody is told.
        self.on_change: Callable[[str], None] | None = None

    def _changed(self, payload: dict | None) -> None:
        sid = (payload or {}).get("session_id")
        if sid and self.on_change is not None:
            try:
                self.on_change(str(sid))
            except Exception:           # noqa: BLE001 — telling must never break the prompt
                pass

    def note_prompt(self, payload: dict) -> None:
        """Record a pending prompt's payload (its emitted event data) keyed by id, so it can be
        re-served to a freshly-loaded frontend. Cleared when the prompt is resolved or times out."""
        pid = payload.get("id")
        if pid:
            new = pid not in self._prompts
            self._prompts[pid] = payload
            if new:
                self._changed(payload)

    def pending(self, session_id: str | None = None) -> list[dict]:
        """Pending prompt payloads, optionally filtered to one session — for refresh rehydration."""
        return [p for p in self._prompts.values()
                if session_id is None or p.get("session_id") == session_id]

    def resolve(self, approval_id: str, value=True) -> None:
        self._changed(self._prompts.pop(approval_id, None))
        fut = self._pending.pop(approval_id, None)
        if fut and not fut.done():
            fut.set_result(value)

    def deny_session(self, session_id: str) -> None:
        """Deny (resolve False) every pending prompt for a session — called when the run is stopped,
        so a request() waiting with no timeout doesn't hang forever."""
        for pid in [pid for pid, p in list(self._prompts.items())
                    if p.get("session_id") == session_id]:
            if (self._prompts[pid].get("type") in ("blocked_task", "branch_conflict")
                    and pid not in self._pending):
                # Nothing waits on a decision card — its task stays blocked (its branch stays kept)
                # after the Stop, and the card is how a refresh still shows the question.
                continue
            self.resolve(pid, False)

    def _unattended_answer(self, approval_id: str):
        """The answer to give without waiting, or None when this prompt must be waited on.

        The session comes from the payload `note_prompt` recorded microseconds ago in the same
        `emit`. A prompt we cannot attribute is treated as ATTENDED: guessing the other way would
        auto-answer a real user's question."""
        if self.unattended is None:
            return None
        payload = self._prompts.get(approval_id) or {}
        session_id = payload.get("session_id")
        if not session_id or not self.unattended(str(session_id)):
            return None
        return UNATTENDED_ANSWERS.get(str(payload.get("type") or ""), False)

    async def request(self, approval_id: str, timeout: float | None = None):
        """Wait for the user's decision. timeout=None (default) waits INDEFINITELY — an approval must
        never time out and make the agent go try other things (which piles up stale prompts); the user
        answers when they're back, or stops the session (which denies via deny_session). A caller can
        still pass an explicit timeout for bounded flows."""
        answer = self._unattended_answer(approval_id)
        if answer is not None:
            self._changed(self._prompts.pop(approval_id, None))
            return answer
        fut: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending[approval_id] = fut
        try:
            # From here until they answer, the clock is a PERSON's. Every gate asks from inside a
            # tool's bounded call (shell, python, files, GitHub, MCP …), and that bound is there to
            # stop a hung subprocess — not to time somebody reading a card. Unmarked, the loop's
            # TOOL_TIMEOUT ran out under a person (2026-10-02: three `rm -rf /tmp/…` cards, each
            # reported as "tool 'shell' timed out after 180s" for a command that never ran).
            # Marked here, once, so no gate can forget it — as `_password_for` does for passwords.
            with waiting_for_person():
                if timeout is None:
                    return await fut
                async with asyncio.timeout(timeout):
                    return await fut
        except asyncio.TimeoutError:
            return False  # no response within a bounded wait → deny, to be safe
        finally:
            self._pending.pop(approval_id, None)   # resolved / timed out / denied → clear
            self._changed(self._prompts.pop(approval_id, None))
