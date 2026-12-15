"""The inline session's loop — `glyph` with no arguments (spec §4, plan B1 Task 3).

A fake server stands in for the gateway: an httpx MockTransport answers the few REST endpoints the
loop uses, and an in-process queue is the `/ws` event stream. Keys go in through prompt_toolkit's
pipe input; what the person SEES is asserted on the replayed screen (tests/backend/cli_screen.py),
never on rich's recording of every Live frame. Nothing here contacts a real server or touches the
person's config dir: the history file lives under tmp_path.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from glyph.cli_session import app as session_app
from glyph.cli_session.app import COMMANDS, Options, SessionApp, history_path, slash_completions
from glyph.cli_session.header import HeaderInfo
from glyph.cli_session.render import Renderer
from glyph.cli_session.theme import load_theme
from tests.backend.cli_screen import Screen

FIXTURES = Path(__file__).parent / "fixtures" / "cli_themes"
DOWN = "\x1b[B"
# What the ApprovalManager keeps as pending (engine._PROMPT_EVENT_TYPES → approvals.note_prompt):
# the three questions, and a plan task's decision card.
PROMPT_TYPES = ("clarify_requested", "approval_requested", "password_requested", "blocked_task",
                "branch_conflict", "app_access_requested")
ANSWER_ROUTES = ("clarify", "approvals", "passwords")
_DROP = object()                 # queued: the event stream breaks there


# ---- the fake gateway ------------------------------------------------------------------
class FakeServer:
    def __init__(self, tmp: Path, *, projects=None, parts=None, sessions=None, settings=None):
        self.root = tmp / "acme"
        (self.root / "render").mkdir(parents=True)
        (tmp / "elsewhere").mkdir()
        self.projects = projects if projects is not None else [
            {"id": "p1", "name": "Acme", "root_dir": str(self.root)},
            {"id": "p2", "name": "Website", "root_dir": str(tmp / "website")},
        ]
        self.parts = parts if parts is not None else {
            "p1": [{"id": "part-render", "name": "render", "root_dir": str(self.root / "render")},
                   {"id": "part-api", "name": "api", "root_dir": str(self.root / "api")}],
            "p2": [],
        }
        self.sessions = sessions if sessions is not None else {"p1": [], "p2": []}
        self.settings = settings if settings is not None else {
            "model": "sparks::GLM-5.3", "verification_model": "mac::qwen-27b",
            "model_servers": [{"id": "sparks", "name": "sparks", "parallel": 4},
                              {"id": "mac", "name": "mac", "parallel": 2}]}
        self.requests: list[tuple[str, str, dict | None]] = []
        self.timeouts: dict[str, float | None] = {}    # path -> the read timeout it was sent with
        self.on_task = lambda sid, text: finished_turn(sid, f"You said: {text}")
        self.on_stop = lambda sid: [{"type": "session_status", "session_id": sid,
                                     "status": "stopped"}]
        self.messages: dict[str, list] = {}
        # the prompts awaiting the person (GET /pending); a prompt event the server sends is added,
        # an answer removes it — as ApprovalManager.note_prompt / resolve do
        self.pending: list[dict] = []
        self.on_answer = lambda kind, prompt, body: [
            {"type": "run_finished", "session_id": prompt.get("session_id")},
            {"type": "session_status", "session_id": prompt.get("session_id"), "status": "done"}]
        # Made here, not on the first /ws connect: a test may push the moment the prompt shows,
        # which is before the app's stream reader has taken its first step.
        self.queue: asyncio.Queue = asyncio.Queue()
        self._emitters: set = set()
        self.down = False
        self.stop_delay = 0.0          # the stop answers this late (seconds)
        self.stop_code = 200           # ... with this status
        self.appearance_code = 200     # PUT /api/settings/appearance answers with this status
        self.refuse_tasks: str | None = None   # tasks answer 200 {"ok": false, "error": this}
        self.refuse_answers: str | None = None  # clarify/approvals/passwords answer the same
        self.refuse_sessions: str | None = None  # creating a session answers the same
        # Events the stream delivers WHILE the tasks POST is in flight (before its answer is read)
        self.during_post = None                  # (sid) -> [events]
        # engine.user_said: a message into a session whose PLAN is running is kept for the plan's
        # next task boundary (say_to_running_plan) — no queue item, no event, ever — and the POST
        # answers `answered_during_run: true`.
        self.plan_running: set[str] = set()
        # A session whose own run is still going: the new item waits in the queue with NO `queued`
        # event or status (engine._enqueue_reserved skips both), and shows itself only when the
        # worker takes it — `running`, then its run. `dequeue(sid)` is the worker taking it.
        self.busy: set[str] = set()
        self.waiting: dict[str, list[dict]] = {}
        # An idle session's item is in the queue too until the worker takes it (its `running` /
        # run_started): until then `POST /api/queue/remove` can still take it out.
        self.queued_items: set[str] = set()
        self.stream_error: BaseException | None = None   # connecting to /ws raises this
        self.connects = 0
        self._n = 0
        # ---- the task tree (plan CLI B2, Task 2) ----
        # sid -> what GET /api/sessions/{sid}/blueprint answers (server.py get_blueprint)
        self.blueprints: dict[str, dict] = {}
        # what the deterministic review says (PlanReview.to_dict: {"ok", "problems": [...]})
        self.review: dict = {"ok": True, "problems": []}
        self.plan_queued: set[str] = set()       # a run of this plan is already waiting
        self.on_run_plan = lambda sid: plan_run(sid)   # the run a run-plan POST queues
        self.split_into = 2                      # how many pieces a decompose writes
        # ---- the Improve board (plan CLI B2, Task 3) ----
        # pid -> the ledger's proposals, each as _board_row serves it (to_dict + "path")
        self.proposals: dict[str, list[dict]] = {}
        # what a started fix / plan / explore run streams on its new session (dispatch enqueues
        # it: `queued` first); a test pushes the rest once it has chosen to follow it
        self.on_improve_run = lambda sid: [
            {"type": "session_status", "session_id": sid, "status": "queued"}]
        self.fix_refusal: dict | None = None     # dispatch_fix_run answers this instead
        # ---- the rest of an Improve card (plan CLI B3, Tasks 3-4) ----
        self.improve_github = False               # get_improve's `github` (a GitHub project)
        self.autopilot: dict = {"state": "off", "fixed": 0, "failed": 0, "branch": ""}
        self.autopilot_log: list[dict] = []
        self.diffs: dict[str, str] = {}           # proposal id -> what …/diff answers
        self.improve_answers: dict[str, dict] = {}   # act -> the answer the server gives instead
        self.lease_live = False                   # requeue of an in_progress card: still running
        # ---- delivery and "Your tasks" (plan CLI B3, Task 4) ----
        # pid -> what GET …/improve/session-tasks answers (server.project_session_tasks)
        self.session_tasks: dict[str, dict] = {}
        self.merge_answer: dict = {"ok": True, "status": "merged", "error": None}
        self.merge_pr_synced = True
        self.deliver_answer: dict = {"ok": True, "pr_url": "https://github.com/o/r/pull/11"}
        self.improve_delay = 0.0                  # the board's GETs answer this late (seconds)
        self.improve_now = 0                      # board GETs in flight now, and the most there
        self.improve_peak = 0                     # ever were at once
        # ---- the board's own controls (plan CLI B3, Task 5) ----
        self.queries: dict[str, str] = {}         # path -> the query string it was sent with
        self.scan_answer: dict = {"ok": True, "auto_dispatched": 0, "scanned": {
            "total": 0, "shown": 0, "dropped_severity": 0, "dropped_cap": 0, "dropped_swept": 0}}
        self.markers: list[dict] = []             # GET …/improve/sweep (improve_sweep_markers)
        self.head_commit = "abc1234def5678"       # `git rev-parse HEAD` in the swept repository
        self.play_refusal: dict | None = None     # _start_autopilot_shift answers this instead
        self.commit_answers: list[dict] = []      # …/autopilot/commit answers these, in turn
        self.ship_blocked: list[str] = []         # set_autopilot_delivery's `blocked`
        self.ap_diff = ""                         # GET …/autopilot/diff
        # ---- branch cards (plan CLI B3, Task 6) ----
        self.conflict_busy = False                # retry/discard: the repository's lock is held
        self.conflict_refusal: dict | None = None  # the engine refuses with this instead
        self.retry_lands = True                   # retry lands the branch, else still blocked by:
        self.retry_blocked = {"files": ["pkg.json"], "kind": "interrupted",
                              "reason": "a landing was interrupted part-way",
                              "commands": ["# settle the landing by hand", "git cherry-pick --abort"]}
        # ---- the model per role, and the servers (plan CLI B2, Task 4) ----
        # sid -> what GET /api/model-servers/{sid}/models answers (server.model_server_models):
        # {"ok": True, "models": [...], "context": {id: window}} or {"ok": False, "error": …}
        self.server_models: dict[str, dict] = {}
        self.models_delay: dict[str, float] = {}  # that listing answers this late (seconds)
        self.listing_now = 0                      # listings in flight right now, and the most
        self.listing_peak = 0                     # there ever were at once
        # ---- session actions and switches (plan CLI B2, Task 5) ----
        self.switch_code = 200                    # auto-approve / plan-mode answer this status
        # ---- the final fix round ----
        self.settings_delay = 0.0                 # GET /api/settings answers this late (its probe)
        # ---- live slot counts (plan CLI B3, Task 1) ----
        # server id -> (running, queued) for GET /api/model-servers/load (server.model_servers_load,
        # server.py); None = an older server without the route: a 404, as every B2 test had it
        self.load: dict[str, tuple[int, int]] | None = None
        self.load_delay = 0.0                     # the load read answers this late (seconds)
        self.reads_now = 0                        # settings + load reads in flight now, and the
        self.reads_peak = 0                       # most there ever were at once
        # ---- adding, editing and removing a server (plan CLI B3, Task 2) ----
        self.server_keys: dict[str, str] = {}     # id -> the key the server holds (never served)
        self.refuse_servers: tuple[int, str] | None = None   # the server routes answer this

    def push(self, *events):
        for e in events:
            self._emit(e)

    def _later(self, events) -> None:
        """What the real engine does: the POST returns, and the run's events follow on the
        stream afterwards (queued → running → … → done), one loop step apart."""
        events = list(events)
        if not events:
            return

        async def emit():
            await asyncio.sleep(0.005)
            for e in events:
                self._emit(e)
                await asyncio.sleep(0)
        task = asyncio.get_running_loop().create_task(emit())
        self._emitters.add(task)
        task.add_done_callback(self._emitters.discard)

    def _emit(self, e: dict) -> None:
        if e.get("type") in PROMPT_TYPES:
            # the same card raised again replaces itself (ApprovalManager.note_prompt keys by id)
            self.pending = [p for p in self.pending if p.get("id") != e.get("id")] + [e]
        # the session's row follows what the server says about it, as the real one does
        if not e.get("delegation_id") and (e.get("type") == "run_started" or (
                e.get("type") == "session_status" and e.get("status") == "running")):
            self.queued_items.discard(e.get("session_id"))
        status = {"run_started": "running", "run_finished": "done", "run_error": "error",
                  "session_status": e.get("status")}.get(e.get("type"))
        if status and not e.get("delegation_id"):
            self._set_status(e.get("session_id"), status)
        self.queue.put_nowait(e)

    def _set_status(self, sid, status) -> None:
        for rows in self.sessions.values():
            for row in rows:
                if row["id"] == sid:
                    row["status"] = status

    # ---- the task tree -------------------------------------------------------------------
    def _node(self, sid: str, node_id: str) -> dict | None:
        nodes = self.blueprints.get(sid, {}).get("nodes") or []
        return next((n for n in nodes if n["id"] == node_id), None)

    def _split(self, sid: str, node: dict) -> int:
        """BlueprintStore.decompose via engine.decompose_node: the node gets children, and a
        blocked one goes back to todo with its cards withdrawn."""
        nodes = self.blueprints[sid]["nodes"]
        for i in range(1, self.split_into + 1):
            cid = f"{node['id']}-{i}"
            nodes.append(blueprint_node(cid, f"{node['title']} — part {i}", "todo", node["id"]))
            node["children"].append(cid)
        if node["status"] == "blocked":
            node["status"] = "todo"
            self._withdraw_cards(sid, node["id"])
        self._later([{"type": "blueprint_updated", "session_id": sid}])
        return self.split_into

    def _withdraw_cards(self, sid: str, node_id: str) -> None:
        """engine.withdraw_cards: every card about the task goes, and each client is told."""
        gone = [p for p in self.pending if p.get("type") == "blocked_task"
                and p.get("session_id") == sid and p.get("task_id") == node_id]
        self.pending = [p for p in self.pending if p not in gone]
        self._later([{"type": "blocked_task_resolved", "id": p["id"], "task_id": node_id,
                      "session_id": sid} for p in gone])

    def _decide(self, sid: str, node_id: str, action: str) -> dict:
        """server._apply_task_decision."""
        node = self._node(sid, node_id)
        if node is None:
            return {"ok": False, "error": f"no such task: {node_id}"}
        if action == "decompose":
            self._split(sid, node)
            return {"ok": True, "status": node["status"]}
        node["status"] = {"fix": "done", "skip": "blocked"}.get(action, "todo")
        self._withdraw_cards(sid, node_id)
        self._later([{"type": "blueprint_updated", "session_id": sid, "node_id": node_id}])
        return {"ok": True, "status": node["status"]}

    def _conflict_route(self, method: str, parts: list[str], body: dict | None):
        """server.resolve_branch_conflict (server.py:9269) over engine.resolve_branch_conflict
        (agent/engine.py:1365-1440): keep / retry / discard; busy is a 409 and the card stays."""
        if parts[:2] != ["api", "branch-conflicts"] or method != "POST":
            return None
        card = next((p for p in self.pending if p.get("type") == "branch_conflict"
                     and p.get("id") == parts[2]), None)
        if card is None:
            return httpx.Response(200, json={"ok": False, "error": "that card is no longer known "
                                             "— the branch, if it is still there, is yours to "
                                             "handle in git"})
        if self.conflict_refusal is not None:
            return httpx.Response(200, json=self.conflict_refusal)
        action = body["action"]
        if action in ("retry", "discard") and self.conflict_busy:
            return httpx.Response(409, json={
                "ok": False, "busy": True, "kept": True,
                "error": "Git is busy with another run in this repository — try again when it "
                         "finishes."})

        def close(note: str) -> httpx.Response:           # engine._close_conflict (:1353)
            self.pending = [p for p in self.pending if p.get("id") != card["id"]]
            self._later([{"type": "branch_conflict_resolved", "id": card["id"],
                          "session_id": card.get("session_id"), "note": note}])
            return httpx.Response(200, json={"ok": True, "resolved": True, "note": note})
        if action == "keep":
            return close(f"Kept on branch {card['branch']}.")
        if action == "discard":
            return close(f"Deleted branch {card['branch']}.")
        if self.retry_lands:
            return close(f"Landed on {card.get('onto') or 'the current branch'}: 1 commit(s) "
                         "abcd1234")
        card.update(self.retry_blocked)                 # engine._act_on_conflict (:1430-1440)
        self._later([dict(card)])                       # engine._show_card: the same card again
        return httpx.Response(200, json={"ok": True, "resolved": False, **self.retry_blocked,
                                         "note": f"Still did not land — "
                                                 f"{self.retry_blocked['reason']}."})

    def _plan_route(self, method: str, parts: list[str], body: dict | None):
        """The plan routes, as the server answers them; None when the path is not one."""
        if parts[:2] == ["api", "blocked-tasks"] and method == "POST":
            # server.resolve_blocked_task: the engine's _blocked_cards names the card's task
            card = next((p for p in self.pending if p.get("type") == "blocked_task"
                         and p.get("id") == parts[2]), None)
            if card is None:
                return {"ok": False,
                        "error": "that decision card is no longer known — use Reset on the task"}
            action = body["action"] if body["action"] in ("retry", "decompose", "skip", "fix") \
                else "skip"
            return self._decide(card["session_id"], card["task_id"], action)
        if parts[:2] != ["api", "sessions"] or len(parts) < 4:
            return None
        sid, what = parts[2], parts[3]
        if what == "blueprint" and method == "GET":        # server.get_blueprint
            return self.blueprints.get(sid, {"plan": {}, "nodes": []})
        if what == "plan-review" and method == "GET":      # server.get_plan_review
            nodes = self.blueprints.get(sid, {}).get("nodes") or []
            return {"ok": True, "review": self.review, "nodes": len(nodes)}
        if what == "run-plan" and method == "POST":        # engine.request_plan_run
            nodes = self.blueprints.get(sid, {}).get("nodes") or []
            if nodes and not self.review["ok"] and not body.get("override"):
                return {"ok": False, "blocked": True, "review": self.review}
            if sid in self.plan_queued:
                return {"ok": True, "already_queued": True}
            self.plan_queued.add(sid)
            self._set_status(sid, "queued")
            self._later(self.on_run_plan(sid))
            return {"ok": True}
        if what == "tasks" and len(parts) == 6 and method == "POST":
            node_id, act = parts[4], parts[5]
            if act == "reset":                              # server.reset_task
                return self._decide(sid, node_id, "retry")
            if act == "decompose":                          # engine.decompose_node
                node = self._node(sid, node_id)
                if node is None:
                    return {"ok": False, "error": "no such node"}
                return {"ok": True, "children": self._split(sid, node)}
        return None

    # ---- the Improve board ------------------------------------------------------------------
    def _improve_session(self, pid: str, title: str) -> str:
        """db.create_session in dispatch: a new session in the project, the run then enqueued."""
        self._n += 1
        sid = f"i{self._n}" + "0" * 30
        self.sessions.setdefault(pid, []).insert(
            0, {"id": sid, "project_id": pid, "title": title[:80], "status": "queued"})
        self._later(self.on_improve_run(sid))
        return sid

    def _improve_route(self, method: str, parts: list[str], body: dict | None):
        """The Improve routes, as the server answers them; None when the path is not one."""
        if parts[:2] == ["api", "projects"] and parts[3:] == ["improve", "session-tasks"] \
                and method == "GET":
            # server.project_session_tasks (server.py:8109)
            if parts[2] not in self.session_tasks:
                return {"ok": True, "tasks": [], "examined": 0, "total_sessions": 0,
                        "truncated": False}
            return self.session_tasks[parts[2]]
        board = self._board_controls(method, parts, body)
        if board is not None:
            return board
        if parts[:2] != ["api", "projects"] or parts[3:5] != ["improve", "proposals"]:
            return None
        pid = parts[2]
        rows = self.proposals.get(pid, [])
        if len(parts) == 5 and method == "GET":         # server.get_improve (server.py:3267)
            return {"proposals": rows, "config": {}, "github": self.improve_github,
                    "autopilot": self.autopilot, "autopilot_log": self.autopilot_log}
        if len(parts) == 7 and method == "GET" and parts[6] == "diff":
            # server.proposal_diff (server.py:5659): diff_fix of the card's branch
            if not any(r["id"] == parts[5] for r in rows):
                return {"ok": False, "error": "no such proposal"}
            return {"ok": True, "diff": self.diffs.get(parts[5], "")}
        if len(parts) != 7 or method != "POST":
            return None
        p = next((r for r in rows if r["id"] == parts[5]), None)
        act = parts[6]
        if act in self.improve_answers:
            return self.improve_answers[act]
        card = self._card_route(pid, p, act, body)
        if card is not None:
            return card
        if act == "dismiss":                            # server.dismiss_proposal (5347)
            if p is not None:
                p["status"] = "dismissed"
                p["dismissed_reason"] = " ".join(((body or {}).get("reason") or "").split())[:500]
            return {"ok": True}
        if act == "defer":                              # server.defer_proposal (5357)
            if p is None:
                return {"ok": False, "error": "no such proposal"}
            if p["status"] != "proposed":
                return {"ok": False, "error": "only an item waiting for your decision can be "
                                              f"set aside — this one is '{p['status']}'"}
            p["status"] = "deferred"
            return {"ok": True, "status": "deferred"}
        if act == "fix":                                # dispatch.dispatch_fix_run (234-508)
            if p is None:
                return {"ok": False, "session_id": None, "status": "invalid",
                        "error": "no such fixable proposal"}
            if p["path"] == "plan":
                return {"ok": False, "session_id": None, "status": "needs_plan",
                        "error": "too large for one pull request — plan it instead"}
            if self.fix_refusal is not None:
                if self.fix_refusal.get("status") == "needs_manual":
                    p["status"] = "needs_manual"
                return self.fix_refusal
            sid = self._improve_session(pid, f"Fix: {p['title']}")
            p["status"] = "in_progress"
            p["source"] = {**p["source"], "fix_session_id": sid}
            return {"ok": True, "session_id": sid, "status": "in_progress"}
        if act == "plan":                               # dispatch.dispatch_plan_run (738-803)
            if p is None:
                return {"ok": False, "session_id": None, "status": "invalid",
                        "error": "no such proposal"}
            seen = p["source"].get("plan_session_id")
            if seen:
                return {"ok": True, "session_id": seen, "status": "planned", "error": "",
                        "already": True}
            if p["path"] != "plan":
                return {"ok": False, "session_id": None, "status": "invalid",
                        "error": "small enough for one pull request — fix it instead"}
            sid = self._improve_session(pid, f"Plan: {p['title']}")
            p["status"] = "planned"
            p["source"] = {**p["source"], "plan_session_id": sid}
            return {"ok": True, "session_id": sid, "status": "planned", "error": ""}
        if act == "explore":                            # dispatch.dispatch_explore_run (625-693)
            if p is None:
                return {"ok": False, "session_id": None, "error": "no such proposal"}
            sid = self._improve_session(pid, f"Explore: {p['title']}")
            p["source"] = {**p["source"], "explore_session_id": sid}
            return {"ok": True, "session_id": sid, "error": ""}
        return None

    def _servers_route(self, method: str, parts: list[str], body: dict | None):
        """server.add_model_server / edit_model_server / remove_model_server: one server saved,
        its key held here and never served (the row carries the mask, as public_rows does)."""
        from glyph.key_mask import KEY_MASK
        if parts[:2] != ["api", "model-servers"] or parts[2:3] == ["load"]:
            return None
        if not ((len(parts) == 2 and method == "POST")
                or (len(parts) == 3 and method in ("PUT", "DELETE"))):
            return None
        if self.refuse_servers is not None:
            code, error = self.refuse_servers
            return httpx.Response(code, json={"ok": False, "error": error})
        rows = self.settings.setdefault("model_servers", [])

        def public(r: dict) -> dict:
            key = self.server_keys.get(r["id"], "")
            return {**r, "api_key": KEY_MASK if key else "",
                    "api_key_set": bool(key)}
        if method == "POST":
            name, base_url = str(body.get("name") or "").strip(), str(body.get("base_url") or "").strip()
            if not name or not base_url:
                return httpx.Response(400, json={"ok": False,
                                                 "error": "A server needs a name and an address"})
            import re as _re
            base = _re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "server"
            sid, n = base, 2
            while sid in {r["id"] for r in rows}:
                sid, n = f"{base}-{n}", n + 1
            self.server_keys[sid] = str(body.get("api_key") or "").strip()
            row = public({"id": sid, "name": name, "base_url": base_url,
                          "parallel": max(1, min(16, int(body.get("parallel") or 1)))})
            rows.append(row)
            return httpx.Response(200, json={"ok": True, "server": row, "warnings": []})
        at = next((i for i, r in enumerate(rows) if r["id"] == parts[2]), None)
        if method == "DELETE" and at == 0:
            return httpx.Response(400, json={"ok": False, "error": "The primary server cannot be "
                                             "removed — its address and key are the connection"})
        if at is None:
            return httpx.Response(404, json={"ok": False, "error": f"No model server {parts[2]!r}"})
        sid = rows[at]["id"]
        if method == "DELETE":
            del rows[at]
            self.server_keys.pop(sid, None)
            labels = (("Main model", "model"), ("Utility model", "utility_model"),
                      ("Execution model", "execution_model"),
                      ("Decomposition model", "decomposition_model"),
                      ("Verification model", "verification_model"),
                      ("Escalation model", "escalation_model"))
            warnings = [f"{label} uses a server that was removed — it will run on the primary"
                        for label, f in labels
                        if str(self.settings.get(f) or "").partition("::")[0] == sid
                        and "::" in str(self.settings.get(f) or "")]
            return httpx.Response(200, json={"ok": True, "warnings": warnings})
        row = dict(rows[at])
        for f in ("name", "base_url"):
            if body.get(f) is not None:
                row[f] = body[f].strip()
        if body.get("parallel") is not None:
            row["parallel"] = max(1, min(16, int(body["parallel"])))
        if body.get("api_key") is not None and body["api_key"] != KEY_MASK:
            self.server_keys[sid] = body["api_key"].strip()      # "" clears it (key_mask.unmasked)
        rows[at] = public(row)
        if at == 0:
            self.settings["base_url"] = rows[0]["base_url"]
            self.settings["api_key"] = rows[0]["api_key"]
            self.settings["api_key_set"] = rows[0]["api_key_set"]
        return httpx.Response(200, json={"ok": True, "server": rows[at], "warnings": []})

    def _board_controls(self, method: str, parts: list[str], body: dict | None):
        """Scan, Sweep, and the autopilot bar (plan CLI B3, Task 5), as server.py answers them."""
        if parts[:2] != ["api", "projects"] or parts[3:4] != ["improve"]:
            return None
        what = parts[4:]
        if what == ["scan"] and method == "POST":            # server.improve_scan (3172)
            rows = self.proposals.get(parts[2], [])
            return {**self.scan_answer,
                    "proposals": [r for r in rows if r.get("status") != "dismissed"]}
        if what == ["sweep"] and method == "POST":           # server.improve_sweep (3217)
            if body["category"] not in ("bugfix", "security"):
                return {"ok": False, "error": "sweep markers are only for ['bugfix', "
                        f"'security'], not {body['category']!r}"}
            self.markers.append({"category": body["category"], "part": body.get("part") or "",
                                 "commit": self.head_commit, "swept_at": 0})
            return {"ok": True, "category": body["category"], "part": body.get("part") or "",
                    "commit": self.head_commit}
        if what == ["sweep"] and method == "GET":            # server.improve_sweep_markers (3261)
            return {"markers": self.markers}
        if len(what) == 2 and what[0] == "sweep" and method == "DELETE":   # improve_unsweep (3273)
            if what[1] not in ("bugfix", "security"):
                return {"ok": False, "error": "sweep markers are only for ['bugfix', "
                        f"'security'], not {what[1]!r}"}
            return {"ok": True, "category": what[1], "part": ""}
        if what == ["autopilot"] and method == "POST":       # server.improve_autopilot (4815)
            if body["action"] == "pause":
                self.autopilot["state"] = "paused"
                return {"ok": True, "state": "paused"}
            if self.play_refusal is not None:
                return self.play_refusal
            self.autopilot["state"] = "running"
            return {"ok": True, "state": "running"}
        if what == ["autopilot", "commit"] and method == "POST":   # autopilot_commit (4841)
            answer = self.commit_answers.pop(0) if self.commit_answers else \
                {"ok": True, "sha": "1a2b3c4", "committed": body.get("paths") or []}
            if answer.get("ok"):
                self.play_refusal = None                     # the tree is clean now
            return answer
        if what == ["autopilot", "delivery"] and method == "POST":   # set_autopilot_delivery
            delivery = body["delivery"] if body["delivery"] in ("branch", "ship") else "branch"
            self.autopilot["delivery"] = delivery
            return {"ok": True, "delivery": delivery,
                    "blocked": self.ship_blocked if delivery == "ship" else []}
        if what == ["autopilot", "diff"] and method == "GET":        # autopilot_diff (5148)
            return {"ok": True, "diff": self.ap_diff}
        if what == ["autopilot", "merge"] and method == "POST":      # autopilot_merge (5157)
            if self.autopilot.get("state") == "running":
                return {"ok": False, "error": "pause autopilot before merging its branch"}
            return {"ok": True, "reason": "merged into 'main'"}
        if what == ["autopilot", "pr"] and method == "POST":         # autopilot_open_pr (5171)
            if self.autopilot.get("state") == "running":
                return {"ok": False, "error": "pause autopilot before opening a PR"}
            if not self.improve_github:
                return {"ok": False, "error": "not a GitHub project — use Merge branch instead"}
            return {"ok": True, "pr_url": "https://github.com/o/r/pull/99"}
        return None

    def _card_route(self, pid: str, p: dict | None, act: str, body: dict | None):
        """The card's other controls (plan CLI B3, Task 3), as server.py answers them."""
        if act not in ("review", "fix-findings", "takeover", "requeue", "issue", "build",
                       "accept", "reject", "merge", "pr", "merge-pr"):
            return None
        if p is None:
            return {"ok": False, "error": "no such proposal"}
        src = p.setdefault("source", {})
        if act == "merge":                              # server.merge_proposal (5672)
            if self.merge_answer.get("ok"):
                p["status"] = "merged"
            return dict(self.merge_answer)
        if act == "pr":                                 # server.open_proposal_pr (5726)
            if not self.improve_github:
                return {"ok": False, "error": "this project is not a github repo"}
            p["status"] = "pr_open"
            src["pr_url"] = "https://github.com/o/r/pull/8"
            return {"ok": True, "pr_url": src["pr_url"]}
        if act == "merge-pr":                           # server.merge_proposal_pr (5769)
            if p["status"] != "pr_open":
                return {"ok": False, "error": "this proposal has no open PR to merge"}
            p["status"] = "merged"
            return {"ok": True, "status": "merged", "number": 8, "synced": self.merge_pr_synced}
        if act == "review":                             # dispatch.dispatch_review_run (516-)
            if p["status"] != "delivered":
                return {"ok": False, "session_id": None, "error": "only a delivered fix can be "
                        "reviewed — there is no finished change yet"}
            sid = self._improve_session(pid, f"Review: {p['title']}")
            src["review"] = {"status": "running", "session_id": sid}
            return {"ok": True, "session_id": sid}
        if act == "fix-findings":                       # server.fix_review_findings (5487)
            findings = (src.get("review") or {}).get("findings") or []
            if not findings:
                return {"ok": False, "error": "this review found nothing to fix"}
            sid = self._improve_session(pid, f"Fix: {p['title']}")
            p["status"] = "in_progress"
            src.pop("review", None)
            src["fix_session_id"] = sid
            return {"ok": True, "session_id": sid, "status": "in_progress"}
        if act == "takeover":                           # server.takeover_proposal (5613)
            sid = self._improve_session(pid, f"Take over: {p['title']}")
            src["fix_session_id"] = sid
            return {"ok": True, "session_id": sid}
        if act == "requeue":                            # server.requeue_proposal (5546)
            if p["status"] not in ("failed", "needs_manual", "in_progress", "pr_open",
                                   "delivered", "deferred"):
                return {"ok": False, "error": f"'{p['status']}' work is already somewhere — a "
                        "branch, a PR or a merge. Dismiss it or open its diff instead of putting "
                        "it back in the queue."}
            if p["status"] == "in_progress" and self.lease_live:
                return {"ok": False, "error": "this fix is still running — pause it before "
                                              "releasing it"}
            p["status"] = "proposed"
            return {"ok": True, "status": "proposed"}
        if act == "issue":                              # server.file_proposal_as_issue (5815)
            if not self.improve_github:
                return {"ok": False, "error": "this project is not a GitHub repo"}
            src.update(issue_number=42, issue_url="https://github.com/o/r/issues/42")
            return {"ok": True, "issue_url": src["issue_url"], "issue_number": 42}
        if act == "build":                              # dispatch.dispatch_initiative_build
            sid = self._improve_session(pid, f"Build: {p['title']}")
            p["status"] = "in_progress"
            src["fix_session_id"] = sid
            return {"ok": True, "session_id": sid}
        if act == "accept":                             # server.accept_initiative (7320)
            if p.get("category") != "initiative":
                return {"ok": False, "error": "no such initiative"}
            if p["status"] != "review":
                return {"ok": False, "error": "this initiative isn't awaiting review"}
            p["status"] = "accepted"
            if self.improve_github:
                return {"ok": True, "pr_url": "https://github.com/o/r/pull/7"}
            return {"ok": True, "reason": "delivered to branch"}         # merge.merge_fix (:64)
        if p.get("category") != "initiative":           # server.reject_initiative (7357)
            return {"ok": False, "error": "no such initiative"}
        p["status"] = "rejected"
        return {"ok": True, "branch_deleted": True}

    def _server_ids(self) -> set[str]:
        return {r["id"] for r in self.settings.get("model_servers") or []} or {"primary"}

    def _put_role(self, body: dict) -> httpx.Response:
        """server.put_role_model: one of the six role fields; "" (not for the main model), an
        unqualified id, or `server::model` whose server is configured — else a 400."""
        roles = ("model", "utility_model", "execution_model", "decomposition_model",
                 "verification_model", "escalation_model")
        role, model = body.get("role"), str(body.get("model") or "").strip()
        if role not in roles:
            return httpx.Response(400, json={"ok": False, "error": f"Unknown role {role!r}"})
        if not model and role == "model":
            return httpx.Response(400, json={"ok": False,
                                             "error": "The main model cannot inherit — name one"})
        sid, sep, rest = model.partition("::")
        if sep and not (sid and rest):
            return httpx.Response(400, json={"ok": False,
                                             "error": f"Not a model reference: {model!r}"})
        if sep and sid and rest and sid not in self._server_ids():
            return httpx.Response(400, json={"ok": False, "error": f"No model server {sid!r}"})
        self.settings[role] = model
        return httpx.Response(200, json={"ok": True, "role": role, "model": model})

    def puts(self, path: str) -> list[dict | None]:
        return [b for m, p, b in self.requests if m == "PUT" and p == path]

    def patches(self, path: str) -> list[dict | None]:
        return [b for m, p, b in self.requests if m == "PATCH" and p == path]

    def deletes(self, path: str) -> int:
        return sum(1 for m, p, _ in self.requests if m == "DELETE" and p == path)

    def _row(self, sid: str) -> dict | None:
        return next((r for rows in self.sessions.values() for r in rows if r["id"] == sid), None)

    def _session_route(self, method: str, parts: list[str], body: dict | None):
        """The session's own record (plan CLI B2, Task 5). The rows are what db.list_sessions
        serves (`SELECT *`): `pinned`, `auto_approve` and `plan_mode` are 0/1 columns."""
        if parts[:2] != ["api", "sessions"] or len(parts) < 3:
            return None
        sid, row = parts[2], self._row(parts[2])
        if len(parts) == 3 and method == "PATCH":
            # server.patch_session (server.py:2135): sets what was sent, answers ok + working_dir
            if row is not None:
                if body.get("pinned") is not None:
                    row["pinned"] = 1 if body["pinned"] else 0
                if body.get("title") is not None:
                    row["title"] = body["title"]
            return httpx.Response(200, json={"ok": True, "working_dir": None})
        if len(parts) == 3 and method == "DELETE":
            # server.delete_session (server.py:2150): the row and its history go
            for pid in self.sessions:
                self.sessions[pid] = [r for r in self.sessions[pid] if r["id"] != sid]
            return httpx.Response(200, json={"ok": True})
        switch = {"auto-approve": "auto_approve", "plan-mode": "plan_mode"}.get(
            parts[3] if len(parts) == 4 else "")
        if switch and method == "POST":
            # server.set_auto_approve (:8067) / set_plan_mode (:8077): body {enabled}; the answer
            # echoes it under the column's name
            if self.switch_code != 200:
                return httpx.Response(self.switch_code, json={"detail": "refused"})
            if row is not None:
                row[switch] = 1 if body["enabled"] else 0
            return httpx.Response(200, json={"ok": True, switch: body["enabled"]})
        return None

    def posts(self, suffix: str) -> list[dict | None]:
        return [b for m, p, b in self.requests if m == "POST" and p.endswith(suffix)]

    def dequeue(self, sid: str, *, silently: bool = False) -> None:
        """The worker takes the session's waiting item: `running`, then its run's events. With
        `silently`, it has left the queue but its events have not reached the stream yet."""
        events = self.waiting.pop(sid)
        if silently:
            return
        self.push({"type": "session_status", "session_id": sid, "status": "running"},
                  *[e for e in events if not (e.get("type") == "session_status"
                                              and e.get("status") == "queued")])

    def drop(self) -> None:
        """The event stream breaks (a server restart, a laptop asleep): the next read fails."""
        self.queue.put_nowait(_DROP)

    def break_with(self, error: BaseException) -> None:
        """The next read of the event stream raises `error` (after a good connect)."""
        self.queue.put_nowait(error)

    def handler(self, request: httpx.Request):
        if self.during_post is not None and request.method == "POST" \
                and request.url.path.endswith("/tasks"):
            async def in_flight():
                self.push(*self.during_post(request.url.path.split("/")[3]))
                await asyncio.sleep(0.2)          # the stream is read before the answer comes
                return self._handle(request)
            return in_flight()
        if request.url.path in ("/api/settings", "/api/model-servers/load") \
                and request.method == "GET":
            delay = self.settings_delay if request.url.path == "/api/settings" else self.load_delay

            async def read():
                self.reads_now += 1
                self.reads_peak = max(self.reads_peak, self.reads_now)
                try:
                    await asyncio.sleep(delay)
                finally:
                    self.reads_now -= 1
                return self._handle(request)
            return read()
        if request.method == "GET" and request.url.path.startswith("/api/projects/") and (
                "/improve/" in request.url.path):
            async def board_read():
                self.improve_now += 1
                self.improve_peak = max(self.improve_peak, self.improve_now)
                try:
                    await asyncio.sleep(self.improve_delay)
                finally:
                    self.improve_now -= 1
                return self._handle(request)
            return board_read()
        if request.url.path.startswith("/api/model-servers/"):
            sid = request.url.path.split("/")[3]

            async def listing():
                self.listing_now += 1
                self.listing_peak = max(self.listing_peak, self.listing_now)
                try:
                    await asyncio.sleep(self.models_delay.get(sid, 0.0))
                finally:
                    self.listing_now -= 1
                return self._handle(request)
            return listing()
        if self.stop_delay and request.url.path.endswith("/stop"):
            async def later():
                await asyncio.sleep(self.stop_delay)
                return self._handle(request)
            return later()
        return self._handle(request)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else None
        self.requests.append((method, path, body))
        self.timeouts[path] = (request.extensions.get("timeout") or {}).get("read")
        self.queries[path] = request.url.query.decode() if isinstance(request.url.query, bytes) \
            else str(request.url.query)
        parts = path.strip("/").split("/")
        if path == "/api/queue/remove" and method == "POST":
            # engine.remove: drops the session's WAITING item; False when it is not waiting
            sid = body["session_id"]
            taken = self.waiting.pop(sid, None) is not None or sid in self.queued_items
            self.queued_items.discard(sid)
            return httpx.Response(200, json={"ok": taken})
        if path == "/api/settings":
            return httpx.Response(200, json=self.settings)
        if path == "/api/settings/roles" and method == "PUT":
            return self._put_role(body)
        if path == "/api/settings/appearance" and method == "PUT":
            if self.appearance_code != 200:
                return httpx.Response(self.appearance_code, json={"error": "unknown theme"})
            self.settings["ui_theme"] = body.get("ui_theme", self.settings.get("ui_theme"))
            if "ui_motion" in body:
                self.settings["ui_motion"] = body["ui_motion"]
            return httpx.Response(200, json={"ok": True, **body})
        edited = self._servers_route(method, parts, body)
        if edited is not None:
            return edited
        if path == "/api/model-servers/load" and method == "GET":
            # server.model_servers_load: one entry per configured server, in order, zeros included
            if self.load is None:
                return httpx.Response(404, json={"detail": "Not Found"})
            rows = self.settings.get("model_servers") or [{"id": "primary", "name": "Primary"}]
            return httpx.Response(200, json={"servers": [
                {"id": r["id"], "name": r.get("name") or r["id"], "parallel": r.get("parallel", 1),
                 "running": self.load.get(r["id"], (0, 0))[0],
                 "queued": self.load.get(r["id"], (0, 0))[1]} for r in rows]})
        if parts[:2] == ["api", "model-servers"] and parts[3:] == ["models"]:
            # server.model_server_models: a server that is not configured is a 404 with the reason
            if parts[2] not in self._server_ids():
                return httpx.Response(404, json={"ok": False,
                                                 "error": f"No model server {parts[2]!r}"})
            return httpx.Response(200, json=self.server_models.get(
                parts[2], {"ok": True, "models": [], "context": {}}))
        if path == "/api/projects":
            if method == "POST":                          # server.create_project
                row = {"id": f"new{len(self.projects)}", "name": body["name"],
                       "role": body.get("role", ""), "root_dir": body.get("root_dir", "")}
                self.projects.append(row)
                return httpx.Response(200, json=row)
            return httpx.Response(200, json=self.projects)
        if parts[:2] == ["api", "projects"] and parts[3:] == ["parts"]:
            return httpx.Response(200, json={"parts": self.parts.get(parts[2], [])})
        if parts[:2] == ["api", "projects"] and parts[3:] == ["sessions"]:
            pid = parts[2]
            if method == "POST":
                if self.refuse_sessions is not None:
                    return httpx.Response(200, json={"ok": False, "error": self.refuse_sessions})
                self._n += 1
                sid = f"s{self._n}" + "0" * 30
                row = {"id": sid, "project_id": pid, "title": body["title"], "status": "idle"}
                self.sessions.setdefault(pid, []).insert(0, row)
                return httpx.Response(200, json=row)
            return httpx.Response(200, json=self.sessions.get(pid, []))
        if parts[:1] == ["api"] and parts[1:2] and parts[1] in ANSWER_ROUTES and method == "POST":
            if self.refuse_answers is not None:
                return httpx.Response(200, json={"ok": False, "error": self.refuse_answers})
            prompt = next((p for p in self.pending if p.get("id") == parts[2]), {})
            self.pending = [p for p in self.pending if p.get("id") != parts[2]]
            self._later(self.on_answer(parts[1], prompt, body))
            return httpx.Response(200, json={"ok": True})
        conflict = self._conflict_route(method, parts, body)
        if conflict is not None:
            return conflict
        plan = self._plan_route(method, parts, body)
        if plan is not None:
            return httpx.Response(200, json=plan)
        improve = self._improve_route(method, parts, body)
        if improve is not None:
            return httpx.Response(200, json=improve)
        session = self._session_route(method, parts, body)
        if session is not None:
            return session
        if parts[:2] == ["api", "sessions"]:
            sid, what = parts[2], parts[3]
            if what == "tasks":
                if self.refuse_tasks is not None:
                    return httpx.Response(200, json={"ok": False, "error": self.refuse_tasks})
                if sid in self.plan_running:
                    return httpx.Response(200, json={"ok": True, "answered_during_run": True})
                if sid in self.busy:
                    self.waiting[sid] = list(self.on_task(sid, body["text"]))
                    return httpx.Response(200, json={"ok": True, "answered_during_run": False})
                self._set_status(sid, "queued")
                self.queued_items.add(sid)
                self._later(self.on_task(sid, body["text"]))
                return httpx.Response(200, json={"ok": True, "answered_during_run": False})
            if what == "stop":
                if self.stop_code != 200:
                    return httpx.Response(self.stop_code, json={"detail": "stop failed"})
                self.pending = [p for p in self.pending if p.get("session_id") != sid]
                self._later(self.on_stop(sid))
                return httpx.Response(200, json={"ok": True})
            if what == "pending":
                return httpx.Response(200, json={"pending": [
                    p for p in self.pending if p.get("session_id") == sid]})
            if what == "messages":
                return httpx.Response(200, json=self.messages.get(sid, []))
            if what == "deliver" and method == "POST":
                # server.deliver_session (server.py:8014): DeliverBody {part, open_issue}
                return httpx.Response(200, json=self.deliver_answer)
        return httpx.Response(404, json={"detail": "not found"})

    @asynccontextmanager
    async def connect(self):
        self.connects += 1
        if self.stream_error is not None:
            raise self.stream_error

        async def stream():
            while True:
                e = await self.queue.get()
                if e is _DROP:
                    raise ConnectionResetError("the stream dropped")
                if isinstance(e, BaseException):
                    raise e
                yield e

        yield stream()


def message(text: str, **over) -> dict:
    """What a message posts to `POST …/tasks`: the body the web composer sends (api.ts
    enqueueTask from ConversationPane's submit) — the session's think level ("" = inherit), no deep
    research, the default depth, verify as Settings' `verify_before_done` (off in these settings)
    unless the session chose otherwise, and no attachments."""
    body = {"text": text, "reasoning_effort": "", "deep_research": False, "depth": "grundig",
            "verify": False, "attachments": []}
    body.update(over)
    return body


def finished_turn(sid: str, answer: str) -> list[dict]:
    return [
        {"type": "session_status", "session_id": sid, "status": "queued"},
        {"type": "session_status", "session_id": sid, "status": "running"},
        {"type": "run_started", "session_id": sid, "task": "x"},
        {"type": "tool_call_start", "session_id": sid, "id": "t1", "tool": "shell",
         "args_raw": json.dumps({"command": 'rg -n "handbrake" src/'})},
        {"type": "tool_call_result", "session_id": sid, "id": "t1", "tool": "shell", "ok": True,
         "summary": "14 matches in 3 files", "result": {}},
        {"type": "assistant_token", "session_id": sid, "delta": answer[:4]},
        {"type": "assistant_token", "session_id": sid, "delta": answer[4:]},
        {"type": "assistant_message_complete", "session_id": sid, "content": answer},
        {"type": "run_finished", "session_id": sid},
        {"type": "session_status", "session_id": sid, "status": "done"},
    ]


def blueprint_node(nid: str, title: str, status: str, parent: str | None = None,
                   children=()) -> dict:
    """A node as GET /api/sessions/{id}/blueprint serves it (server.py get_blueprint)."""
    return {"id": nid, "title": title, "status": status, "acceptance": "", "interfaces": "",
            "parent": parent, "children": list(children), "delegation_id": None,
            "check_results": [], "unjudged": "", "fix_rounds": 0, "fix_for": ""}


def plan_run(sid: str) -> list[dict]:
    """What a queued plan run streams: queued (engine.enqueue) → running → its run → done."""
    return [
        {"type": "session_status", "session_id": sid, "status": "queued"},
        {"type": "session_status", "session_id": sid, "status": "running"},
        {"type": "run_started", "session_id": sid, "task": "Execute the plan."},
        {"type": "assistant_message_complete", "session_id": sid, "content": "Plan ran."},
        {"type": "run_finished", "session_id": sid},
        {"type": "session_status", "session_id": sid, "status": "done"},
    ]


# ---- driving the app ----------------------------------------------------------------------
def tty_console() -> Console:
    return Console(file=io.StringIO(), width=120, height=40, force_terminal=True,
                   color_system="truecolor")


def make_app(server: FakeServer, tmp: Path, *, cwd=None, options=None, console=None,
             pt_input=None, lines=None, interactive=True):
    console = console or tty_console()
    renderer = Renderer(console, theme=load_theme(themes_dir=FIXTURES / "absent"))
    renderer.show_header(HeaderInfo())          # as first_paint does, before anything is fetched
    api = session_app.Api("http://glyph.test", transport=httpx.MockTransport(server.handler))
    return SessionApp(
        renderer=renderer, api=api, connect=server.connect, options=options or Options(),
        cwd=str(cwd or server.root), history=tmp / "config" / "glyph" / "history",
        interactive=interactive, pt_input=pt_input,
        pt_output=DummyOutput() if interactive else None, lines=lines,
        themes_dir=FIXTURES)


async def until(cond, timeout=5.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        if loop.time() > end:
            raise AssertionError("condition never became true")
        await asyncio.sleep(0.01)


async def at_prompt(app):
    await until(lambda: app.mode == "prompt")


def screen_of(app) -> Screen:
    return Screen(app.renderer.console.file.getvalue())


async def run_keys(app, pipe, *steps, timeout=10.0):
    """Run the app; each step is text to type once the prompt is back, or a coroutine function
    to await (for waiting on the fake server mid-turn)."""
    task = asyncio.create_task(app.run())
    try:
        for step in steps:
            if callable(step):
                await step()
            else:
                await at_prompt(app)
                pipe.send_text(step)
        return await asyncio.wait_for(task, timeout)
    finally:
        if not task.done():
            task.cancel()


# ---- a message goes out, the stream comes back ---------------------------------------------
async def test_a_message_reaches_the_server_and_its_stream_is_rendered(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def turn_done():
            await until(lambda: server.posts("/tasks"))
            await at_prompt(app)

        code = await run_keys(app, pipe, "hello there\r", turn_done, "/exit\r")
    assert code == 0
    # the cwd is the project's root: the session is born in that project, titled by the message
    created = server.posts("/api/projects/p1/sessions")
    assert created == [{"title": "hello there"}]
    sid = server.sessions["p1"][0]["id"]
    assert server.posts(f"/api/sessions/{sid}/tasks") == [message("hello there")]
    lines = screen_of(app).lines
    assert "› hello there" in lines
    assert '● shell(rg -n "handbrake" src/)' in lines
    assert "  ⎿  14 matches in 3 files" in lines
    assert lines.count("You said: hello there") == 1         # streamed, then committed once
    # the header went to scrollback before the prompt took the screen
    assert any("project  Acme · 2 repos" in ln for ln in lines)
    # what was sent is in the history file under the person's config dir (here: tmp_path)
    assert "hello there" in (tmp_path / "config" / "glyph" / "history").read_text()


async def test_the_header_is_in_scrollback_and_nothing_is_live_when_the_prompt_shows(tmp_path):
    server = FakeServer(tmp_path)
    live_at_prompt = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def look():
            await at_prompt(app)
            live_at_prompt.append(app.renderer._live)
            assert any("project  Acme · 2 repos" in ln for ln in screen_of(app).lines)
            assert any("model    sparks · GLM-5.3" in ln for ln in screen_of(app).lines)

        async def after_turn():
            await until(lambda: server.posts("/tasks"))
            await at_prompt(app)
            live_at_prompt.append(app.renderer._live)

        await run_keys(app, pipe, look, "hi\r", after_turn, "/exit\r")
    assert live_at_prompt == [None, None]     # rich's Live never shares the cursor with the prompt


async def test_the_timer_ticks_while_a_turn_runs_and_stops_when_idle(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [{"type": "run_started", "session_id": sid, "task": text}]
    ticks = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        real_tick = app.renderer.tick
        app.renderer.tick = lambda: (ticks.append(app.mode), real_tick())

        async def working():
            await until(lambda: app.renderer.working)
            await asyncio.sleep(0.35)
            sid = server.sessions["p1"][0]["id"]
            server.push({"type": "run_finished", "session_id": sid})
            await at_prompt(app)
            ticks.append("-- idle --")
            await asyncio.sleep(0.35)

        await run_keys(app, pipe, "go\r", working, "/exit\r")
    during = ticks[:ticks.index("-- idle --")]
    after = ticks[ticks.index("-- idle --") + 1:]
    assert during.count("turn") >= 2          # ~10 a second while the turn runs
    assert after == []                        # and none while the prompt waits


async def test_the_session_is_created_in_the_part_that_holds_the_cwd(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, cwd=server.root / "render")

        async def sent():
            await until(lambda: server.posts("/tasks"))

        await run_keys(app, pipe, "fix it\r", sent, "/exit\r")
    assert server.posts("/api/projects/p1/sessions") == [{"title": "fix it",
                                                          "part_id": "part-render"}]


async def test_a_multi_line_message_is_sent_whole(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def sent():
            await until(lambda: server.posts("/tasks"))

        # Alt+Enter (ESC CR), Ctrl+J and Shift+Enter (kitty's CSI u) insert a newline; Enter sends
        await run_keys(app, pipe, "one\x1b\rtwo\nthree\x1b[13;2ufour\r", sent, "/exit\r")
    assert server.posts("/tasks") == [message("one\ntwo\nthree\nfour")]


# ---- interrupting --------------------------------------------------------------------------
async def test_esc_during_a_turn_calls_the_servers_stop(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [
        {"type": "session_status", "session_id": sid, "status": "running"},
        {"type": "run_started", "session_id": sid, "task": text},
        {"type": "assistant_token", "session_id": sid, "delta": "Working on it"},
    ]
    server.on_stop = lambda sid: [
        {"type": "run_finished", "session_id": sid},
        {"type": "session_status", "session_id": sid, "status": "stopped"},
    ]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def working_then_esc():
            await until(lambda: server.posts("/tasks") and app.renderer.working)
            pipe.send_text("\x1b")
            await until(lambda: server.posts("/stop"))

        code = await run_keys(app, pipe, "long job\r", working_then_esc, "\x04")
    assert code == 0
    sid = server.sessions["p1"][0]["id"]
    assert server.posts(f"/api/sessions/{sid}/stop") == [None]
    assert not app.renderer.working
    assert "Working on it" in screen_of(app).lines   # what streamed before the stop is kept


async def test_esc_while_the_task_is_still_queued_takes_it_out_of_the_queue(tmp_path):
    # Still waiting in the queue, a task has no run to stop: Esc takes it out of the queue
    # (POST /api/queue/remove), stops nothing, and the turn ends. (Before the N5 round this test
    # expected a /stop and a status-only end; the behaviour changed on purpose.)
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [
        {"type": "session_status", "session_id": sid, "status": "queued"}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def queued_then_esc():
            await until(lambda: server.posts("/tasks") and app.mode == "turn")
            await asyncio.sleep(0.1)
            pipe.send_text("\x1b")
            await until(lambda: server.posts("/api/queue/remove"))
            await asyncio.wait_for(at_prompt(app), 3)

        code = await run_keys(app, pipe, "later\r", queued_then_esc, "/exit\r")
    assert code == 0
    assert not server.posts("/stop")
    assert not server.queued_items


async def test_a_turn_ended_only_by_its_status_leaves_nothing_live(tmp_path):
    # Stopped mid-run with a sub-agent out, the session's status is the last word: the working
    # line and the sub-agent's spinner must not stay under the prompt.
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [
        {"type": "run_started", "session_id": sid, "task": text},
        {"type": "delegation_started", "session_id": sid, "id": "d1", "employee": "",
         "role": "research", "task": "look around", "parent_delegation_id": None},
        {"type": "assistant_token", "session_id": sid, "delta": "Half an answer"},
    ]
    server.on_stop = lambda sid: [
        {"type": "session_status", "session_id": sid, "status": "stopped"}]
    live_at_prompt = []
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def esc():
            await until(lambda: app.renderer.working)
            pipe.send_text("\x1b")
            await until(lambda: server.posts("/stop"))
            await at_prompt(app)
            live_at_prompt.append(app.renderer._live)

        await run_keys(app, pipe, "go\r", esc, "/exit\r")
    assert live_at_prompt == [None]
    assert not app.renderer.working
    assert "Half an answer" in screen_of(app).lines


async def test_ctrl_c_once_stops_the_turn_twice_leaves(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [
        {"type": "run_started", "session_id": sid, "task": text}]
    server.on_stop = lambda sid: []          # a stop the server has not acted on yet
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def ctrl_c_twice():
            await until(lambda: app.renderer.working)
            pipe.send_text("\x03")
            await until(lambda: server.posts("/stop"))
            pipe.send_text("\x03")

        code = await asyncio.wait_for(run_keys(app, pipe, "go\r", ctrl_c_twice), 10)
    assert code == 0
    assert len(server.posts("/stop")) == 1


async def test_ctrl_c_at_the_prompt_warns_once_then_leaves(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def warned():
            await until(lambda: "again to exit" in screen_of(app).text)

        code = await run_keys(app, pipe, "\x03", warned, "\x03")
    assert code == 0
    assert not server.posts("/tasks")


async def test_keys_typed_during_a_turn_wait_for_the_next_prompt(tmp_path):
    server = FakeServer(tmp_path)
    server.on_task = lambda sid, text: [{"type": "run_started", "session_id": sid, "task": text}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def type_ahead():
            await until(lambda: app.renderer.working)
            pipe.send_text("/exi")
            await asyncio.sleep(0.2)
            sid = server.sessions["p1"][0]["id"]
            server.push({"type": "run_finished", "session_id": sid})
            await at_prompt(app)

        code = await run_keys(app, pipe, "go\r", type_ahead, "t\r")
    assert code == 0            # "/exi" typed mid-turn + "t\r" at the prompt = /exit
    assert not server.posts("/stop")


# ---- commands ------------------------------------------------------------------------------
async def test_new_creates_a_session_and_the_next_message_goes_to_it(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def created():
            await until(lambda: server.posts("/api/projects/p1/sessions"))

        async def sent():
            await until(lambda: server.posts("/tasks"))

        await run_keys(app, pipe, "/new Split the encoder\r", created, "go\r", sent, "/exit\r")
    assert server.posts("/api/projects/p1/sessions") == [{"title": "Split the encoder"}]
    sid = server.sessions["p1"][0]["id"]
    assert server.posts(f"/api/sessions/{sid}/tasks") == [message("go")]
    assert app.renderer.session_id == sid


async def test_sessions_lists_and_resume_by_number_switches(tmp_path):
    server = FakeServer(tmp_path)
    server.sessions["p1"] = [
        {"id": "a" * 32, "project_id": "p1", "title": "Encoder split", "status": "done"},
        {"id": "b" * 32, "project_id": "p1", "title": "Relay errors", "status": "idle"},
    ]
    server.messages["b" * 32] = [
        {"id": "m1", "role": "user", "content": "who listens on error?"},
        {"id": "m2", "role": "thought", "content": "internal musing"},
        {"id": "m3", "role": "assistant", "content": "The relay does."},
    ]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def listed():
            await until(lambda: "Relay errors" in screen_of(app).text)

        async def sent():
            await until(lambda: server.posts("/tasks"))

        await run_keys(app, pipe, "/sessions\r", listed, "/resume 2\r", "and then?\r", sent,
                       "/exit\r")
    text = screen_of(app).text
    assert "1  aaaaaaaa  done  Encoder split" in text
    assert "2  bbbbbbbb  idle  Relay errors" in text
    assert server.posts(f"/api/sessions/{'b' * 32}/tasks") == [message("and then?")]
    assert not server.posts("/api/projects/p1/sessions")           # resuming creates nothing
    # the resumed conversation's tail is shown — never its UI-only rows
    assert "› who listens on error?" in text and "The relay does." in text
    assert "internal musing" not in text


async def test_resume_flag_opens_that_session_by_prefix(tmp_path):
    server = FakeServer(tmp_path)
    server.sessions["p2"] = [{"id": "c" * 32, "project_id": "p2", "title": "Landing page",
                              "status": "idle"}]
    with create_pipe_input() as pipe:
        # the cwd is Acme's, but the session named belongs to Website: it wins
        app = make_app(server, tmp_path, pt_input=pipe, options=Options(resume="cccc"))

        async def sent():
            await until(lambda: server.posts("/tasks"))

        await run_keys(app, pipe, "more\r", sent, "/exit\r")
    assert server.posts(f"/api/sessions/{'c' * 32}/tasks") == [message("more")]
    assert app.project["id"] == "p2"


async def test_stop_command_posts_stop(tmp_path):
    server = FakeServer(tmp_path)
    server.sessions["p1"] = [{"id": "d" * 32, "project_id": "p1", "title": "x", "status": "idle"}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=Options(resume="d" * 32))

        async def stopped():
            await until(lambda: server.posts("/stop"))

        await run_keys(app, pipe, "/stop\r", stopped, "/exit\r")
    assert server.posts(f"/api/sessions/{'d' * 32}/stop") == [None]


async def test_help_names_only_what_works(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def helped():
            await until(lambda: "/resume" in screen_of(app).text)

        await run_keys(app, pipe, "/help\r", helped, "/exit\r")
    text = screen_of(app).text
    for name in ("/help", "/sessions", "/resume", "/new", "/stop", "/theme", "/clear", "/exit",
                 "/plan", "/improve", "/model", "/servers", "/rename", "/pin", "/unpin",
                 "/delete", "/project", "/approve-all", "/plan-mode", "/think", "/verify",
                 "/research"):
        assert name in text
    assert "/frobnicate" not in text
    assert "esc" in text


async def test_question_mark_on_an_empty_prompt_shows_the_help(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def helped():
            await until(lambda: "/sessions" in screen_of(app).text)

        await run_keys(app, pipe, "?", helped, "/exit\r")
    assert not server.posts("/tasks")


async def test_clear_clears_the_screen(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def cleared():
            await until(lambda: "\x1b[2J" in app.renderer.console.file.getvalue())

        await run_keys(app, pipe, "/clear\r", cleared, "/exit\r")


async def test_resume_with_no_argument_offers_the_sessions(tmp_path):
    server = FakeServer(tmp_path)
    server.sessions["p1"] = [
        {"id": "a" * 32, "project_id": "p1", "title": "Encoder split", "status": "done"},
        {"id": "b" * 32, "project_id": "p1", "title": "Relay errors", "status": "idle"},
    ]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def pick_second():
            await until(lambda: app.choosing)
            pipe.send_text("2")
            await until(lambda: app.session_id == "b" * 32)

        await run_keys(app, pipe, "/resume\r", pick_second, "/exit\r")
    assert "Resumed · Relay errors" in screen_of(app).text


def test_switching_session_forgets_the_previous_context_and_plan():
    console = tty_console()
    r = Renderer(console, theme=load_theme(themes_dir=FIXTURES / "absent"), session_id="a")
    r.handle({"type": "context_usage", "session_id": "a", "used": 184_000, "limit": 850_000})
    r.set_plan(3, 8)
    assert "ctx 184k/850k" in r.status_line().plain and "plan 3/8" in r.status_line().plain
    r.switch_session("b")
    assert "ctx" not in r.status_line().plain and "plan" not in r.status_line().plain
    r.handle({"type": "context_usage", "session_id": "a", "used": 1, "limit": 2})
    assert "ctx" not in r.status_line().plain          # the old session's events are not ours


def test_completion_offers_only_implemented_commands():
    assert set(COMMANDS) == {"/help", "/sessions", "/resume", "/new", "/stop", "/theme",
                             "/clear", "/exit", "/expand", "/plan", "/improve", "/autopilot",
                             "/branches",
                             "/model",
                             "/servers", "/rename", "/pin", "/unpin", "/delete", "/project",
                             "/approve-all", "/plan-mode", "/think", "/verify", "/research"}
    assert [c for c, _ in slash_completions("/")] == list(COMMANDS)
    assert [c for c, _ in slash_completions("/re")] == ["/resume", "/rename", "/research"]
    assert [c for c, _ in slash_completions("/res")] == ["/resume", "/research"]
    assert slash_completions("hello /re") == []
    assert slash_completions("/frob") == []


def test_theme_ids_complete_after_theme(tmp_path):
    (tmp_path / "tokyo-night.json").write_text("{}")
    (tmp_path / "paper.json").write_text("{}")
    assert [c for c, _ in slash_completions("/theme p", themes_dir=tmp_path)] == ["paper"]


async def test_theme_switches_the_colours_and_an_unknown_one_is_refused(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def switched():
            await until(lambda: app.renderer.theme.id == "test-contrast")

        async def refused():
            await until(lambda: "no-such" in screen_of(app).text)

        await run_keys(app, pipe, "/theme test-contrast\r", switched, "/theme no-such\r",
                       refused, "/exit\r")
    assert app.renderer.theme.id == "test-contrast"
    scr = screen_of(app)
    assert "No theme named no-such" in scr.text
    # what is drawn after the switch is in the new theme's colours
    new = load_theme("test-contrast", themes_dir=FIXTURES)
    assert new.colors["dim"] != load_theme(themes_dir=FIXTURES / "absent").colors["dim"]
    assert scr.fg("Theme · ") == new.colors["dim"]
    # the switch persists through Settings -> Appearance; the refused switch PUTs nothing
    assert server.puts("/api/settings/appearance") == [{"ui_theme": "test-contrast"}]


async def test_theme_with_no_name_lists_the_themes_and_saves_nothing(tmp_path):
    """The listing branch only reads: nothing is PUT, and the theme on screen stays."""
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        before = app.renderer.theme.id

        async def listed():
            await until(lambda: "test-contrast" in screen_of(app).text)

        await run_keys(app, pipe, "/theme\r", listed, "/exit\r")
    assert app.renderer.theme.id == before
    assert server.puts("/api/settings/appearance") == []


async def test_a_theme_the_server_refuses_leaves_the_screen_in_the_old_one(tmp_path):
    """The PUT goes first. Switching the renderer before it left the terminal in the new theme while
    the line under it said "/theme failed" — and the next launch reverted, since nothing was saved."""
    server = FakeServer(tmp_path)
    server.appearance_code = 400
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        before = app.renderer.theme.id

        async def refused():
            await until(lambda: "theme failed" in screen_of(app).text)

        await run_keys(app, pipe, "/theme test-contrast\r", refused, "/exit\r")
    assert before != "test-contrast"
    assert app.renderer.theme.id == before


async def test_switching_theme_twice_puts_twice_with_the_theme_just_switched_to(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def first():
            await until(lambda: app.renderer.theme.id == "test-contrast")

        async def second():
            await until(lambda: app.renderer.theme.id == "tokyo-night")

        await run_keys(app, pipe, "/theme test-contrast\r", first, "/theme tokyo-night\r",
                       second, "/exit\r")
    assert server.puts("/api/settings/appearance") == [
        {"ui_theme": "test-contrast"}, {"ui_theme": "tokyo-night"}]


async def test_an_unknown_command_is_refused_but_a_path_is_a_message(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)

        async def refused():
            await until(lambda: "/frobnicate" in screen_of(app).text)

        async def sent():
            await until(lambda: server.posts("/tasks"))

        await run_keys(app, pipe, "/frobnicate\r", refused, "/etc/hosts looks wrong\r", sent,
                       "/exit\r")
    assert "Unknown command /frobnicate" in screen_of(app).text
    assert server.posts("/tasks") == [message("/etc/hosts looks wrong")]


# ---- picking the project -------------------------------------------------------------------
async def test_project_flag_wins_over_the_cwd(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=Options(project="website"))

        async def sent():
            await until(lambda: server.posts("/tasks"))

        await run_keys(app, pipe, "hi\r", sent, "/exit\r")
    assert server.posts("/api/projects/p2/sessions") == [{"title": "hi"}]


async def test_an_unknown_project_flag_is_an_error(tmp_path, capsys):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=Options(project="nope"))
        code = await asyncio.wait_for(app.run(), 5)
    assert code == 2
    assert "nope" in capsys.readouterr().err


async def test_no_project_for_the_cwd_asks_with_an_inline_choice(tmp_path):
    server = FakeServer(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, cwd=tmp_path / "elsewhere")

        async def chosen():
            await until(lambda: app.choosing)
            assert app.renderer._live is None      # the header went to scrollback first
            pipe.send_text(DOWN + DOWN + "\r")
            await until(lambda: app.project is not None)

        async def sent():
            await until(lambda: server.posts("/tasks"))

        await run_keys(app, pipe, chosen, "hi\r", sent, "/exit\r")
    assert app.project["id"] == "p2"
    assert server.posts("/api/projects/p2/sessions") == [{"title": "hi"}]


async def test_a_folder_in_no_project_offers_a_new_project_for_it_first(tmp_path):
    server = FakeServer(tmp_path)
    here = tmp_path / "newsite"
    here.mkdir()
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, cwd=here)

        async def chosen():
            await until(lambda: app.choosing)
            pipe.send_text("\r")                        # the recommended first choice
            await until(lambda: app.project is not None)

        async def sent():
            await until(lambda: server.posts("/tasks"))

        await run_keys(app, pipe, chosen, "hi\r", sent, "/exit\r")
    assert server.posts("/api/projects") == [
        {"name": "newsite", "role": "", "root_dir": str(here.resolve())}]
    new = app.project
    assert new["name"] == "newsite" and new["root_dir"] == str(here.resolve())
    assert server.posts(f"/api/projects/{new['id']}/sessions") == [{"title": "hi"}]


async def test_with_no_projects_at_all_the_folder_can_become_the_first(tmp_path):
    server = FakeServer(tmp_path, projects=[])
    here = tmp_path / "first"
    here.mkdir()
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, cwd=here)

        async def chosen():
            await until(lambda: app.choosing)
            pipe.send_text("\r")
            await until(lambda: app.project is not None)

        await run_keys(app, pipe, chosen, "/exit\r")
    assert server.posts("/api/projects") == [
        {"name": "first", "role": "", "root_dir": str(here.resolve())}]
    assert app.project["name"] == "first"


async def test_one_project_elsewhere_is_not_taken_for_this_folder(tmp_path):
    only = {"id": "p1", "name": "alpha", "role": "", "root_dir": str(tmp_path / "alpha")}
    server = FakeServer(tmp_path, projects=[only])
    here = tmp_path / "other"
    here.mkdir()
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, cwd=here)

        async def chosen():
            await until(lambda: app.choosing)
            pipe.send_text(DOWN + "\r")                 # the existing project, on purpose
            await until(lambda: app.project is not None)

        await run_keys(app, pipe, chosen, "/exit\r")
    assert app.project["id"] == "p1"
    assert server.posts("/api/projects") == []


async def test_an_unreachable_server_says_how_to_start_it(tmp_path, capsys):
    server = FakeServer(tmp_path)
    server.down = True
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        code = await asyncio.wait_for(app.run(), 5)
    assert code == 1
    assert "glyph serve" in capsys.readouterr().err


# ---- a run that starts elsewhere -----------------------------------------------------------
async def test_a_run_started_elsewhere_takes_the_screen_from_the_prompt(tmp_path):
    server = FakeServer(tmp_path)
    sid = "e" * 32
    server.sessions["p1"] = [{"id": sid, "project_id": "p1", "title": "x", "status": "idle"}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=Options(resume=sid))

        async def elsewhere():
            await at_prompt(app)
            pipe.send_text("half-typ")
            await asyncio.sleep(0.1)
            server.push(*finished_turn(sid, "Done from the web.")[2:])
            await until(lambda: "Done from the web." in screen_of(app).lines)
            await at_prompt(app)
            pipe.send_text("ed\r")
            await until(lambda: server.posts("/tasks"))

        await run_keys(app, pipe, elsewhere, "/exit\r")
    # what was half typed when the run took the screen is still there when the prompt returns
    assert server.posts("/tasks") == [message("half-typed")]


async def test_resuming_a_running_session_follows_its_run(tmp_path):
    server = FakeServer(tmp_path)
    sid = "f" * 32
    server.sessions["p1"] = [{"id": sid, "project_id": "p1", "title": "Busy", "status": "running"}]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=Options(resume=sid))

        async def follows():
            await until(lambda: app.mode == "turn" and app.renderer.working)
            server.push({"type": "assistant_message_complete", "session_id": sid,
                         "content": "Finished the build."},
                        {"type": "run_finished", "session_id": sid})
            await at_prompt(app)

        await run_keys(app, pipe, follows, "/exit\r")
    assert "Finished the build." in screen_of(app).lines


# ---- a pipe --------------------------------------------------------------------------------
async def test_a_non_tty_run_prints_plain_lines(tmp_path):
    server = FakeServer(tmp_path)
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False,
                   lines=io.StringIO("what is this?\n"))
    code = await asyncio.wait_for(app.run(), 5)
    assert code == 0
    out = console.file.getvalue()
    assert "\x1b" not in out
    lines = out.splitlines()
    assert "project  Acme · 2 repos" in lines
    assert "› what is this?" in lines
    assert '● shell(rg -n "handbrake" src/)' in lines
    assert lines.count("You said: what is this?") == 1
    assert server.posts("/tasks") == [message("what is this?")]


async def test_a_non_tty_run_with_no_project_says_to_pass_one(tmp_path, capsys):
    server = FakeServer(tmp_path)
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False,
                   lines=io.StringIO("hi\n"), cwd=tmp_path / "elsewhere")
    code = await asyncio.wait_for(app.run(), 5)
    assert code == 2
    err = capsys.readouterr().err
    assert "-p" in err and "Acme" in err and "Website" in err


# ---- wiring ---------------------------------------------------------------------------------
def test_history_lives_in_the_persons_config_dir(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert history_path() == tmp_path / ".config" / "glyph" / "history"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert history_path() == tmp_path / "xdg" / "glyph" / "history"


def test_glyph_with_no_arguments_opens_the_session(monkeypatch):
    from glyph import cli

    seen = []
    monkeypatch.setattr(session_app, "main", lambda argv: seen.append(argv) or 0)
    with pytest.raises(SystemExit) as exit_:
        cli.main([])
    assert exit_.value.code == 0
    with pytest.raises(SystemExit):
        cli.main(["-p", "website", "--resume", "abc"])
    assert seen == [[], ["-p", "website", "--resume", "abc"]]


def test_subcommands_are_untouched(monkeypatch):
    from glyph import cli

    monkeypatch.setattr(session_app, "main", lambda argv: pytest.fail("session opened"))
    ran = []
    monkeypatch.setattr(cli, "cmd_status", lambda args: ran.append("status"))
    cli.main(["status"])
    assert ran == ["status"]


def test_first_paint_imports_no_network_or_prompt_stack():
    """The header paints before httpx, websockets, prompt_toolkit or asyncio are imported."""
    backend = str(Path(__file__).resolve().parents[2] / "backend")
    code = ("import io, sys\n"
            "from rich.console import Console\n"
            "import glyph.cli\n"
            "from glyph.cli_session.app import first_paint, Options\n"
            "first_paint(Console(file=io.StringIO(), force_terminal=True, width=100), Options())\n"
            "bad = [m for m in sys.modules if m.split('.')[0] in ('httpx', 'websockets',"
            " 'prompt_toolkit', 'asyncio') or m.startswith(('glyph.server', 'glyph.agent'))]\n"
            "print(bad)\n")
    env = {**os.environ, "PYTHONPATH": backend}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


async def test_resume_shows_the_runs_own_failure(tmp_path):
    """A run whose model could not be reached is recorded as an `error` row (2026-10-02). Resumed
    in the terminal, a session that only shows user/assistant rows reads as one that was asked and
    never answered — the failure is said, in the same words, as the live run_error said it."""
    server = FakeServer(tmp_path)
    sid = "e" * 32
    server.sessions["p1"] = [{"id": sid, "project_id": "p1", "title": "plan P1", "status": "error"}]
    said = "Could not reach the model server at http://llm-server.local:8080/v1: [Errno 8] not known"
    server.messages[sid] = [
        {"id": "m1", "role": "user", "content": "Plan this"},
        {"id": "m2", "role": "error", "content": said},
        {"id": "m3", "role": "error", "content": "a sub-agent's", "delegation_id": "d1"},
    ]
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe, options=Options(resume=sid))

        async def shown():
            await until(lambda: "llm-server.local" in screen_of(app).text)

        await run_keys(app, pipe, shown, "/exit\r")
    text = screen_of(app).text
    assert "› Plan this" in text and f"✗ {said}" in text
    assert "a sub-agent's" not in text
