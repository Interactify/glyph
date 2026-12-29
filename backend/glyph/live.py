"""What a running session has said that is not yet written down.

A run's steps reach the database at task boundaries (`should_flush_now`, `flush_persist`), and its
answer only when the answer completes. So a screen that opened a session mid-run — a reload, a
second tab, the phone — showed "running" with nothing moving until the next message landed. The
socket has no replay.

Every session event that passes the hub gets a `seq` (per session, rising for the life of this
process) and this process's `epoch`. While a run is open (`begin` … `end`), a compacted copy of each
event is kept in the session's tail until the engine has written it (`persisted`). A join reads the
tail and the timeline under `lock(session_id)`, which the engine's flush also holds, so between them
every event is in exactly one place."""
from __future__ import annotations

import asyncio
import json
import threading
import uuid

EPOCH = uuid.uuid4().hex
PROGRESS_CAP = 4096
TOOL_DELTA_CAP = 131_072
RESULT_CAP = 8192
TAIL_CAP_BYTES = 4_000_000

_TOKENS = ("assistant_token", "reasoning_token")
#: What writes a voice's streamed text as a row: a draft becomes a `thought` at the step it led to,
#: and the answer — with its reasoning — when it completes. Until then the text is carried
#: (`_persist(streams=…)`), not written, so its tokens must stay in the tail through a flush.
_WRITES = {"assistant_token": ("tool_call_start", "assistant_message_complete"),
           "reasoning_token": ("assistant_message_complete",)}
_NEVER = ("screenshot",)
#: A step is written as one row at its RESULT; its start is only carried (`_start_args`). With
#: parallel calls, or a sibling sub-agent's flush, a start can be behind the line while its step
#: still runs — it stays here until its own result is written.
_STEP = ("tool_call_start", "tool_call_progress")
#: What the slice derives live UI from and `_persist` never writes: the cockpit header, the current
#: task, the meters, the operated app. Each one says the whole state, so only the latest of a kind
#: and voice is kept through a flush — dropped, a joiner after the first plan leaf had no header.
_STATE = ("run_started", "activity_phase", "context_usage", "loop_progress", "computer_status",
          "session_status", "run_finished")


def _voice(d: dict) -> tuple:
    return (d.get("delegation_id") or "", d.get("actor") or "")


def _size(d: dict) -> int:
    return len(json.dumps(d, default=str))


class LiveRegistry:
    def __init__(self) -> None:
        # emit is synchronous but not always on the loop thread (a model client's own callbacks)
        self._mu = threading.Lock()
        self._seq: dict[str, int] = {}
        self._tail: dict[str, list[dict]] = {}
        self._bytes: dict[str, int] = {}
        self._truncated: dict[str, bool] = {}
        self._evicted: dict[str, int] = {}     # the highest seq the cap dropped while unwritten
        self._sticky: dict[str, bool] = {}     # the cap dropped what no write will bring back
        self._persisted: dict[str, int] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def stamp(self, data: dict) -> None:
        sid = data.get("session_id")
        if not sid:
            return
        with self._mu:
            n = self._seq.get(sid, 0) + 1
            self._seq[sid] = n
            data["seq"] = n
            data["epoch"] = EPOCH
            tail = self._tail.get(sid)
            if tail is not None and data.get("type") not in _NEVER:
                self._append(sid, tail, data)

    def _append(self, sid: str, tail: list[dict], data: dict) -> None:
        t = data.get("type")
        last = tail[-1] if tail else None
        # Only an unbroken run of seqs: a screen that saw the first part of an entry carries on by
        # cutting off what it saw, and counts it the same way (sessionState `foldRun`). Across a
        # screenshot, or an entry a flush trimmed, the two used to disagree on where a run began.
        if (t in _TOKENS and last is not None and last.get("type") == t and _voice(last) == _voice(data)
                and last["seq"] == data["seq"] - 1):
            last["delta"] = last.get("delta", "") + data.get("delta", "")
            last["seq"] = data["seq"]
            self._bytes[sid] += len(data.get("delta", ""))
        elif (t == "tool_call_progress" and last is not None and last.get("type") == t
              and last.get("id") == data.get("id")):
            before = _size(last)
            # A progress text is the whole state ("step 12/40") and every screen replaces the one
            # it shows; joined, it read "step 1/40step 2/40" (residual R1).
            last["text"] = str(data.get("text", ""))[-PROGRESS_CAP:]
            last["seq"] = data["seq"]
            self._bytes[sid] += _size(last) - before
        elif (t == "tool_call_delta" and last is not None and last.get("type") == t
              and _voice(last) == _voice(data) and last.get("index") == data.get("index")
              and last["seq"] == data["seq"] - 1):
            before = _size(last)
            if data.get("reset"):
                last["args_delta"] = str(data.get("args_delta", ""))[:TOOL_DELTA_CAP]
                last["reset"] = True
            else:
                cur = str(last.get("args_delta", ""))
                if len(cur) < TOOL_DELTA_CAP:
                    last["args_delta"] = (cur + str(data.get("args_delta", "")))[:TOOL_DELTA_CAP]
            if data.get("id"):
                last["id"] = data["id"]
            if data.get("tool"):
                last["tool"] = data["tool"]
            last["seq"] = data["seq"]
            self._bytes[sid] += _size(last) - before
        else:
            entry = dict(data)
            entry["seq_first"] = data["seq"]
            if t == "tool_call_progress":
                entry["text"] = str(entry.get("text", ""))[-PROGRESS_CAP:]
            elif t == "tool_call_delta":
                entry["args_delta"] = str(entry.get("args_delta", ""))[:TOOL_DELTA_CAP]
            elif t == "tool_call_result":
                raw = json.dumps(entry.get("result"), default=str)
                if len(raw) > RESULT_CAP:
                    entry["result"] = {"truncated": True, "preview": raw[:RESULT_CAP]}
            tail.append(entry)
            self._bytes[sid] = self._bytes.get(sid, 0) + _size(entry)
        while self._bytes[sid] > TAIL_CAP_BYTES and len(tail) > 1:
            gone = tail.pop(0)
            self._bytes[sid] -= _size(gone)
            self._truncated[sid] = True
            now = self._seq[sid]
            if self._unwritten(gone, tail, now):
                # Nothing said so far would write it: the run's start, a step with no result yet,
                # a stream with no writer. Behind the line it is still in no row, and clearing
                # `truncated` there hid the loss: tail empty, no note (residual R2).
                self._sticky[sid] = True
            else:
                # Released by something already here, so written once that is: by `now` at most.
                held = now if gone.get("type") in _TOKENS + _STEP + _STATE + ("tool_call_delta",) else gone["seq"]
                self._evicted[sid] = max(self._evicted.get(sid, 0), held)

    def begin(self, session_id: str) -> None:
        with self._mu:
            self._tail[session_id] = []
            self._bytes[session_id] = 0
            self._truncated[session_id] = False
            self._evicted[session_id] = 0
            self._sticky[session_id] = False

    def persisted(self, session_id: str, upto_seq: int) -> None:
        with self._mu:
            self._persisted[session_id] = max(self._persisted.get(session_id, 0), upto_seq)
            tail = self._tail.get(session_id)
            if not tail:
                return
            keep = [e for i, e in enumerate(tail)
                    if e["seq"] > upto_seq or self._unwritten(e, tail[i + 1:], upto_seq)]
            self._tail[session_id] = keep
            self._bytes[session_id] = sum(_size(e) for e in keep)
            # Once every entry the cap dropped is behind the line, the database has what it lost.
            if upto_seq >= self._evicted.get(session_id, 0) and not self._sticky.get(session_id):
                self._truncated[session_id] = False

    @staticmethod
    def _unwritten(e: dict, later: list[dict], upto: int) -> bool:
        """Whether an entry at or before the persisted line is still in no row of the database."""
        t = e.get("type")
        did = e.get("delegation_id")
        done = lambda w: w["seq"] <= upto      # noqa: E731
        # That sub-agent is over and written. A stream it ended with no message (a researcher's
        # last words are its finding) is dropped by `_persist` there, so no writer will ever come:
        # held, those tokens sat here until the run ended, filling the cap toward a false
        # "truncated". Its state says nothing any more either.
        ended = bool(did) and any(w.get("type") == "delegation_complete" and w.get("id") == did
                                  and done(w) for w in later)
        if t in _TOKENS:
            if ended:
                return False
            # its text is carried, not written, until its writer is
            return not any(w.get("type") in _WRITES[t] and _voice(w) == _voice(e) and done(w)
                           for w in later)
        if t == "tool_call_delta":
            if ended:
                return False
            return not any(
                w.get("type") in ("tool_call_start", "assistant_message_complete", "run_finished")
                and _voice(w) == _voice(e) and done(w)
                for w in later
            )
        if t in _STEP:
            # By id AND voice: one voice runs parallel calls, and local models reuse `call_0`.
            return not any(w.get("type") == "tool_call_result" and w.get("id") == e.get("id")
                           and _voice(w) == _voice(e) and done(w) for w in later)
        if t in _STATE:
            if ended:
                return False
            return not any(w.get("type") == t and _voice(w) == _voice(e) for w in later)
        return False

    def end(self, session_id: str) -> None:
        with self._mu:
            self._persisted[session_id] = self._seq.get(session_id, 0)
            self._tail.pop(session_id, None)
            self._bytes.pop(session_id, None)
            self._truncated.pop(session_id, None)
            self._evicted.pop(session_id, None)
            self._sticky.pop(session_id, None)

    def snapshot(self, session_id: str) -> dict:
        with self._mu:
            tail = self._tail.get(session_id)
            return {"running": tail is not None, "epoch": EPOCH,
                    "seq": self._seq.get(session_id, 0),
                    "persisted_upto": self._persisted.get(session_id, 0),
                    "truncated": self._truncated.get(session_id, False),
                    "tail": [dict(e) for e in tail] if tail else []}

    def lock(self, session_id: str) -> asyncio.Lock:
        with self._mu:
            return self._locks.setdefault(session_id, asyncio.Lock())


REGISTRY = LiveRegistry()
