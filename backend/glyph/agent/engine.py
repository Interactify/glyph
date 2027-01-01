"""The queue engine — one employee, one global FIFO queue, worked sequentially.

There is a single local model, so the honest model is: one task at a time. Every
message you send is enqueued; a single worker drains the queue in order, running
each task to completion with its project's role + learned knowledge, persisting
the result and broadcasting events live to any connected UI.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import json
import os
import re
import subprocess
import time
import traceback
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from collections.abc import Awaitable
from typing import Callable

from glyph.agent import events as ev
from glyph.live import REGISTRY as _live_view
from glyph.tools import browser_container as _browser_container
from glyph.agent import humanwait
from glyph.agent import offclock as _offclock
from glyph.procgroup import command_shell
from glyph.media import gate as _media_gate
from glyph.agent.approval import UNATTENDED_ANSWERS
from glyph.agent.behaviours import coordinator_revision_text, leaf_retry_text, tagged_task
from glyph.agent.compaction import compress_session, needs_compression
from glyph.agent.context_budget import carries_transcript, context_budget as _context_budget
from glyph.agent.effort import resolve_effort
from glyph.agent.locks import RepoLocks
from glyph.agent.loop import _estimate_tokens, _safe_args, context_calibration
from glyph.agent.manifest import Manifest
from glyph.agent.orchestrator import run_task
from glyph.agent.playbooks import (PLAYBOOKS, is_read_only_playbook,
                                   is_report_only_playbook, playbook_tools)
from glyph.agent.plan_executor import LeafLanding, LeafRun
from glyph.agent import plan_ready as _plan_ready
from glyph.agent.run_models import (RunModels, availability as _availability,
                                    fallback_note as _fallback_note, run_models, large_tier)
from glyph import model_servers as _model_servers
from glyph.agent import worktrees as _worktrees
from glyph.knowledge.store import _slug
from glyph.persistence.db import Database
from glyph import plugins
from glyph.plugins.facts import early_facts, gather_run_facts

# Cap the silent background self-improvement reflection. It's one LLM call, but a reasoning
# model can spiral into an unbounded generation that pegs the GPU invisibly — so bound it.
_REFLECT_TIMEOUT = 120
#: Drafting the eight scope lines from a confirmed ledger: one model call.
SCOPE_DRAFT_TIMEOUT_S = 120.0

#: How long the end-of-run citation check may take. It reads files and walks at most
#: `citations.MAX_WALK_FILES` per part, so this is a deadline, not an expected duration.
CITATION_CHECK_TIMEOUT_S = 30.0

#: How long a judge or sub-agent on ANOTHER model server may spend asking that server for its own
#: context window. Past it, the run gets the smaller of the main window and the configured default —
#: never the main model's window, which is what sent an 850k to a 38k verifier.
FOREIGN_WINDOW_TIMEOUT_S = 10.0


# A human must have time to review and decide on a blocked task — 24 h avoids a silent
# "skip" from a 5-minute default timeout while still preventing a stalled session forever.
_BLOCKED_TIMEOUT = 24 * 3600
#: How long a clarify question may sit unanswered before it becomes an inbox notification. Long
#: enough that a present user typing an answer never gets pinged; short enough that an absent one
#: finds out the run is waiting rather than discovering it hours later.
_ATTENTION_GRACE = 90.0

#: What a card action or an undo says when a run (or a delivery) holds the repository's git lock.
#: The lock is per repository (`repo_locks`), so "busy" means something is working in THIS one.
GIT_BUSY = "Git is busy with another run in this repository — try again when it finishes."

#: The lead of a stopped branch's row and result when its sub-task HAD finished and was waiting
#: its turn to land: what follows says where the work is.
STOPPED_BEFORE_LANDING = "Stopped after the sub-task finished, before its work landed."


class _Refusal(str):
    """The output of a check the person (or an unattended run's rules) did not allow to run. Still
    a string — every reader of a check's output keeps working — but never a fact about the tree:
    the regression cache of a plan run on branches does not keep one."""


@dataclass(frozen=True)
class LandingRecord:
    """One landing of a plan leaf's attempt: the checkout's HEAD just before (`pre`) and after
    (`post`) its fast-forward, and the paths it changed (`dev_env.landed_paths`).

    `pre`/`post` are the session folder's repository only. In a project of several repositories a
    landing can move another one and leave that one's HEAD where it was; `elsewhere` holds each
    OTHER repository whose HEAD the landing was observed to move: its top → `(pre, post)`."""
    did: str
    pre: str
    post: str
    paths: list
    elsewhere: dict = field(default_factory=dict)


@dataclass
class _LeafWork:
    """The engine's side of a plan leaf's run on a branch (`LeafRun.handle`): its copy of the
    project (`worktrees.Copy`), what became of its work (`bstate`, shared with its keeper), and how
    its sub-agent ended. `ended` is set once its row has been written — by the landing, or by a
    drop."""
    wt: object
    bstate: dict
    status: str
    ok: bool
    title: str = ""
    ended: bool = False
    #: The shell commands its sub-agent ran in the copy that made an ignored dependency folder
    #: (`worktrees.DEPENDENCY_DIRS`), as observed: `(command, working dir relative to the worktree,
    #: the folders it made, the repository that worktree is of)`, in order.
    installs: list = field(default_factory=list)
    #: What its landing changed, per repository: repository → paths relative to it.
    landed_in: dict = field(default_factory=dict)


def _trees(handle) -> list:
    """The worktrees of a sub-agent's branch handle: a delegate's one `Worktree`, or every
    repository's worktree of a plan leaf's `Copy`."""
    return list(handle.trees) if isinstance(handle, _worktrees.Copy) else [handle]


def _branch_of(handle) -> str:
    """The branch a handle's work is on — one name, the same in every repository of a copy."""
    return _trees(handle)[0].branch


def _kept_where(handle, trees) -> str:
    """Where work that did not land is: "branch X", and in a copy of several repositories, which
    of them (`trees`, the ones holding it)."""
    if len(_trees(handle)) <= 1:
        return f"branch {_branch_of(handle)}"
    names = ", ".join(os.path.basename(t.repo) for t in trees) or "no repository"
    return f"branch {_branch_of(handle)} in {names}"

# Event types that await a user response — tracked as pending prompts so a refresh can re-show them.
# The frontend applies these at once rather than on the next animation frame, reading them from
# frontend/src/lib/promptEvents.generated.json: after changing this set, regenerate that file with
# GLYPH_WRITE_PROMPT_EVENTS=1 pytest tests/backend/test_prompt_events_shared_with_frontend.py
_PROMPT_EVENT_TYPES = {"clarify_requested", "blocked_task", "approval_requested",
                       "password_requested", "verify_escalation", "branch_conflict",
                       "app_access_requested"}

#: A delegated sub-agent returns exactly ONE thing to whoever asked: its final message. Nothing else
#: it says travels — its tool calls and reasoning go to the event stream for the user to watch, not
#: into the orchestrator's prompt. Without being told, a sub-agent signs off with "I've looked into
#: it, everything seems fine", the substance from three messages earlier is lost, and the delegation
#: appears to have worked while returning nothing.
DELEGATION_RESULT_NOTE = (
    "\n\nYOUR FINAL MESSAGE IS THE RESULT. It is the only thing that goes back to whoever asked "
    "you; nothing else you write or run travels with it. So end with the findings themselves — the "
    "answer, the file:line, the number — and not a report that you found them. \"I've looked into "
    "it and it all seems fine\" returns nothing.")


def _cap_delegation_result(result: str, delegation_id: str, limit: int = 0) -> str:
    """What the orchestrator gets back: the head, plus the id that reaches the rest.

    The full text is already in `delegation.result` — this adds no storage and loses nothing. The id
    is on the wire too (DelegationStarted / DelegationComplete), so the UI can offer the same thing.
    A file was rejected for this: a sub-agent's `files` tool is confined to the session working
    directory — the user's own repository — and nothing may write there."""
    from glyph import config as _cfg_module
    from glyph.agent.loop import result_budget_chars
    # The same room any one tool result gets in this window (8%), never less than the old fixed cap:
    # a large window takes the whole report, as Claude Code's does, and a small one stays protected.
    cap = max(_cfg_module.DELEGATION_RESULT_CAP, result_budget_chars(limit) if limit > 0 else 0)
    if len(result) <= cap:
        return result
    return (result[:cap]
            + f"\n\n[…truncated. {len(result):,} characters in total; the full result is stored as "
              f'delegation {delegation_id}. Call delegation_read(id="{delegation_id}") when you '
              f"actually need the rest.]")

SUBTASK_SCHEMA = {
    "type": "object",
    "properties": {"subtasks": {
        "type": "array", "minItems": 2, "maxItems": 4,
        "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "title": {"type": "string"},
            "body": {"type": "string"}, "acceptance": {"type": "string"}},
            "required": ["id", "title", "body", "acceptance"]}}},
    "required": ["subtasks"],
}


def parse_subtasks(text: str):
    """The decomposer's answer, whatever shape it arrived in — or None if it isn't one.

    A CONSTRAINED provider returns `{"subtasks": [...]}` because a JSON-schema response_format needs
    an object at the root; an unconstrained one returns a bare array, or an array inside a fenced
    code block, or prose. All three good shapes have to work, or turning the constraint on breaks
    every provider that cannot take it. Prose returns None: measured on a real run, the model
    answered a split request with 115 characters of prose and the task blocked."""
    import json as _json
    t = (text or "").strip()
    if not t:
        return None
    for start, end in ((t.find("{"), t.rfind("}")), (t.find("["), t.rfind("]"))):
        if start == -1 or end <= start:
            continue
        try:
            data = _json.loads(t[start:end + 1])
        except ValueError:
            continue
        if isinstance(data, dict):
            data = data.get("subtasks")
        if isinstance(data, list) and data and all(isinstance(d, dict) for d in data):
            return data
    return None


_YES = {
    "yes", "y", "yep", "yeah", "yup", "sure", "ok", "okay", "go", "start", "begin", "do it",
    "go ahead", "please do", "ja", "jo", "jatak", "gerne", "okie", "kør", "kor", "værsgo",
    "vaersgo", "fyr", "sæt i gang", "saet i gang", "i gang", "kom i gang", "fyr løs", "fyr los",
    "just do it",
}
_CHANGE = ("men ", "dog ", "but ", "however", "though", "først ", "foerst ", "before ", "except",
           "undtagen")
#: Words that hold a go back wherever they stand in the answer. A refusal ("nej", "not", "don't",
#: "ik", "ingen"), a deferral or a time ("endnu", "later", "i morgen", "on Monday", "efter frokost",
#: "når jeg er tilbage"), throwing the plan away ("scrap it", "annuller", "start forfra"), a
#: restriction ("kun", "only" — the answer names a smaller job than the plan) and a hedge ("måske",
#: "maybe"). Danish puts "ikke" AFTER the verb, so "Start ikke" opens with a yes; that is why these
#: are looked for in the whole answer and not only after the first word. A word with a digit in it
#: holds too: it is a time ("kl. 14", "3pm") or a task number, and either one is not a plain go.
_HOLD = {
    # refusal
    "no", "nope", "nah", "nej", "ikke", "ik", "not", "don't", "dont", "never", "aldrig", "ingen",
    "ingenting", "intet", "stop",
    # deferral and time
    "vent", "venter", "wait", "hold", "later", "senere", "yet", "endnu", "tomorrow", "morgen",
    "tonight", "aften", "eftermiddag", "afternoon", "evening", "morning", "formiddag", "lunch",
    "frokost", "weekend", "week", "uge", "month", "måned", "hour", "hours", "minute", "minutes",
    "time", "timer", "minutter", "kl", "klokken", "o'clock", "after", "efter", "when", "når",
    "until", "indtil", "soon", "snart", "next", "næste", "moment", "øjeblik",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag",
    # throwing it away
    "scrap", "cancel", "annuller", "afbryd", "forfra", "over", "again", "igen", "different", "anden",
    # restriction and hedge
    "only", "kun", "maybe", "perhaps", "måske", "maaske", "hmm",
}
#: Affirmations built from a word in `_HOLD`. Taken out before `_HOLD` is looked for, and only these —
#: anything else with a "no" in it stays a no. Longest first, so a longer idiom is not cut short.
_AFFIRMING_IDIOMS = (
    "no need to change anything", "no need to change", "nothing to change", "no changes needed",
    "no changes", "no problem", "no worries", "not a problem", "why not", "can't wait", "cannot wait",
    "hvorfor ikke", "ikke noget problem", "intet problem", "ikke flere ændringer", "ingen ændringer",
    "ingen rettelser", "kan ikke vente",
)
#: Asking for the plan and not the build: "bare planlæg", "just plan it", "only the plan". The verb,
#: not the noun — "Flot planlægning, kør!" praises the plan and says go.
_ONLY_PLAN = re.compile(r"\bplanl(?:æ|ae)g(?:ge|ger)?\b|\b(?:just|only|bare|kun|keep)\s+(?:the\s+|a\s+)?plan",
                        re.IGNORECASE)


def wants_to_start(answer: str | None) -> bool:
    """Did the person just say yes to starting the plan?

    `answer is None` means nobody could be asked, and a gate that cannot reach anybody is a stall
    rather than a gate — it starts. See UNATTENDED_ANSWERS for the same reasoning.

    This was a prefix whitelist — startswith(("y","j","ok","go","start","kør")) — and it told a
    Danish user who answered "Gerne" that they had said no. The one thing a person does at this
    moment is answer in their own words, so read the words: an affirmative anywhere in a short
    answer counts, and an answer that asks for a CHANGE is not a go, however it begins ("ja, men
    ret opgave 3 først" would otherwise have started the plan they just asked to change).

    Then it read "Start ikke noget endnu" — "don't start anything yet" — as a go. Danish negates
    AFTER the verb, the first word "start" is itself a yes, and the prefix check returned before any
    refusal word was looked at; the refusal check only guarded the short-answer path below it. Now
    anything that holds the go back (`_HOLD`: a refusal, a deferral, a restriction, a hedge), a
    request for the plan only, or a question overrides EVERY acceptance path. When the answer is
    unclear it does not start: the person can always say "start", and a multi-day build on a plan
    they said to hold cannot be taken back.
    """
    if answer is None:
        return True
    text = str(answer).strip().lower().replace("\u2019", "'").replace("\u2018", "'")
    if not text:
        return False
    if any(w in text for w in _CHANGE):
        return False
    if text.rstrip(" !.").endswith(("?", "？")):
        return False                    # a question is not an answer; "Start?" asks, it does not say
    if text.rstrip("!.,") in _YES:
        return True
    if _ONLY_PLAN.search(text):
        return False
    for idiom in _AFFIRMING_IDIOMS:
        text = text.replace(idiom, " ")
    words = [w.strip("!.,:;()\"'—–-") for w in text.split()]
    words = [w for w in words if w]
    if not words or any(w in _HOLD or any(c.isdigit() for c in w) for w in words):
        return False
    if words[0] in _YES or " ".join(words[:2]) in _YES or " ".join(words[:3]) in _YES:
        return True
    # A short answer that contains an affirmative — "det må du gerne", "yes please".
    return len(words) <= 6 and any(w in _YES for w in words)


#: The keys a check must carry to be runnable. Anything else the model returns is not a check —
#: it is a string a local model thought looked like one, and the executor would try to run it.
_CHECK_KINDS = {"command": "command", "file_exists": "path", "file_contains": "path",
                "http_ok": "url"}


def checks_for_child(child: dict, parent) -> list[dict]:
    """What a split child is judged by.

    A task that was split is still a task. On a real run the four children of a split carried NO
    checks at all — only prose for a model to read — while every original task carried
    `npm run build`. That is the difference between a developer saying "done" and a developer
    showing you a green build, and it is caught LATE: the parent's own check only runs once every
    child is finished, so a child that broke the build is found four tasks after the one that broke
    it.

    The child's own check wins when it brought a usable one. Otherwise it inherits the parent's —
    a floor, not a ceiling. Inheriting can be strict: a child that leaves an import for a sibling
    to satisfy will fail a build check and block. That is the trade, taken deliberately — a block
    is visible and recoverable, and being told "done" on prose is neither.
    """
    own = child.get("checks")
    good = []
    if isinstance(own, list):
        for c in own:
            if not isinstance(c, dict):
                continue
            key = _CHECK_KINDS.get(str(c.get("type", "")))
            if key and str(c.get(key, "")).strip():
                good.append(c)
    return good or list(getattr(parent, "checks", None) or [])


def should_flush_now(event_type: str, *, shot_seen: bool) -> bool:
    """Whether this event is worth writing to disk before the task ends.

    A task's events are written at its boundary, and a task can run two hours — so a screenshot
    taken in the middle lives only in the browser: refresh and it is gone, and the gallery said 22
    when there were 25. Evidence taken mid-task is exactly what you want when something is going
    wrong, so a step that carried an image is written at once.

    AFTER the result, never at the screenshot itself: `_persist` holds the image in a local and
    attaches it to the NEXT tool result, so a flush between the two ends one call holding it and
    starts the next without it — the image would be dropped entirely. Proved in
    test_a_screenshot_survives_a_refresh.py rather than trusted.

    Ordinary steps still wait for the boundary. Writing every one is a different decision with its
    own cost over a six-day run, and this is not that decision.

    A SUB-AGENT finishing is written at once too. Its thread is the only place its steps and its
    report can be read, and the boundary it used to wait for comes after the task's verification: a
    real session wrote threads 18 to 64 minutes after their sub-agent had finished, so opening one
    after a reload in that window showed nothing — and a process that died there lost them. One
    write per sub-agent, not per step.
    """
    if event_type == "delegation_complete":
        return True
    return event_type == "tool_call_result" and shot_seen


def stamp_time(when: float) -> str:
    """A wall-clock float as the exact shape the database and the UI already agree on.

    `datetime('now')` writes UTC "YYYY-MM-DD HH:MM:SS", and the client parses it as UTC
    (dbTimeMs appends a Z). Anything else here would be a second clock.
    """
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(when))


def plan_start_needs_asking(*, run_mode: str, approved: bool, force_skill: str = "") -> bool:
    """Should a freshly written task tree be OFFERED rather than started?

    Exactly one transition. A run that writes a tree mid-conversation used to enqueue its own
    execution — "🧭 Plan written — running it now" — which is the single place a multi-day build
    begins with nobody having said go.

    Everything else is left alone, on purpose. Pressing "Run plan" already works and runs to
    completion, and the guided project-build path IS the human walking through scope, components and
    the tree. Gating those would contradict the rule this serves: scoping is a conversation, and
    once it is approved, it decides for itself."""
    if run_mode == "execute_plan":
        return False                       # already running an approved plan
    if force_skill == "project-build":
        return False                       # the guided path; the phase button was the approval
    return not approved


#: How many times the engine adds a task to make a failed milestone hold before it stops and hands
#: the milestone to the person. Each round is a full task plus a verification, so this is a bound on
#: autonomy, not a cap on tool calls.
MILESTONE_FIX_ROUNDS = 2


def _a_second_before(when: str | None) -> str:
    """A date for `git rev-list --before`, one second before `when` ("YYYY-MM-DD HH:MM:SS", UTC) or
    before now. `--before` includes commits made in that very second, and a task's own first commit
    can land in the second its baseline was taken: counted as already there, it would close on it."""
    from datetime import datetime, timedelta, timezone
    try:
        t = (datetime.strptime(when, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc) if when
             else datetime.now(timezone.utc))
    except ValueError:
        t = datetime.now(timezone.utc)
    return (t - timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S +0000")


def _plan_end_status(summary: dict) -> str:
    """What a finished plan run should call itself.

    `paused` earned its own status because the alternatives lie — "blocked" says it got stuck,
    "queued" says it is about to run, and it is neither. A halt is the same shape: the coordinator
    stopped the line on purpose, and reporting that as "Plan partially completed — Blocked tasks"
    tells you the plan broke when in fact it was stopped for you."""
    if summary.get("paused"):
        return "paused"
    if summary.get("halted"):
        # Before "complete": a walk the coordinator halted can now finish the task it was on — a
        # rescue closes the last one — and a run nobody let finish is not a finished plan. Read as
        # done, it skipped the sweep that judges the milestones and said the work was over.
        return "halted"
    if summary.get("complete"):
        return "done"
    if summary.get("stopped"):
        return "stopped"          # you stopped it: not stuck, and nothing is asked of you
    return "blocked"


def _brief_in_force(work_dir, stored: str) -> str:
    """The brief a run is actually built against: the project's BRIEF.md when it holds something,
    else the stored copy. Never raises — a goal is not worth a crash."""
    try:
        from glyph.knowledge.brief import read_brief
        return read_brief(work_dir, stored)
    except Exception:
        return stored


def record_leaf_result(store, slug: str, node, result: str) -> None:
    """Store a finished leaf's answer on its node, for the next task's orientation brief.

    Takes NO ownership argument, deliberately. This used to live below
    ``if not _baseline.get("owned"): return`` — the guard that stops Glyph committing to a
    repository it did not create — so on every pre-existing repo no task ever recorded an answer and
    the brief was a list of bare titles. Committing is what ownership gates. Remembering what a task
    produced is not: the next task needs it either way.

    Writes through a FRESH read. The caller's ``node`` was loaded before the leaf ran, so writing it
    back whole reverts everything the leaf changed about its own record — this project shipped that
    once already, as a container marked done over todo children."""
    from glyph.knowledge.blueprint import truncate_result
    text = " ".join((result or "").split())
    summary = truncate_result(result or "")
    node.result, node.result_chars = summary, len(text)   # keep the caller's copy in step
    fresh = store.get_node(slug, node.id)
    if fresh is None:                                     # node deleted mid-run — nothing to preserve
        store.write_node(slug, node)
        return
    fresh.result, fresh.result_chars = summary, len(text)
    store.write_node(slug, fresh)


def take_revision(store, slug: str, node) -> tuple[str, str]:
    """(instruction, why the attempt before failed) the coordinator left on a task it revised, for
    the run that starts an attempt at it. ("", "") when there is none.

    Taken off the CALLER's copy only — a retry of the same attempt reuses that copy and hears its
    verdict instead. The stored instruction stays until an attempt that heard it is judged
    (`settle_revision`): an attempt that was stopped or abandoned before its verdict leaves it for
    the next run, which would otherwise lose it."""
    note = (getattr(node, "retry_note", "") or "").strip()
    failed = (getattr(node, "retry_failed", "") or "").strip()
    if not note:
        return "", ""
    node.retry_note = node.retry_failed = ""
    return note, failed


def settle_revision(store, slug: str, node) -> None:
    """An attempt was judged: the coordinator's instruction has been heard and answered for, so it
    is said no more — not by a retry of this attempt, nor by a later run. Cleared on the caller's
    copy (a retry reuses it) and on the stored node through a fresh read, so nothing else the record
    holds is written back stale. (A task that is done or cancelled loses it in `set_status`.)"""
    if node is not None:
        node.retry_note = node.retry_failed = ""
    try:
        fresh = store.get_node(slug, node.id) if node is not None else None
        if fresh is not None and (fresh.retry_note or fresh.retry_failed):
            fresh.retry_note = fresh.retry_failed = ""
            store.write_node(slug, fresh)
    except Exception:
        traceback.print_exc()


def _net_landed_paths(recs, net_diff: set[str] | None) -> list[str]:
    """The landed paths this leaf STILL changes relative to its first landing's `pre`.

    Intersecting the leaf's own recorded `rec.paths` with `git diff --name-only <pre>..HEAD` gives
    both guarantees at once: a sibling task's commits between `pre` and `HEAD` are never blamed on
    this leaf, and a boundary-violating file from an earlier failed attempt that a retry reverted
    no longer haunts `_boundary_verdict` forever. When `net_diff` is None (no `pre` or git diff
    unavailable), falls back to the raw union of `rec.paths`."""
    landed: list[str] = []
    for rec in recs or ():
        for p in getattr(rec, "paths", None) or ():
            if p not in landed:
                landed.append(p)
    if net_diff is None:
        return landed
    return [p for p in landed if p in net_diff]


# What a sub-run may not touch. Two names, not four copies of one list: the ONE deliberate
# difference between them used to be invisible inside a 300-character literal repeated verbatim.
#   - nesting (`delegate`) is off everywhere — a sub-agent spawning sub-agents is a separate
#     decision that has not been taken;
#   - the planning/scope surface belongs to the orchestrator alone.
#   - so does the person's requirements interview: a sub-agent or a plan leaf that needs to ask
#     has `clarify`, and must never reach the interview through it (find_tool "ask the person").
SUB_AGENT_DISABLED = frozenset({
    "delegate", "delegation_read", "brief", "plan",
    "scope_set", "scope_skip", "scope_status",
    "task_write", "task_next", "task_status", "task_decompose",
    "component_status", "component_write",
    "ask_area", "req_add", "req_drop", "req_update", "area_settle",
    "scope_confirm", "scope_skip_rest", "ledger_status",
    "ask_user", "update_spec", "confirm_spec", "skip_to_plan", "submit_plan",
    # Operating an app on the person's Mac is the attended top-level run's alone (computer use,
    # decision D6): a sub-agent, plan leaf, verifier, research question or second opinion never has it.
    "computer",
})
# A plan leaf is the one sub-run that may READ an earlier task's stored answer. Its orientation
# brief hands it the id of a summary that was cut (blueprint.orientation_block), so without the
# tool the brief would point at something the run cannot fetch — and the leaf's only alternative
# is to derive the same thing again from the files, which costs more context than the read.
PLAN_LEAF_DISABLED = SUB_AGENT_DISABLED - {"delegation_read"}
# A plan leaf on a branch of its own (parallel C3) works in a worktree, and `preview` works on the
# session's project — it would show the CHECKOUT's app, not the leaf's, and judge work that is not
# in it.
BRANCH_LEAF_DISABLED = PLAN_LEAF_DISABLED | {"preview"}
# The WHOLE toolset of a delegate whose playbook only reads (playbooks.READ_ONLY_PLAYBOOKS:
# research) — an allow-list, so a tool no list names (an MCP server's, a plugin's) is removed too,
# and it fails closed. Reading: `files` (made read-only), code_search, the web (search; the browser,
# which each sub-registry owns for itself and which, read-only, refuses to save a download into the
# project), recall and skills (text it loads), vision (looks at an image).
# find_tool fetches the hidden ones among these; clarify/escalate ask the person, they write
# nothing. No shell and no python — either can write anything — and no preview, which starts the
# app. Being read-only is what lets the loop run several at once.
READ_ONLY_SUB_AGENT_TOOLS = frozenset({
    "files", "code_search", "search", "browser", "recall", "skills", "vision",
    "find_tool", "clarify", "escalate",
})
#: What a read-only run's `files` says when asked to write — plan mode keeps its own words.
READ_ONLY_REFUSAL = "this run only reads — it cannot change files"
#: What a report-only run's `files` says (playbooks.REPORT_ONLY_PLAYBOOKS: review).
REPORT_ONLY_REFUSAL = ("this sub-agent only reviews and reports — it cannot change files. Name "
                       "the change in your report instead.")
#: What a verifier's `files` says (judge_hands.py: on the verify bench a verifier fixed two wrong
#: deliveries itself and approved its own fix).
VERIFIER_REFUSAL = ("a verifier judges the work as it was handed over — it cannot change files. Say "
                    "in your verdict what should change; a scratch script goes under /tmp, through "
                    "the shell.")


def lock_report_only(reg) -> None:
    """Make a registry report-only: `files` refusing writes, the browser saving nothing into the
    project. Its shell and python stay — a reviewer runs the tests — and are watched instead
    (checkout_watch, wired by the delegate's runner). Call it after all wiring."""
    fl = reg.get("files")
    if fl is not None:
        fl.read_only = True
        fl.read_only_reason = REPORT_ONLY_REFUSAL
    bz = reg.get("browser")
    if bz is not None:
        bz.read_only = True


def lock_read_only(reg) -> None:
    """Make a registry read-only in fact: every tool outside READ_ONLY_SUB_AGENT_TOOLS removed (not
    hidden — find_tool cannot fetch it back), `files` refusing writes (and saying why), the browser
    refusing to save a download into the project or to send a project file to a site. For a
    research delegate and for each deep-research researcher — both run several at once. Call it
    after all wiring (`_wire_mcp` included), so nothing registered later slips past it."""
    for name in list(reg.names()):
        if name not in READ_ONLY_SUB_AGENT_TOOLS:
            reg.remove(name)
    fl = reg.get("files")
    if fl is not None:
        fl.read_only = True
        fl.read_only_reason = READ_ONLY_REFUSAL
    bz = reg.get("browser")
    if bz is not None:
        bz.read_only = True

# Tools on demand (docs/harness.md, the tool protocol). A run is SHOWN a small core; everything
# else in its registry is hidden until the run's evidence exposes it or the model asks `find_tool`.
# Measured before this: 46 schemas, ~10,670 tokens, in every prompt of a plain run. One mechanism
# for every model tier — a large model pays for unused schemas in context too.
#
# The kernel is four tools (docs/harness.md law 8 and the tool protocol: read, edit, run, and find a
# tool): `files` reads and edits, `shell` runs, `find_tool` finds the rest, and `clarify` is the one
# the persona cannot do without — a question written as plain text ENDS the task. Every run has this
# one kernel except two that read and judge, with cores of their own: the verifier (VERIFIER_CORE,
# below) and the second opinion (`second_opinion.CORE`: files, code_search, find_tool, preview).
# Plan mode and a plan-task run no longer see `plan_project` unless the session has a tree: they
# write a tree with the task_* tools, and it is one `find_tool` away. What left the top-level core in phase 4, each one `find_tool` away and
# ranked first for its natural queries (tests/backend/test_tools_on_demand.py):
# - `delegate` (302 tokens per turn) and `plan_project` (209) — neither has evidence a plugin could
#   activate on without guessing; a session with a task tree, or in a project-build phase, still
#   sees `plan_project` from its first turn (it is a planning name, below);
# - `remember` (113) — the `memory` plugin, activated by the person's own rule-giving words
#   (plugins/builtin.py has why it is not merely on demand).
# Measured: a plain chat went from 7 schemas (2,438 tokens) to 4 (≈1,812;
# tests/backend/test_prompt_budget.py), and with no plugin declared at all the first prompt is
# ≈1,824 (tests/backend/test_plugins.py, test_with_no_plugin_declared_glyph_is_a_chat_with_four_tools).
KERNEL_CORE = frozenset({"files", "shell", "find_tool", "clarify"})
TOP_LEVEL_CORE = KERNEL_CORE
SUB_AGENT_CORE = KERNEL_CORE   # a delegate or a plan leaf
# A judge reads and LOOKS — and never asks: its verdict is read as written (push_when_asking=False),
# so a question from it has no one to answer it. `clarify` is also absent from its registry
# (VERIFIER_DISABLED), so find_tool cannot fetch it either.
VERIFIER_CORE = (SUB_AGENT_CORE - {"clarify"}) | {"preview", "code_search"}
VERIFIER_DISABLED = frozenset({"image", "video", "clarify"})   # a judge does not make files, and does not ask
# The planning surface — exposed when the run is a project-build phase or the session already has
# a task tree (and under plan mode / plan-task, which exist to write one).
_PLANNING_PREFIXES = ("scope_", "req_", "task_", "component_", "area_")
#: The force_skills whose run WRITES a session's task tree. While one waits or runs, the tree on disk
#: is not the plan yet: `request_plan_run` refuses, and the queue holds at most one per session.
PLAN_WRITING_SKILLS = frozenset({"plan-task", "project-build"})
_PLANNING_NAMES = frozenset({"ask_area", "brief", "set_phase_stops", "plan_run", "ledger_status",
                             "plan_project", "ask_user", "update_spec", "confirm_spec",
                             "skip_to_plan", "submit_plan"})


def planning_tool_names(names) -> list[str]:
    return [n for n in names if n.startswith(_PLANNING_PREFIXES) or n in _PLANNING_NAMES]


def expose_core(reg, core, evidence=()):
    """Show `core` (and `evidence`) of `reg`, hide the rest, and make sure the rest can be asked for.

    Every tier gets the same small core. The large tier used to be shown every tool from the first
    turn, so a tool exposed mid-run would not rewrite a cached prompt from token 0. Measured
    2026-10-14 on GLM-5.3-Flash (docs/experiments/2026-10-lean-harness.md), 3 runs per arm of the
    same review: ten tools finished in 16–20 min on 1.6–2.0M prompt tokens, all fifty in 25–100 min
    on 2.7–53M — and the planning tools it could see were how one run turned "file the findings"
    into a 19-task plan it then executed.

    `find_tool` is added here — once, for every run type — rather than in each registry factory:
    a hidden tool with no way to find it is a tool the run has lost. It is added only when
    something is hidden, so a registry that is all core carries no tool to find nothing with.
    Tolerates a registry without the API (a test double): it is then left exactly as it was."""
    if not hasattr(reg, "restrict_to"):
        return reg
    reg.restrict_to(core)
    if reg.hidden() and reg.get("find_tool") is None:
        from glyph.builtin.tools import FindToolTool
        reg.register(FindToolTool(reg))
    if evidence:
        reg.activate_tools(list(evidence))
    return reg


# Shared depth cap used by both the plan-time sweep (auto_decompose_tree default max_depth)
# and the J-I-T guard (_MAX_JIT_DEPTH) so they can never silently diverge.
_AUTO_DECOMPOSE_MAX_DEPTH = 3
#: How many context splits deep a task may be before it blocks instead of splitting again: the same
#: bound as the plan-time sweep, so neither kind of split can nest a task deeper than the other.
MAX_CONTEXT_SPLIT_DEPTH = _AUTO_DECOMPOSE_MAX_DEPTH


def _godot_dirs_on_disk(work_cwd: str) -> list:
    """The Godot projects in or one folder below the working dir — a task that only MENTIONS Godot
    has none, and must not be refused `open -a Godot` with a remedy (open_editor) that cannot work."""
    from glyph.project_dirs import godot_project_dirs
    return godot_project_dirs(work_cwd or "")


def _run_failed(collected: list) -> str | None:
    """Why the run's OWN last end was a failure, or None when it ended well (or has not ended).

    The run's ends are its top-level `run_finished` / `run_error` — a sub-agent's carry its
    delegation id and are that sub-agent's. The LAST one decides: a nudge run that answered after a
    failed one is a run that answered. A model call that raised ends the loop with a `run_error` and
    no `run_finished` (loop.py), and that used to be followed by `final_status="done"` all the same:
    on 2026-10-02 a run whose model server could not be reached ended `done`, having said nothing."""
    for e in reversed(collected or []):
        t = getattr(e, "type", None)
        if t in ("run_finished", "run_error") and not getattr(e, "delegation_id", None):
            return (getattr(e, "message", "") or "the run failed") if t == "run_error" else None
    return None


def _used_tools(transcript: list[dict]) -> bool:
    """Did this run actually use tools? Gates the post-run reflection tail — which also hosts the
    charter auto-save and the user-test findings filing.

    It must recognise BOTH paradigms. Native tool-callers leave `role: "tool"` messages, but a model
    that writes its calls as text gets its results fed back as plain messages by design (it doesn't
    understand role:tool), so a `role`-only check silently excluded exactly the models that need the
    text-promotion path — their charter could never save itself. The loop writes promoted calls back as
    canonical `<tool_call>` assistant text, so that marker is the structural signal for them."""
    for m in transcript or []:
        if m.get("role") == "tool":
            return True
        if m.get("role") == "assistant" and "<tool_call>" in (m.get("content") or ""):
            return True
    return False


def _set_effort(llm, value: str) -> None:
    """Guarded: call llm.set_effort only if the method exists, so test
    fakes and any non-OllamaClient client are unaffected."""
    fn = getattr(llm, "set_effort", None)
    if callable(fn):
        fn(value or "")


#: How long a run start may wait to learn whether a conversation's chosen model is listed: the
#: per-server read's bound, and an outer bound with headroom over it, so a server that does not
#: answer comes back as its own `reachable=False` row rather than as no listing at all.
CHOSEN_MODEL_CHECK_S = 3.0
CHOSEN_MODEL_CHECK_OUTER_S = 3.5


def _takes_kw(factory, name: str) -> bool:
    try:
        params = inspect.signature(factory).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is p.VAR_KEYWORD for p in params.values())


def _takes_explicit(factory) -> bool:
    return _takes_kw(factory, "explicit")


def _build_client(factory, model, explicit: bool = False, large: bool | None = None):
    """`factory(model)`, telling it the model is the conversation's own choice when it is — so
    single-model mode does not collapse it (server.build_llm) — and the model's tier when the run
    knows it, so strict grammar follows that model. A factory that takes neither (test fakes,
    older callers) is called as before."""
    kw: dict = {}
    if explicit and _takes_explicit(factory):
        kw["explicit"] = True
    if large is not None and _takes_kw(factory, "large"):
        kw["large"] = large
    return factory(model, **kw)


def _effective_effort(llm) -> str:
    """What the client will send — the task/project level the engine just set on it. Ask the
    client rather than re-deriving it here, so the two answers cannot drift. Guarded like _set_effort — a fake without the method reports ""
    (no opinion), which leaves it on the old behaviour."""
    fn = getattr(llm, "effective_effort", None)
    return (fn() or "") if callable(fn) else ""


def _component_scope(work_dir: str, node) -> dict | None:
    """The FilesTool scope for a leaf, or None when the project has no component map / the task is
    unassigned. None is the tri-state 'no scope' that keeps existing projects byte-identical."""
    ids = list(getattr(node, "components", None) or [])
    if not work_dir or not ids:
        return None
    try:
        from glyph.knowledge.components import ComponentStore
        comps = ComponentStore(work_dir).load()
    except Exception:
        return None
    return {"ids": ids, "components": comps} if comps else None


def _component_frame(work_dir: str, node) -> str:
    """The component boundary block for a leaf task, or "" when this project has no component map
    (the no-op path that keeps every pre-existing project behaving exactly as it did). Never raises:
    a broken or hand-edited manifest must degrade to 'unscoped', not kill the run."""
    ids = list(getattr(node, "components", None) or [])
    if not work_dir or not ids:
        return ""
    try:
        from glyph.knowledge.component_block import component_block
        from glyph.knowledge.components import ComponentStore
        return component_block(work_dir, ComponentStore(work_dir).load(), ids)
    except Exception:
        return ""


def auto_approved_dir(command: str, work_dir: str, part_roots: list[str] | None = None) -> str | None:
    """The project root this command is confined to, or None when it is confined to none of them.

    A risky-but-reversible command that only touches the project folder is auto-approved: it is
    undoable from the checkpoint and is usually the task itself. On a multi-repo project that let a
    command through in whichever part the session happened to be standing in, while the SAME
    command in a sibling part of the SAME project prompted — turning work across a seam into a
    stream of dialogs that bought no safety, since a sibling part is a folder the user explicitly
    added to this project and is the project folder by the same definition.

    Returns the root rather than a bool so a caller can say which one. Anything outside every part
    still asks."""
    from glyph.tools.shell import confined_to_workdir
    roots = [r for r in ([work_dir] + list(part_roots or [])) if r]
    seen: set[str] = set()
    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        if confined_to_workdir(command, root):
            return root
    return None


#: What each gate does when nobody is watching the run, and the line that says so out loud.
#:
#: Autopilot exists to work through a board while the user is elsewhere, so a gate that stops to ask
#: has stopped the shift — the prompt sits unanswered, the fix holds its repository's lease, and
#: every later item in that repository is refused as busy. Approving is therefore the default.
#:
#: `files_outside` is the one that stays a no, and it is not squeamishness: approving it unattended
#: is exactly how three fixes for one repository ended up branched, npm-installed and committed
#: inside a sibling, each passing its own gate. Refusing costs the agent one tool error it can work
#: around; approving costs a repository nobody asked it to touch. An unknown gate is refused for the
#: same reason a scanner that did not run reports "cannot tell": a default of yes on something this
#: file has never seen is a guess with no one to catch it.
UNATTENDED_GATES: dict[str, tuple[bool, str]] = {
    "shell": (True, "approved a risky command — no one is watching this run"),
    "python": (True, "approved a risky snippet — no one is watching this run"),
    "github": (True, "approved an outward GitHub action — no one is watching this run"),
    # A merge or a close ENDS something on GitHub. Unattended, only the repository's own ship switch
    # (project delivery 'ship' + repo at 'auto') says yes; that is checked before this answer.
    "github_closing": (False, "refused a merge/close on GitHub — no one is watching this run, and "
                              "this repository's ship switch (delivery 'ship' + repo at 'auto') is off"),
    "files_outside": (False, "refused a write outside this repository — no one is watching, and an "
                             "unattended run must not change a repository its task is not about"),
    "mcp": (False, "refused an untrusted MCP tool call — no one is watching to vouch for it"),
    # Computer use is never unattended (the person's decision): nobody is there to see which app
    # is being operated, and the per-app card has no one to answer it.
    "computer": (False, "refused to operate an app on the person's Mac — no one is watching this run"),
    # The shell/python door around computer use (acceptance run 1): a command that drives apps on
    # the screen acts as the person, on their screen. Nobody watching → no.
    "gui": (False, "refused a command that drives apps on the screen — no one is watching this run"),
}


def unattended_decision(gate: str) -> tuple[bool, str]:
    """`(allow, what to tell the user)` for one gate in a run nobody is watching."""
    return UNATTENDED_GATES.get(gate, (False, f"refused '{gate}' — no one is watching this run, and "
                                              "this gate has no unattended answer"))


def answer_unattended(emit, gate: str, what: str) -> bool:
    """Answer one gate for a run nobody is watching — and SAY SO in the run's own timeline.

    A prompt is never emitted on this path: the card would offer buttons for a decision already
    made, and read as "this run is waiting" when it is not. The Notice is the record instead, so a
    shift that approved something can be read back afterwards."""
    allow, said = unattended_decision(gate)
    emit(ev.Notice(message=f"{'⚙' if allow else '⛔'} {said}: {what[:200]}"))
    return allow


def branch_worktree_note(path: str, branch: str) -> str:
    """What a writing sub-agent of a concurrent turn is told about where it stands. Its worktree is
    fresh: the checkout's tracked files and its small ignored files (.env), never its ignored
    DIRECTORIES — linked in, git committed them and a landing replaced the person's own; and a
    linked virtualenv ran the checkout's code, so a branch's tests proved nothing about the branch."""
    return (f"You work in a fresh git worktree at {path}, on the branch {branch}, made from the "
            "checkout's last commit so other sub-agents can work beside you. It does NOT have the "
            "checkout's ignored directories — no node_modules, no virtualenv, no build output, no "
            "local data; small ignored files such as .env were copied. Before you run anything that "
            "needs dependencies (tests, a build, the app), install them HERE, in this worktree "
            "(for example `npm install`, `python -m venv .venv && .venv/bin/pip install -e .`), and "
            "run them from here. Never use or change the original checkout. When you finish, your "
            "work is committed on your branch and landed for you.")


def copy_worktree_note(root: str, branch: str) -> str:
    """`branch_worktree_note` for a plan leaf's copy of a project made of several repositories:
    one worktree of each, laid out as in the project, under `root`."""
    return (f"You work in a fresh copy of the project at {root}: a git worktree of each of its "
            f"repositories, laid out as in the project, each on the branch {branch}, made from "
            "that repository's last commit so other sub-agents can work beside you. It does NOT "
            "have the checkouts' ignored directories — no node_modules, no virtualenv, no build "
            "output, no local data; small ignored files such as .env were copied. Before you run "
            "anything that needs dependencies (tests, a build, the app), install them HERE, in "
            "this copy (for example `npm install`, `python -m venv .venv && .venv/bin/pip install "
            "-e .`), and run them from here. Never use or change the original checkouts. When you "
            "finish, your work is committed on your branch in each repository you changed and "
            "landed for you.")


def build_workdir_note(work_dir: str, parts: list[tuple[str, str]] | None = None) -> str:
    """The working-dir boundary note — appended to the main role AND every delegated
    sub-agent's extra system, since the sub-agents are exactly the ones that wandered out of
    the folder. Explicitly overrides any stale project path a previous, unrelated build may
    have left behind in remembered facts (durable memory is scoped by project_id only, not by
    working_dir, so a project reused for a new folder can otherwise bleed an old path in)."""
    roots = [(str(n), str(r)) for n, r in (parts or []) if str(r or "")]
    if len(roots) > 1:
        # A project made of several repositories. The boundary is not relaxed — it is the SET of
        # this solution's own roots instead of one of them. The single-folder note below tells the
        # agent it must NEVER read other directories, which exists because delegated sub-agents
        # went hunting for "the project" elsewhere on the machine. Applied to a multi-repo project
        # it forbids exactly the work the project is for: on a real four-repo solution the API's
        # routes and the render node calling them are different parts, so every change across a
        # seam was off limits.
        listed = "\n".join(f"  - {n}: {r}" for n, r in roots)
        return (f"\n\nThis project is ONE solution made of {len(roots)} repositories:\n{listed}\n"
                f"You are standing in {work_dir}. Shell commands run there by default and relative "
                "file paths resolve from there, so name another repository by its absolute path "
                "above when you need it.\n"
                "All of these are the project and you may read and change any of them — a change "
                "that spans two of them (an endpoint and its caller, an event and its listener) is "
                "ordinary here, and doing only one side leaves the solution broken. Together they "
                "are still a HARD boundary: everything the task is about lives in these "
                "directories (and possibly on a server via ssh). NEVER go exploring the rest of "
                "the machine to find 'the project' — do NOT run `find /`, do NOT list processes "
                "(`ps`) to look for an app, and never read unrelated directories. If something you "
                "expect is missing, look more carefully in these roots or ask the user. If any "
                "remembered fact below mentions a different project path, IGNORE it — these roots "
                "are the correct ones.")
    return (f"\n\nWorking directory for this session: {work_dir}\n"
            "THIS is the project. It is your ONLY local working directory, and it is a HARD "
            "boundary: EVERYTHING the task is about lives HERE (and possibly on a server via ssh). "
            "NEVER go exploring the rest of the machine to find 'the project' — do NOT run "
            "`find /`, do NOT list processes (`ps`) to look for an app, and NEVER read "
            "other directories/projects. If something you expect is missing (e.g. a specific script), "
            "look more carefully HERE or ask the user — NEVER assume the project is somewhere "
            "else just because this directory doesn't look as you expected. "
            "Shell commands run here by default, and relative file paths are resolved from here. "
            "When the user refers vaguely to 'this', 'the project', 'the code', 'the folder', etc., "
            "they mean THIS directory. If any remembered fact below mentions a different project "
            "path or location, IGNORE it — this working directory is the only correct one; "
            "remembered paths can be stale from a previous, unrelated build.")


def _describe_exc(exc: BaseException) -> str:
    """A human-readable reason for the inbox. Some exceptions stringify to "" (notably
    asyncio.TimeoutError) — left raw that produces a blank "Run failed" with no clue why,
    which is exactly how a stalled deep-research run looked. Fall back to a typed message."""
    msg = str(exc).strip()
    if msg:
        return msg[:500]
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "Timeout — the model did not respond in time (try again)."
    return f"{type(exc).__name__} (no details)"


def _second_opinion_failure(exc: BaseException) -> str:
    """Why a second opinion did not run, for its one note."""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        from glyph.agent import second_opinion as _so
        return f"it took longer than {_so.SECOND_OPINION_TIMEOUT_S:g} seconds"
    if isinstance(exc, asyncio.CancelledError):
        return "the run was stopped"
    return _describe_exc(exc)


# (The orchestrator directive — break larger work into delegated sub-agents — lives in the
# `delegate` tool's description now, so it arrives exactly when the tool does.)

#: The deep-research run's own contributor. It reaches the decomposer and every research
#: sub-question through the run's context block (see `deep_research` below).
DEEP_RESEARCH_NOTE = ("Deep research mode: pull from multiple independent sources, be thorough, and "
                      "always include source URLs alongside your findings.")


@dataclass
class WorkItem:
    #: A Stop was pressed during this run. `_run` clears the session's stop flag before the run tail,
    #: so the tail (and the phone push) reads it here.
    stop_pressed = False
    #: Why a `done` still needs the person (`_run_ended`'s reason): "plan_review" when a project
    #: build left a plan the review accepted, waiting for Run the plan; "stuck" when this attempt
    #: tripped the planner's attempt cap. The session reads `done`, so only this tells the push.
    end_reason = ""
    #: This run queued the next phase of a project build itself (`_continue_to_next_phase`): its
    #: `done` is not the end of anything the person waits for, so it pushes nothing — the last run
    #: of the chain does.
    moved_on = False
    session_id: str
    project_id: str
    text: str
    think: bool = True
    deep_research: bool = False
    depth: str = "grundig"
    employee_id: str | None = None
    area_id: str | None = None  # legacy column kept for queue persistence; areas feature removed
    verify: bool = True  # run the independent verification gate before surfacing (per-task override)
    force_skill: str | None = None  # slug of a skill the user chose via /skill — injected in _run
    run_mode: str = "normal"  # execution mode (e.g. 'normal', 'execute_plan'); _run does NOT branch yet (Phase A2)
    attachments: list[str] = field(default_factory=list)  # ephemeral message-attachment handles (see documents/attachments.py)
    reasoning_effort: str = ""  # per-task thinking depth ("" = inherit from project/role/global)
    # When it was asked for, on the engine's own clock: a Stop pressed after this is part of what was
    # stopped, even if the worker had already taken the item. In memory only.
    queued_seq: int = 0
    # Its outcome has been written (`_finish_run`, or the worker's crash path). The worker still holds
    # it for the tail — a Run plan pressed then is a new run, not a duplicate of this one.
    finished: bool = False
    # `_run` has begun — until then the worker may still be waiting on the git lock with it.
    started: bool = False


#: Runs whose deliverable is a FINDING, not a change. Their final reply is the artefact a finalizer
#: parses (improve/finalize.py), so pushing one to stop asking and "do it now" would replace the
#: verdict with a report about acting instead — and these runs have their files tool set read-only,
#: so the push could only ever make them ask again.
_REPORT_ONLY_KINDS = ("review", "explore", "findings", "investigate", "test_pr", "hunt", "setup")
#: Kinds that write but run unattended for the issue desk: stopping to ask a person is never the
#: design there either — nobody is watching, and the desk ends the run on its report.
_NEVER_ASKS_KINDS = ("fix",)


def pushes_when_asking(*, plan_mode: bool, plan_task: bool, kind: str) -> bool:
    """Whether a reply that ends by asking permission should be pushed back on rather than end the
    run. False wherever stopping to be asked is the design: PLAN MODE and a plan task are told to
    write the plan and stop, and a report-only run is judged on what it says, not on what it did."""
    return not (plan_mode or plan_task or kind in _REPORT_ONLY_KINDS or kind in _NEVER_ASKS_KINDS)


#: Which delegation the code running right now belongs to — per asyncio task. See DelegationSlot.
_CURRENT_DELEGATION: contextvars.ContextVar[tuple] = contextvars.ContextVar(
    "glyph_current_delegation", default=(None, None, None))


class DelegationSlot:
    """`current_delegation` — the mark emit stamps a sub-agent's events with — held PER TASK.

    It was one dict per run: a runner wrote its id in, emit read it, the runner cleared it. That
    holds while one sub-agent runs at a time. Several read-only delegates of one turn now run at
    once (loop.py), each in its own asyncio task, and a single slot then stamps every one of them
    with whichever id was written last — and the orchestrator's own step results, emitted between,
    with a sub-agent's. A ContextVar is per task: a runner's write is seen by its own task and the
    tasks it spawns, never by a sibling or the parent. Run in the parent's own task (a single
    delegate, a plan leaf, a judge) it behaves exactly as the dict did.

    Same `slot["id"]` / `slot["actor"]` read and write as the dict, so no caller changes. One
    module-level ContextVar holds `(owner, id, actor)`; a slot reads only values it wrote itself,
    so two runs' slots (and a slot from an earlier run left in a long-lived context) never mix."""

    _KEYS = ("id", "actor")

    def __getitem__(self, key: str):
        owner, did, actor = _CURRENT_DELEGATION.get()
        if key not in self._KEYS:
            raise KeyError(key)
        if owner is not self:
            return None
        return did if key == "id" else actor

    def __setitem__(self, key: str, value) -> None:
        if key not in self._KEYS:
            raise KeyError(key)
        owner, did, actor = _CURRENT_DELEGATION.get()
        if owner is not self:
            did = actor = None
        if key == "id":
            did = value
        else:
            actor = value
        _CURRENT_DELEGATION.set((self, did, actor))


def delegation_outcome(captured: list[str], errored: list[str]) -> tuple[str, str]:
    """What a sub-agent's single line in the conversation is allowed to say it did.

    `ok = not errored` called everything that did not raise a success. A run the user STOPPED writes
    the stop sentinel and raises nothing; a run that hit its context budget writes the SPLIT
    sentinel and raises nothing. Both were recorded `done` — 28 such rows exist on a real database,
    rendering the same tick as work that finished.

    That was survivable while the conversation carried the whole transcript, because the sentinel
    line was there to read. It is behind a click now, so the tick IS the claim, and the claim has to
    be true. Three outcomes, because there are three: it finished, it failed, or it stopped.
    """
    from glyph import config as _c
    result = captured[-1] if captured else (errored[-1] if errored else "")
    if errored:
        return "error", result
    text = (result or "").strip()
    if not text:
        return "stopped", result           # it said nothing; nobody can call that finished
    if text.startswith(_c.STUCK_SENTINEL):
        return "error", result             # it gave up having got nowhere
    if text.startswith(_c.SPLIT_SENTINEL) or text.startswith("⏹"):
        return "stopped", result           # out of context, or you stopped it
    return "done", result


def verification_outcome(text: str) -> tuple[str, bool]:
    """(status, approved) for a verification run.

    parse_verdict is deliberately fail-safe: anything that is not a clear APPROVED (or the retired
    GODKENDT spelling) reads as not approved, so unchecked work is never surfaced as done. That is
    right for the GATE and wrong for the LINE: a verification you stopped is not a verdict of
    REJECTED against your own work.
    """
    from glyph.agent.verification import parse_verdict
    t = (text or "").strip()
    approved, _ = parse_verdict(t)
    if approved:
        return "done", True
    if not t or t.startswith("⏹"):
        return "stopped", False
    return "error", False


# A kind='review' run judges a change someone else already made. A reviewer that can edit stops
# being a reviewer and becomes a second implementer, and the independence that makes the review
# worth running is gone. So it gets read access and nothing else. Reading is `files` (read/list) +
# `code_search`; the diff itself is handed to it in the directive, so it never needs git. `search`
# is deliberately NOT blocked.
#
# A kind='explore' run investigates a proposal BEFORE anyone commits to fixing it — same
# reasoning, same set: an investigator that can edit stops investigating and starts improvising a
# fix nobody asked for yet, and `propose_improvements` staying blocked means the sharpened target
# it produces reaches the proposal only through the deterministic `finalize_explore` write, not
# through the model minting proposals of its own mid-run.
#
# Module-level (not a local of `_run`): a test can import any of these directly, and
# `_run_kind_blocked_tools` (below) — the ONE place that decides which extra tools a run's KIND
# blocks — needs all of them, so `facts_and_registry` can ask it the same question `_run` does for
# a session outside a run (glyph.plugins' listing; docs/harness.md's plan-mode/browser probe case).
REVIEW_BLOCKED = {"shell", "python", "delegate", "delegation_read", "github", "godot",
                  "browser", "image", "video", "checklist", "task_write",
                  "task_decompose", "task_next", "task_status", "scope_set", "scope_skip",
                  "scope_status", "component_write", "learn", "remember", "brief",
                  "mcp_call", "mcp_search", "propose_improvements",
                  # a product check drives a browser, writes findings or starts a session: a
                  # review/explore/findings run judges; it does not run the product checks
                  "product_check",
                  # The interview and its ledger are mid-planning state, same reasoning as
                  # the scope_* block above: a review/explore run judges finished work and
                  # has no business asking new questions or writing requirements.
                  "ask_area", "req_add", "req_update", "req_drop", "area_settle",
                  "ledger_status", "scope_confirm", "scope_skip_rest",
                  "ask_user", "update_spec", "confirm_spec", "skip_to_plan", "submit_plan",
                  # Driving the whole planning flow by talking (Task 9): a review/explore
                  # run judges or investigates finished work and has no business starting a
                  # plan, running one, or switching off its phase stops.
                  "plan_project", "plan_run", "set_phase_stops",
                  # A rhythm is the person's standing instruction; a review/explore run has no
                  # business setting or removing one. Nor filing ideas: that is an ideas run's job
                  # (IDEAS_BLOCKED below lets it through for that kind alone).
                  "set_rhythm", "file_ideas",
                  # Same reasoning, for plan_from_here and file_findings (Task 3): a review/explore
                  # run must not turn its own conversation into a task tree or file its own
                  # findings as board items — that is FINDINGS_BLOCKED's job below, on
                  # purpose only for a kind='findings' run.
                  "plan_from_here", "file_findings",
                  # Task 8, same reasoning again: a review/explore run judges finished work and
                  # has no business keeping browser steps that belong to the conversation driving
                  # the browser right now — "browser" is already blocked above, so a review run
                  # could not have driven it to keep in the first place.
                  "keep_journey"}
# EXPLORE_BLOCKED: an investigation MAY execute (unlike a review) — the read-only set minus the
# block on running things. See the long comment above `_review_is` in `_run` for why.
EXPLORE_BLOCKED = REVIEW_BLOCKED - {"shell", "python"}
# INVESTIGATE_BLOCKED: an issue-desk investigation (github/desk.py) reads, uses the app in a browser
# confined to it, and works in its own copy with the shell and python like a person would — install,
# run, start, make test data (30/11: the person wants the desk to have full access to fix bugs; only
# issues and comments from people who may write to the repository reach it, and they can push code
# anyway). Still never the project's Dev env (`preview`/`whole_system` start the person's checkout),
# never computer use, never GitHub, delegation or memory writes: code posts, commits and merges.
INVESTIGATE_BLOCKED = (REVIEW_BLOCKED - {"browser", "shell", "python"}) | {"preview", "whole_system", "computer"}
# FIX_BLOCKED: an issue-desk fix (github/desk_fix.py) is the same set, and its `files` write, confined
# to the run's own copy (agent/desk_kinds.py). Code commits, proves and merges. With a shell the run
# can read whatever the person's user can — the GitHub App's key file too; that is the trade the
# person chose (30/11), and the push still goes only to the repository's own origin (FixStage.push).
FIX_BLOCKED = INVESTIGATE_BLOCKED
# TEST_PR_BLOCKED: the issue desk's Tester — its files are read-only; it may run what it needs to
# judge a fix, the same as an investigation.
TEST_PR_BLOCKED = INVESTIGATE_BLOCKED
# SETUP_BLOCKED: the desk's setup run (github/desk_setup.py) — the same shell, in its own copy, with what
# would change the machine refused (agent/desk_kinds.wire_setup).
SETUP_BLOCKED = INVESTIGATE_BLOCKED
# HUNT_BLOCKED: Glyph's own bug hunt on beta (github/desk_hunt.py) — report-only, no shell: it looks
# at a shared environment, and nobody asked for it.
HUNT_BLOCKED = (REVIEW_BLOCKED - {"browser"}) | {"preview", "whole_system", "computer"}
# FINDINGS_BLOCKED: a kind='findings' run reads and files — the review set minus the block on
# `propose_improvements`, which is the entire point of the run.
FINDINGS_BLOCKED = REVIEW_BLOCKED - {"propose_improvements"}
# IDEAS_BLOCKED: a kind='ideas' run (business/ideas.py, on the person's rhythm) reads the business
# picture, searches, and files ideas — the review set minus `file_ideas`, which is the entire point
# of the run. No browser: an unattended run ingesting untrusted search results must not be able to
# click, type or sign in anywhere, and a page it read could never be an idea's source anyway (only
# what this run's SEARCH returned can be — tools/file_ideas.py). No `preview` either: it starts the
# project's dev servers. Nothing it can reach writes, runs or acts (final review I1).
IDEAS_BLOCKED = (REVIEW_BLOCKED - {"file_ideas"}) | {"preview", "product_check"}
# SURVEY_BLOCKED: a kind='survey' run (business/survey.py, on the person's rhythm) runs the product
# checks, reviews the areas the person named and files findings — the review set minus the two it
# needs: `propose_improvements` (its findings), `browser` (to look at what a check points to) and
# `product_check` (the checks themselves). Nothing it reaches writes code.
SURVEY_BLOCKED = REVIEW_BLOCKED - {"propose_improvements", "browser", "product_check"}
#: Legacy multi-phase planning tools superseded by the single Living Plan `plan` tool.
#: Blocked in Plan mode so the model only ever sees `plan` (never 20 overlapping legacy tools).
LEGACY_PLAN_TOOLS = frozenset({
    "scope_set", "scope_skip", "scope_status",
    "task_write", "task_next", "task_status", "task_decompose",
    "component_status", "component_write",
    "ask_area", "req_add", "req_drop", "req_update", "area_settle",
    "scope_confirm", "scope_skip_rest", "ledger_status",
    "plan_project", "plan_run", "set_phase_stops", "plan_from_here",
})
# PLAN MODE: active only for normal chat runs. `preview` starts the project's dev environment — a
# side effect a run that may not act has no business causing.
PLAN_MODE_BLOCKED = {"shell", "python", "browser", "delegate", "preview", "image", "video",
                     # starting every repository for a test is acting, like `preview`
                     "whole_system",
                     # a product check drives a browser, writes findings, or starts a session
                     "product_check"} | LEGACY_PLAN_TOOLS
# A 'plan-task' run must PLAN, not start doing the work — block the mutating tools and (separately,
# in `_run`) make `files` read-only, so writing the task tree is the only productive move.
PLAN_TASK_BLOCKED = {"shell", "python", "delegate"}
# A kind='github' dispatched run is a FOCUSED task; the interactive planning tools were a foot-gun.
GITHUB_BLOCKED = {"checklist"}
# A kind='diagnose' run works out what a repository IS and records it — everything ordinary EXCEPT
# the six builtins that write Glyph's own structured artifacts into the session working directory,
# which for this kind alone IS the user's checkout. See the long comment above `_diagnose_is` in
# `_run` for the full reasoning.
DIAGNOSE_BLOCKED = {"task_write", "task_decompose", "task_next", "task_status",
                    "component_write", "component_status"}


#: The session kinds that may operate an app on the person's Mac (computer use, decision D6): a
#: plain conversation, and "" for rows written before kinds existed.
COMPUTER_KINDS = frozenset({"normal", ""})


def _run_kind_blocked_tools(session, *, plan_mode: bool = False, is_plan_task: bool = False) -> frozenset[str]:
    """The extra tools a run's KIND — not its plugins — blocks: PLAN MODE, a plan-task run, and a
    session kind that works read-only or narrowly (github/review/explore/findings/diagnose). What
    a run IS is not a plugin (contract.py's docstring), so this stays here rather than becoming one
    — but it is still evidence a listing OUTSIDE a run needs: `facts_and_registry` calls this same
    function so a session in plan mode does not list `browser` as one `find_tool` away when a real
    run of it would refuse the call. `is_plan_task` is a live run's own question (does THIS request
    ask for a task tree, not the work) — a listing outside a run leaves it False."""
    from glyph.improve.diagnose import DIAGNOSE_KIND
    kind = (session or {}).get("kind") or ""
    blocked: set[str] = set()
    if plan_mode:
        blocked |= PLAN_MODE_BLOCKED
    elif is_plan_task:
        blocked |= PLAN_TASK_BLOCKED
    if kind == "github":
        blocked |= GITHUB_BLOCKED
    if kind == "review":
        blocked |= REVIEW_BLOCKED
    if kind == "explore":
        blocked |= EXPLORE_BLOCKED
    if kind == "investigate":
        blocked |= INVESTIGATE_BLOCKED
    if kind == "fix":
        blocked |= FIX_BLOCKED
    if kind == "test_pr":
        blocked |= TEST_PR_BLOCKED
    if kind == "setup":
        blocked |= SETUP_BLOCKED
    if kind == "hunt":
        blocked |= HUNT_BLOCKED
    if kind == "findings":
        blocked |= FINDINGS_BLOCKED
    if kind == "survey":
        blocked |= SURVEY_BLOCKED
    if kind == "ideas":
        blocked |= IDEAS_BLOCKED
    else:
        # file_ideas verifies a URL only against what THIS ideas run's searches returned (its
        # per-run seen_sources); in any other run it could verify nothing, so it is absent rather
        # than one more name every plain chat pays for (phase 5 final review M8).
        blocked.add("file_ideas")
    if kind == DIAGNOSE_KIND:
        blocked |= DIAGNOSE_BLOCKED
    # Computer use (decision D6): only a plain conversation a person is in. Every other kind —
    # a plain cron, ideas, survey, check, github, review, explore … — and any session marked
    # unattended (autopilot's fix and build runs) never operates an app on the person's Mac. The
    # tool re-checks both when it is called; this keeps it out of the registry to begin with.
    if kind not in COMPUTER_KINDS or (session or {}).get("unattended"):
        blocked.add("computer")
    return frozenset(blocked)

# The second opinion on a plan (docs/harness.md, law 10) reads and answers — it must not change
# what it reviews, start work, or ask anyone. The review runs' denial, a sub-agent's and a judge's,
# and the inbox. Absent from its registry, not hidden: find_tool cannot fetch them back. A tool no
# list here names (an MCP server's) is removed too — `second_opinion.READS` is what it keeps.
SECOND_OPINION_DISABLED = (frozenset(REVIEW_BLOCKED) | SUB_AGENT_DISABLED | VERIFIER_DISABLED
                           | {"escalate"})


class Engine:
    def __init__(self, db: Database, llm_factory: Callable, registry_factory: Callable,
                 store_factory: Callable, broadcast: Callable[[dict], None],
                 *, max_steps: int = 25, context_limit: int = 8192,
                 model_resolver: Callable[[dict], tuple] | None = None,
                 approvals=None, approval_required: Callable[[], bool] | None = None,
                 context_resolver: Callable | None = None, prompt_router: Callable | None = None,
                 context_learn: Callable | None = None, context_forget: Callable | None = None,
                 context_recheck: Callable | None = None,
                 reflect_enabled: Callable[[], bool] | None = None, embedder=None,
                 verify_enabled: Callable[[], bool] | None = None,
                 step_limit: Callable[[], int] | None = None,
                 auto_decompose_enabled: Callable[[], bool] | None = None,
                 llm_settings: dict | None = None,
                 ensure_provisioned: Callable | None = None):
        # The LIVE settings dict (model roles etc.), passed in so the engine reads the SAME instance
        # the server mutates. (Do NOT `from glyph.server import LLM_SETTINGS` inside the engine: when the
        # app runs via `python -m glyph.server`, server.py is the `__main__` module and that import pulls
        # a SECOND, never-updated `glyph.server` instance — so the engine would read empty model roles.)
        self._llm_settings = llm_settings if llm_settings is not None else {}
        self.db = db
        #: (session_id, project_id, status) when a TOP-LEVEL run ends "done" or "error" (never
        #: "stopped"): what lets the phone be told. Scheduled, never awaited inline.
        #: (session_id, project_id, status[, reason]) — the reason only when there is one.
        self.on_run_end: Callable[..., Awaitable[None]] | None = None
        self._run_end_tasks: set[asyncio.Task] = set()
        self.llm_factory = llm_factory          # (model_name|None) -> llm client
        self.registry_factory = registry_factory
        self.store_factory = store_factory
        self.broadcast = broadcast
        self.max_steps = max_steps
        self.context_limit = context_limit
        # model -> the REAL context window, learned from a provider's own overflow error.
        # Trusted over detection: the provider may report the architecture ceiling for a
        # model loaded with far less, and being wrong here means never compacting.
        self._ctx_override: dict[str, int] = {}
        #: model -> a window a run OBSERVED to be bigger than the one it was given. Read by
        #: `_limit_for` so sub-runs started after the correction inherit it.
        self._ctx_corrected: dict[str, int] = {}
        # Where a learned ceiling is written and retired. The server owns the live copy (it is
        # what `resolve_context_window` reads), so it hands the engine these two hooks rather than
        # keeping a second cache that goes stale the moment the first one is cleared — which is
        # exactly how an 8192 learned on LM Studio survived the move to a 262144 Ollama load.
        self.context_learn = context_learn
        self.context_forget = context_forget
        self.context_recheck = context_recheck
        # session_row -> (main_model, utility_model); defaults to factory defaults
        self.model_resolver = model_resolver or (lambda session: (None, None))
        self._pending: list[WorkItem] = []
        self._cond = asyncio.Condition()
        self._paused = False              # default running: the queue auto-runs on startup
        # `_open_registries` (every registry the CURRENT run built) is a property backed by a
        # context variable, not an attribute: see `_open_registries` below `__init__`.
        #: Sessions asked to stop after the plan task they are running. Per SESSION, not the queue:
        #: the queue's own pause gates the worker between items, which is no use once a plan run has
        #: started — one `_run` walks all 33 tasks. And it must not be the queue's pause either, or
        #: pausing a plan would stop everything else you might want to start meanwhile. The run
        #: RETURNS when this fires (it never waits), so the worker is free for other sessions.
        self._pause_after_task: set[str] = set()
        #: Sessions where the human has said to start the plan. Spent when they ask for something
        #: new — their own qualification: the yes holds for that plan, but a conversation about
        #: extending or changing something is a new task to be sure of first.
        self._plan_approved: set[str] = set()
        #: What the human said while a plan was running, waiting for the next task boundary.
        self._interject: dict[str, "Interjection"] = {}
        # Which sessions are actually executing a PLAN. Only those have a task boundary that reads
        # the interjection box, so only those may divert a message into it.
        self._plan_sessions: set[str] = set()
        # Which sessions have an ORDINARY run in its agent loop right now — the loop takes their
        # mailbox at every step (`_open_inbox`), so a message may go to it instead of the queue.
        self._chat_sessions: set[str] = set()
        #: blocked-card id -> (session_id, node_id). A card is no longer awaited, so this is how a
        #: decision that arrives minutes or hours later finds the task it belongs to.
        self._blocked_cards: dict[str, tuple[str, str]] = {}
        #: branch-conflict card id -> what answering it needs (session_id, delegation_id, task,
        #: repo, branch, base, files). The worktree is gone by the time anyone answers, so "try
        #: again" lands from these alone. In memory, like `_blocked_cards`: a restart forgets the
        #: card, never the branch.
        self._conflict_cards: dict[str, dict] = {}
        # One lock per REPOSITORY (keyed by its real path). The worker holds the locks of every
        # repository a run may touch for the whole run; every route, delivery and card action that
        # writes to a checkout takes that checkout's lock. A run in one project therefore never
        # waits on git in another — and two projects sharing a repository still serialise on it.
        # (Was one engine-wide `git_lock`: a run anywhere made every checkout busy.)
        self.repo_locks = RepoLocks()
        #: project id -> the item that project's run is executing. Keyed by project because a
        #: project runs one item at a time; several projects may run at once. Read it through
        #: `_running_items()` — nothing may assume there is only one.
        self._running: dict[str, WorkItem] = {}
        #: project id -> that project's worker. Started on demand for a project with queued work
        #: (`_spawn_workers`), gone when it has none left. See `_project_worker`.
        self._workers: dict[str, asyncio.Task] = {}
        self._started = False              # `start()` was called: until then nothing is taken
        self._shutting_down = False        # True only during stop() — distinguishes a clean cancel
        self._stop_sessions: set[str] = set()
        #: Called (sync, best-effort) with the session id when Stop is pressed — after the flag is set,
        #: before pending prompts are denied. Computer use hangs its halt here: Stop must reach a
        #: driver call in flight, which the loop's between-steps check never would.
        self.stop_listeners: list = []
        #: Awaited (best-effort) with the session id first thing in `_end_of_run`, whatever ended the
        #: run. Computer use releases the app it operated here.
        self.end_listeners: list = []
        self.approvals = approvals
        self.approval_required = approval_required
        self.context_resolver = context_resolver  # async (model) -> int
        self.prompt_router = prompt_router  # async (task, emit) -> model_name | None
        self.reflect_enabled = reflect_enabled  # () -> bool; gate post-task self-improvement
        self.embedder = embedder  # injected into propose_improvements and file_ideas per run
        self.verify_enabled = verify_enabled  # () -> bool; gate "verify before done"
        self.auto_decompose_enabled = auto_decompose_enabled  # () -> bool; gate plan-time sweep + J-I-T guard
        # () -> int step cap; <= 0 means "no cap, run until done". Falls back to max_steps.
        self.step_limit = step_limit
        self._bg_tasks: set[asyncio.Task] = set()  # fire-and-forget reflection tasks
        # task -> (session_id, project_id) for the same tasks, so a project reset can find and
        # cancel a project's background writes by project_id (see cancel_project_background) —
        # `_bg_tasks` alone has no way to filter by project.
        self._bg_task_owner: dict[asyncio.Task, tuple[str, str]] = {}
        self._checkpoints: dict = {}  # session_id -> {head, clean, ref, work_dir} for one-click undo
        # session_id -> the shas a landing in this session fast-forwarded onto the checkout: the only
        # commits Undo may take off a branch (see `_undo_refusal`).
        self._landed_commits: dict[str, set[str]] = {}
        self._sudo_pw: dict = {}      # session_id -> {key: pw}: RAM only, session-lifetime (see _password_for)
        self._global_in = 0           # all-time cumulative tokens (persisted), for the "saved" meter
        self._global_out = 0
        self._global_loaded = False
        self.process_manager = None  # set by the server lifespan; wired into shell per run
        #: `async (project_id, kind, *, quote, part, area, surface, unattended) -> dict` — set by the
        #: server lifespan; the `product_check` tool runs through it (phase 6, Task 4).
        self.product_checks = None
        self._auto_approve: set[str] = set()  # session_ids that bypass risky-command prompts
        self._unattended: set[str] = set()    # session_ids with no human behind them (autopilot)
        # The app origins an issue-desk investigation's browser may open (github/desk.py sets them
        # before it enqueues the run); absent = the run's browser opens nothing.
        self._run_origins: dict[str, set[str]] = {}
        # async (project_id) -> None; called near the top of every `_run` so a project that only
        # just became Godot-shaped (`project.godot` created mid-session, e.g. by Glyph's own last
        # turn) gets its Fennara server added to the LIVE MCP manager — not just at the next
        # restart. The server passes `_ensure_provisioned`; None (the default — every test
        # factory and most `Engine(...)` constructions leave this unset) skips it entirely. Do
        # NOT import `glyph.server` here to build a default — see the note on `llm_settings`
        # above for why that import is unsafe from inside the engine.
        self.ensure_provisioned = ensure_provisioned

    @property
    def _open_registries(self) -> list | None:
        """Every registry `_registry_for` builds during the CURRENT run, or None outside one.

        A registry owns its own `BrowserTool` (build_registry constructs one per call), so each one
        that opened a page holds its own Chromium process. `_run` used to close only the main
        registry's, and it builds four more for sub-agents — so every sub-agent that touched the
        browser leaked one for the life of the server process. Observed: three headful Chromiums
        alive after 20 hours. Counted in `_registry_for`, the ONE place registries are made, rather
        than with a `finally` at each call site — five sites is how it became four missed ones.

        Held in a context variable rather than on the engine, because it belongs to a RUN and runs
        of different projects execute at once: as one engine attribute, the second run's
        `_open_registries = []` dropped the first run's list, and whichever run ended first closed
        the other's browsers. `_run` sets it in its own task; the sub-agent tasks it starts copy
        that context, so they append to (and remove from) the same list. One variable per engine,
        made on first use — `Engine.__new__` harnesses never run `__init__`."""
        var = self.__dict__.get("_open_registries_var")
        return var.get() if var is not None else None

    @_open_registries.setter
    def _open_registries(self, value: list | None) -> None:
        var = self.__dict__.get("_open_registries_var")
        if var is None:
            var = self.__dict__["_open_registries_var"] = contextvars.ContextVar(
                f"glyph_open_registries_{id(self):x}", default=None)
        var.set(value)

    def _running_items(self) -> list[WorkItem]:
        """Every item a project's run is executing right now, in the order they started.

        `getattr`: harnesses that build an Engine with `__new__` never set `_running`."""
        return list((getattr(self, "_running", None) or {}).values())

    def _registry_for(self, store, disabled, project_id, *, track: bool = True):
        """Build a registry, passing the project only to a factory that accepts one.

        164 test factories across 15 files are `(store=None, disabled=None)`; inspecting the
        signature keeps every one of them working, and beats a bare `except TypeError`, which
        would also swallow a TypeError raised INSIDE the factory and hand back a registry built
        without the project.

        `track=False` does not add the registry to `_open_registries` — for a registry a live run
        never opened and this Engine therefore has no business closing (`facts_and_registry`'s
        listing case: a session's plugins, priced outside any run)."""
        try:
            takes = "project_id" in inspect.signature(self.registry_factory).parameters
        except (TypeError, ValueError):
            takes = False
        if takes:
            reg = self.registry_factory(store, disabled, project_id=project_id)
        else:
            reg = self.registry_factory(store, disabled)
        # getattr, not `self._open_registries`: many tests build an Engine with `Engine.__new__`,
        # which never runs `__init__`, and a registry helper must not be the thing that breaks them.
        if track:
            open_regs = getattr(self, "_open_registries", None)
            if open_regs is not None:
                open_regs.append(reg)
        return reg

    async def facts_and_registry(self, session_id: str, *, project_id: str = "", task_text: str = "",
                                 session: dict | None = None, store=None,
                                 disabled_tool: frozenset | None = None,
                                 disabled_skill: frozenset | None = None,
                                 engine: str | None = None, backend: str | None = None,
                                 plan_mode: bool | None = None, is_plan_task: bool = False,
                                 early=None, track: bool = True):
        """The (RunFacts, registry) a run of this session composes from before its first turn — the
        ONE construction `_run` uses for a live run and `/api/plugins` (glyph.plugins, outside a
        run) uses to list a session's plugins, so the two cannot disagree about which tools a run
        of this session would actually have. `disabled_tool`/`disabled_skill` are the PROJECT's own
        toggles, before any gating — engine gating (`gate_for_engine`) and the tools a run's KIND
        also blocks (`_run_kind_blocked_tools`: plan mode, a plan-task run, a read-only/narrow
        session kind) are applied here, in that order, on top of them. Before this, a listing built
        its own registry with no run-kind block at all, so a plan-mode session offered `browser` as
        one `find_tool` away though a real run of it would refuse the call.

        Every piece `_run` already has for its own reasons — `session`, `store`, the two un-gated
        toggle sets, `engine`, `backend` — may be passed in to avoid recomputing or re-reading it;
        a caller outside a run (the listing) leaves them out and everything is derived fresh,
        side-effect free: no model call, no provisioning, the same local reads `gather_run_facts`
        already restricts itself to. `track=False` (the listing's case) does not register the
        registry with this engine's live-run close list.

        Plugins whose off means absent (`absent_when_off`, e.g. the release gap in a one-repository
        project) are decided here too, from `early` (`plugins.facts.early_facts`, read here when
        not passed): their on-request tools are left out of the registry, and the same `parts`
        count is handed on to the full facts — so a listing and a run agree that such a tool does
        not exist, not merely that it is hidden. `_run` passes the `early` it already read to gate
        its sub-agents' registries the same way."""
        from glyph.agent.engine_detect import gate_for_engine
        if session is None:
            session = await self.db.get_session(session_id) if session_id else None
        project_id = project_id or (session or {}).get("project_id") or ""
        if store is None:
            store = self.store_factory(project_id)
        if disabled_tool is None or disabled_skill is None:
            _disabled = await self.db.get_disabled(project_id)
            if disabled_tool is None:
                disabled_tool = frozenset(_disabled["tool"])
            if disabled_skill is None:
                disabled_skill = frozenset(_disabled["skill"])
        item = WorkItem(session_id=session_id or "", project_id=project_id, text=task_text)
        if engine is None:
            engine = self._safe_detect_engine(session, item, store)
        if backend is None:
            backend = self._llm_settings.get("godot_backend", "both")
        _gt, _gs = gate_for_engine(engine, backend)
        gated_tool = set(disabled_tool) | _gt
        gated_skill = set(disabled_skill) | _gs
        _plan_mode = bool((session or {}).get("plan_mode")) if plan_mode is None else plan_mode
        gated_tool |= _run_kind_blocked_tools(session, plan_mode=_plan_mode, is_plan_task=is_plan_task)
        if early is None:
            early = await early_facts(self.db, project_id=project_id)
        gated_tool |= plugins.gated_off(early)
        registry = self._registry_for(store, gated_tool, project_id, track=track)
        facts = await gather_run_facts(self.db, store, project_id=project_id, session=session,
                                       settings=self._llm_settings, engine=engine, registry=registry,
                                       disabled_skills=gated_skill, disabled_tools=disabled_tool,
                                       session_id=session_id or "",
                                       parts=early.parts, has_root=early.has_root,
                                       task_text=task_text)
        return facts, registry

    def _next_work_seq(self) -> int:
        self._work_seq = getattr(self, "_work_seq", 0) + 1
        return self._work_seq

    async def recover_branches(self, data_dir: str | None = None) -> list:
        """On boot, before the worker starts: what a crash or a restart left of concurrent writing
        turns (`worktrees.sweep`) — every worktree Glyph left is removed, a branch with no work (or
        whose work is already on the checkout) is deleted, and one that holds work is kept and named
        on its sub-agent's row, where the person reads what became of it. Nothing runs in the
        person's checkout. A landing a crash cut short in the middle of its fast-forward, and not
        settled since (`worktrees.interrupted_landings`), is raised again as its card, under the
        landing's id: what it left, and the commands to settle it by hand — Glyph runs none of
        them. Best-effort: never stops the server."""
        from glyph import config as _cfg
        where = Path(data_dir or _cfg.GLYPH_HOME)
        try:
            kept = await _worktrees.sweep(where)
        except Exception as exc:                          # noqa: BLE001
            print(f"Glyph: worktree sweep skipped ({type(exc).__name__}: {str(exc)[:160]})")
            kept = []
        for k in kept:
            try:
                await self.db.note_kept_branch(k.key, k.branch)
            except Exception:
                pass
        try:
            cut_short = await _worktrees.interrupted_landings(where)
        except Exception as exc:                          # noqa: BLE001
            print(f"Glyph: interrupted landings not read ({type(exc).__name__}: {str(exc)[:160]})")
            cut_short = []
        for intent, out in cut_short:
            meta = intent.get("meta") or {}
            card = {"session_id": meta.get("session_id") or "",
                    "delegation_id": meta.get("delegation_id") or "",
                    "task": meta.get("task") or "", "repo": intent["repo"],
                    "branch": intent["branch"], "base": meta.get("base") or "",
                    "files": list(out.files), "kind": out.kind,
                    "reason": _worktrees.describe_not_landed(out), "onto": out.onto,
                    "commands": list(out.commands), "landing": out.landing}
            self._conflicts()[out.landing] = card
            self._show_card(out.landing, card)
        return kept

    def _show_card(self, card_id: str, card: dict) -> None:
        """Put a branch card on screen, and where a refresh re-serves it."""
        payload = {"type": "branch_conflict", "id": card_id,
                   "session_id": card.get("session_id"),
                   "delegation_id": card.get("delegation_id", ""),
                   "task": card.get("task", ""), "branch": card["branch"],
                   "files": card.get("files", []), "kind": card.get("kind", "conflict"),
                   "reason": card.get("reason", ""), "onto": card.get("onto", ""),
                   "commands": list(card.get("commands") or [])}
        approvals = getattr(self, "approvals", None)
        if approvals is not None and hasattr(approvals, "note_prompt"):
            approvals.note_prompt(payload)
        self.broadcast(payload)

    def withdraw_cards(self, session_id: str, node_id: str, *, forget: bool = True) -> None:
        """A task's decision card is a question only while the task is blocked.

        Taken off every screen and out of what a refresh re-serves when the task is done, answered,
        reset, back in line or split — left standing, a finished plan read "Waiting for your
        decision", and answering it reopened done work. `forget=False` keeps the card's id for the
        task (it was not answered: the plan took the task back itself), so a task that blocks again
        is shown under that id and the inbox is not told twice."""
        cards = getattr(self, "_blocked_cards", None) or {}
        ids = [bid for bid, key in cards.items() if key == (session_id, node_id)]
        if self.approvals is not None and hasattr(self.approvals, "pending"):
            # and whatever is on screen about it: the prompt names its task too
            try:
                ids += [p["id"] for p in self.approvals.pending(session_id)
                        if p.get("type") == "blocked_task" and p.get("task_id") == node_id
                        and p.get("id") and p["id"] not in ids]
            except Exception:
                pass
        for bid in ids:
            if forget:
                cards.pop(bid, None)
            if self.approvals is not None and hasattr(self.approvals, "resolve"):
                try:
                    self.approvals.resolve(bid, None)
                except Exception:
                    pass
            self.broadcast({"type": "blocked_task_resolved", "id": bid, "task_id": node_id,
                            "session_id": session_id})

    def _note_landed(self, session_id: str, out) -> None:
        """Remember the commits a landing in `session_id` fast-forwarded onto the checkout: Undo
        may take those off the branch, and no other commit."""
        if not session_id or not getattr(out, "landed", None):
            return
        landed = getattr(self, "_landed_commits", None)
        if landed is None:
            landed = self._landed_commits = {}
        landed.setdefault(session_id, set()).update(out.landed)

    def _conflicts(self) -> dict[str, dict]:
        cards = getattr(self, "_conflict_cards", None)
        if cards is None:
            cards = self._conflict_cards = {}
        return cards

    def _close_conflict(self, card_id: str, note: str) -> dict:
        """The card is answered: off every screen, and out of what a refresh re-serves."""
        card = self._conflicts().pop(card_id, None) or {}
        if self.approvals is not None and hasattr(self.approvals, "resolve"):
            try:
                self.approvals.resolve(card_id, None)
            except Exception:
                pass
        self.broadcast({"type": "branch_conflict_resolved", "id": card_id,
                        "session_id": card.get("session_id"), "note": note})
        return {"ok": True, "resolved": True, "note": note}

    async def resolve_branch_conflict(self, card_id: str, action: str) -> dict:
        """Answer a branch-conflict card: `keep` (the branch stays; nothing changes), `retry` (land
        `base..branch` onto the checkout's current branch again — landed, the branch is deleted and
        the card resolves; still not landing, the card stays with what stops it now) or `discard`
        (delete the branch; the frontend has asked to confirm first).

        Keep touches no git, so it takes no lock: it must answer at once, also while the run that
        raised the card is still going. Retry and Discard change the repository, so they take its
        lock — but only if it is free. The queue worker holds it for the whole of a run: queued
        behind it, a click was carried out whenever that run ended, unseen, on whatever branch the
        checkout was on by then. Busy is said instead (`busy: True`; the route answers 409).

        A card about a landing that stopped part-way ("interrupted") is answered the same way:
        Glyph never repairs the checkout. Its commands settle it by hand; Retry lands the branch
        once they have (and says so again while they have not)."""
        if action not in ("keep", "retry", "discard"):
            return {"ok": False, "error": f"unknown action {action!r}",
                    "kept": card_id in self._conflicts()}
        if card_id not in self._conflicts():
            return {"ok": False, "error": "that card is no longer known — the branch, if it is "
                                          "still there, is yours to handle in git"}
        if action == "keep":
            card = self._conflicts()[card_id]
            try:        # a read, not a change: no lock
                there = await _worktrees.branch_exists(card["repo"], card["branch"])
            except Exception:                         # noqa: BLE001 — say what is known
                there = True
            if not there:
                return self._close_conflict(card_id, f"The branch {card['branch']} no longer "
                                                     f"exists; nothing was kept.")
            return self._close_conflict(card_id, f"Kept on branch {card['branch']}.")
        lock = self.repo_locks.for_root(self._conflicts()[card_id]["repo"])
        if not await lock.try_acquire():
            return {"ok": False, "busy": True, "kept": True, "error": GIT_BUSY}
        try:
            return await self._act_on_conflict(card_id, action, lock)
        finally:
            lock.release()

    async def _act_on_conflict(self, card_id: str, action: str, lock) -> dict:
        """Retry or Discard, with the card's repository's lock (`lock`) held."""
        card = self._conflicts().get(card_id)
        if card is None:                        # answered on another screen while this one waited
            return {"ok": False, "error": "that card is no longer known — the branch, if it is "
                                          "still there, is yours to handle in git"}
        branch, repo = card["branch"], card["repo"]
        if action == "discard":
            try:
                await _worktrees.delete_branch(repo, branch)
            except Exception as exc:                 # noqa: BLE001 — said, not raised
                return {"ok": False, "error": str(exc), "kept": True}
            return self._close_conflict(card_id, f"Deleted branch {branch}.")
        from glyph import config as _cfg
        meta = {"session_id": card.get("session_id") or "",
                "delegation_id": card.get("delegation_id") or "",
                "task": card.get("task") or "", "base": card.get("base") or ""}
        try:
            # Onto the branch the card named, never whatever is checked out by now.
            out = await _worktrees.land_branch(repo, branch, card["base"], lock,
                                               data_dir=Path(_cfg.GLYPH_HOME),
                                               onto=card.get("onto") or None, meta=meta)
        except LookupError as exc:
            # Nothing left to decide about: say so, and take the question away.
            self._close_conflict(card_id, f"{exc}.")
            return {"ok": False, "error": str(exc), "resolved": True}
        except Exception as exc:                     # noqa: BLE001 — said, not raised
            out = _worktrees.Blocked("git", [], branch, str(exc))
        if isinstance(out, _worktrees.Landed):
            self._note_landed(card.get("session_id") or "", out)
            note = _worktrees.describe_landed(out)
            try:
                await _worktrees.delete_branch(repo, branch)
            except Exception as exc:                 # noqa: BLE001 — landed all the same
                note = f"{note} ({exc})"
            return self._close_conflict(card_id, note)
        if isinstance(out, _worktrees.Nothing):
            return self._close_conflict(card_id, f"Nothing on {branch} is left to land.")
        card["files"] = list(out.files)
        card["kind"] = "conflict" if isinstance(out, _worktrees.Conflict) else out.kind
        card["reason"] = _worktrees.describe_not_landed(out)
        card["commands"] = list(getattr(out, "commands", ()) or ())
        card["landing"] = getattr(out, "landing", "") or ""
        self._show_card(card_id, card)               # the same card, with what stops it now
        return {"ok": True, "resolved": False, "files": card["files"], "kind": card["kind"],
                "reason": card["reason"], "commands": card["commands"],
                "note": f"Still did not land — {card['reason']}."}

    def request_stop(self, session_id: str) -> None:
        self._stop_sessions.add(session_id)
        # Stamped: the flag is cleared when a run ends and when the next one starts, and a plan's next
        # round taken off the queue a moment before the Stop ran in full as if nobody had pressed it.
        if not hasattr(self, "_stop_requested"):
            self._stop_requested = {}
        self._stop_requested[session_id] = self._next_work_seq()
        for listener in list(getattr(self, "stop_listeners", ())):
            try:
                listener(session_id)
            except Exception:                           # noqa: BLE001 — one listener never blocks Stop
                pass
        # Approvals now wait indefinitely (no timeout), so Stop must break out of any prompt the
        # run is blocked on — deny this session's pending approvals so the awaiting request returns.
        if self.approvals is not None and hasattr(self.approvals, "deny_session"):
            self.approvals.deny_session(session_id)

    def project_session_ids(self, project_id: str) -> list[str]:
        """Every session this project has in the engine right now: the one running, then the queue.

        A caller about to delete a project's rows and data directory stops these first — otherwise it
        races a run that is still writing to the very directory it is deleting. The running item is
        listed first because it is the one that needs `request_stop`; the rest can simply be removed.

        A session id can legitimately appear in both `_running` and `_pending` — `enqueue()` places
        no guard against queuing a follow-up message for a session that is already executing — so the
        result is de-duplicated, keeping the earlier (running-first) occurrence. Callers that treat
        this list as idempotent-safe (`request_stop`/`remove` both are) don't need this, but the next
        caller might not be, so the contract is: each session id appears at most once.

        This reads `_running`/`_pending` without taking `self._cond`, which every mutation elsewhere
        in this file does. That's safe only because this method has no `await` in it and so cannot be
        suspended mid-read while a mutation runs — a property that stops holding the moment an `await`
        is added here, silently.
        """
        items = self._running_items() + list(self._pending)
        seen: set[str] = set()
        ids: list[str] = []
        for w in items:
            if w.project_id == project_id and w.session_id not in seen:
                seen.add(w.session_id)
                ids.append(w.session_id)
        return ids

    def project_running_session_id(self, project_id: str) -> str | None:
        """The one session of this project actually EXECUTING right now, or None.

        Deliberately narrower than `project_session_ids`: a caller that needs to WAIT for this
        project's live work to genuinely stop — not merely be asked to — must wait on this, not on
        `project_session_ids` going empty. A merely PENDING item does nothing until the worker reaches
        it in turn; nothing dequeues it on its own, so polling for the whole project's session list to
        empty out would time out even when nothing of the project is actually running. Only the item
        the worker is currently inside `_run` for can be raced against a delete, and only it will
        clear on its own once the run reaches a `should_stop` boundary and returns.

        Same safety note as `project_session_ids`: reads `_running` without taking `self._cond`, which
        is safe only because this method has no `await` in it.
        """
        running = (getattr(self, "_running", None) or {}).get(project_id)
        return running.session_id if running is not None else None

    def project_background_session_ids(self, project_id: str) -> list[str]:
        """Sessions whose background reflection task (`_schedule_reflection`) is still writing into
        this project's directory, even though the run that spawned it already left
        `_running`/`_pending` and was marked done. `project_session_ids` cannot see these — `_reflect`
        keeps running for up to `_REFLECT_TIMEOUT` (plus one retry) writing MEMORY.md and skills/
        under the project directory, well after the run itself is over. A caller
        about to delete that directory needs this list too, and `cancel_project_background` to clear it.
        """
        return [sid for t, (sid, pid) in self._bg_task_owner.items() if pid == project_id and not t.done()]

    async def cancel_project_background(self, project_id: str) -> None:
        """Cancel this project's background reflection tasks and wait for the cancellation to land.

        A cooperative flag isn't enough here: `reflect_and_save` never checks
        `_stop_sessions`, so `request_stop` alone does nothing to a task already running in `_bg_tasks`.
        Cancelling the `asyncio.Task` itself and awaiting it is what makes it actually impossible for
        the reflection to write into the project directory again — once this returns, none of it can
        still be running, not merely unlikely to be.
        """
        tasks = [t for t, (sid, pid) in list(self._bg_task_owner.items()) if pid == project_id]
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                print(f"Glyph: background task cancel skipped ({type(exc).__name__}: {str(exc)[:120]})")

    def start(self) -> None:
        if getattr(self, "_code_head_at_start", "unset") == "unset":
            # Once per server lifetime, not per revival of a worker: the commit the code this
            # process runs was checked out at. `_warn_if_code_changed` compares against it.
            from glyph.agent import code_version
            try:
                self._code_head_at_start = code_version.checkout_head()
            except Exception:
                self._code_head_at_start = None
        self._started = True
        self._spawn_workers()

    def _spawn_workers(self) -> None:
        """A live worker for every project that has work queued — started on demand, never before
        `start()`, never after `stop()`.

        Synchronous on purpose: callers run it in the same step as the append or the exit it answers
        (under `_cond`, or with no await between), so no project's item is ever left with no worker
        to take it. Also where a worker that died is replaced: a done task counts as none."""
        if not getattr(self, "_started", False) or self._shutting_down:
            return
        for pid in dict.fromkeys(w.project_id for w in self._pending):
            task = self._workers.get(pid)
            if task is None or task.done():
                self._workers[pid] = task = asyncio.create_task(self._project_worker(pid),
                                                                name=f"glyph-worker:{pid}")
                task.add_done_callback(self._on_worker_done)

    def _on_worker_done(self, task: "asyncio.Task") -> None:
        # A project's worker leaves on purpose only one way: it finds its project with nothing
        # queued and takes itself out of `_workers` in the same step. Any other end, while it is
        # still registered, is a death — revive it, so that project's queue never stays silently
        # dead (the "nothing happens" failure). Not on a clean shutdown, and not on a cancel.
        if self._shutting_down:
            return
        try:
            exc = task.exception()
        except asyncio.CancelledError:
            return
        pid = next((p for p, t in self._workers.items() if t is task), None)
        if pid is None:
            return                                   # it left on purpose, or was already replaced
        if exc is not None:
            traceback.print_exception(type(exc), exc, exc.__traceback__)
        self._workers[pid] = revived = asyncio.create_task(self._project_worker(pid),
                                                           name=f"glyph-worker:{pid}")
        revived.add_done_callback(self._on_worker_done)

    async def stop(self) -> None:
        self._shutting_down = True
        workers, self._workers = list(self._workers.values()), {}
        for task in workers:
            task.cancel()

    async def enqueue(self, session_id: str, project_id: str, text: str,
                      think: bool = True, deep_research: bool = False,
                      depth: str = "grundig", employee_id: str | None = None,
                      area_id: str | None = None, verify: bool = True,
                      force_skill: str | None = None,
                      run_mode: str = "normal",
                      attachments: list[str] | None = None,
                      reasoning_effort: str = "", continuation: bool = False,
                      recorded: bool = False) -> bool:
        """Queue a run. False when it was not queued: a plan run for a session that already has one
        waiting, or — asked by anyone but the engine itself — one running. Two of them ran the whole
        plan twice, judged every milestone twice and escalated twice. The engine queues a plan's next
        round from INSIDE the running one (`continuation`), and that must not be refused because the
        session is running.

        Checked and RESERVED in one step, before anything is written: two presses at once both passed
        a check made earlier, and the refused one had already put a second "Execute the plan." in the
        transcript. A call that finds the slot reserved waits for the holder instead of giving up — if
        the holder's writes fail, the waiting call is the one that still queues the run."""
        seq = self._next_work_seq()
        reserved = getattr(self, "_plan_reserved", None)
        if reserved is None:
            reserved = self._plan_reserved = set()
        if run_mode == "execute_plan":
            async with self._cond:
                await self._cond.wait_for(lambda: session_id not in reserved)
                if (any(w.session_id == session_id and w.run_mode == "execute_plan"
                        for w in self._pending)
                        or (not continuation
                            and any(r.session_id == session_id and r.run_mode == "execute_plan"
                                    and not r.finished for r in self._running_items()))):
                    return False
                reserved.add(session_id)
        # A plan-WRITING run (plan-task, project-build) is one per session too: a second one waiting
        # behind the first would write the same tree again. Its own reservation, not `_plan_reserved`
        # — readers of that one take a session in it to mean "a Run plan is on its way".
        writes = run_mode == "normal" and force_skill in PLAN_WRITING_SKILLS
        writing = getattr(self, "_write_reserved", None)
        if writing is None:
            writing = self._write_reserved = set()
        if writes:
            async with self._cond:
                await self._cond.wait_for(lambda: session_id not in writing)
                if self._pending_plan_writer(session_id, force_skill) is not None:
                    return False
                writing.add(session_id)
        try:
            return await self._enqueue_reserved(
                session_id, project_id, text, think=think, deep_research=deep_research, depth=depth,
                employee_id=employee_id, area_id=area_id, verify=verify, force_skill=force_skill,
                run_mode=run_mode, attachments=attachments, reasoning_effort=reasoning_effort,
                queued_seq=seq, recorded=recorded)
        finally:
            if run_mode == "execute_plan" or writes:
                async with self._cond:
                    (reserved if run_mode == "execute_plan" else writing).discard(session_id)
                    self._cond.notify_all()

    def _pending_plan_writer(self, session_id: str, force_skill: str | None = None):
        """The queued plan-writing run of a session (of `force_skill`, or of any such skill), or
        None. Read under `_cond`, or with no await between it and what it decides."""
        return next((w for w in self._pending
                     if w.session_id == session_id and w.run_mode == "normal"
                     and w.force_skill in PLAN_WRITING_SKILLS
                     and (force_skill is None or w.force_skill == force_skill)), None)

    @staticmethod
    def _merges_into(w: "WorkItem", session_id: str, *, force_skill, run_mode: str,
                     deep_research: bool, employee_id, area_id) -> bool:
        """Is pending `w` the run a new person's message for `session_id` folds into? Only an
        ordinary chat run of the same kind: a research, a plan, an employee's run keeps its own."""
        return (w.session_id == session_id and run_mode == "normal" and w.run_mode == "normal"
                and force_skill is None and w.force_skill is None
                and bool(w.deep_research) == bool(deep_research)
                and w.employee_id == employee_id and w.area_id == area_id)

    async def _enqueue_reserved(self, session_id: str, project_id: str, text: str, *, think: bool,
                                deep_research: bool, depth: str, employee_id, area_id, verify: bool,
                                force_skill, run_mode: str, attachments, reasoning_effort: str,
                                queued_seq: int = 0, recorded: bool = False) -> bool:
        if run_mode == "normal":
            # A new request from the human is a new task to be sure of. Their own qualification:
            # the yes holds for THAT plan, but a conversation about extending or changing something
            # starts the scoping over, and a plan written for it is offered again rather than run.
            self.forget_plan_approval(session_id)
        # Persist the task NOW (durable + survives restart): user message, title, queued
        # status, queue_item row. The worker picks it up only when resumed.
        # `recorded`: the person's message is in the conversation already (`user_said` wrote it when
        # it went to a running plan's mailbox) — written twice, it would read as said twice.
        if not recorded:
            prior = await self.db.get_messages(session_id)
            had_history = any(m["role"] in ("user", "assistant") for m in prior)
            await self.db.add_message(uuid.uuid4().hex, session_id, "user", text,
                                      seq=await self.db.next_seq(session_id))
            await self._maybe_autotitle(session_id, await self.db.get_session(session_id),
                                        has_history=had_history, first_text=text)
        if not self._is_running(session_id):
            # The Plan tab reads a session's status off this event: without it, a plan queued behind
            # other work still offered Run plan. Not for a session whose run is still going — asked
            # of the engine, not of the stored status: a file sent to a running plan overwrote
            # "running" with "queued", the next message then missed the plan's mailbox, and the
            # event settled the run's live rows as stopped. That run writes its own outcome.
            await self.db.set_session_status(session_id, "queued")
            self.broadcast({"type": "session_status", "session_id": session_id, "status": "queued"})
        # A second message while the first still waits: ONE run answers both. Two would each
        # answer the whole conversation, and the first would read the second message as history
        # it had already answered (its task is its own text; the history drops only the LAST
        # user message). The waiting run takes the newest message as its task — the earlier one
        # is in the history it is built from — and every attachment of both.
        async with self._cond:
            merged = next((w for w in self._pending if self._merges_into(
                w, session_id, force_skill=force_skill, run_mode=run_mode,
                deep_research=deep_research, employee_id=employee_id, area_id=area_id)), None)
            if merged is not None:
                merged.text = text
                merged.attachments = list(merged.attachments) + [
                    a for a in (attachments or []) if a not in merged.attachments]
                merged.think, merged.depth, merged.verify = think, depth, verify
                merged.reasoning_effort = reasoning_effort
        if merged is not None:
            await self._persist_queue_item(merged)
            await self._broadcast_queue_state()
            return True
        await self.db.add_queue_item(session_id, project_id, think, deep_research, depth,
                                     employee_id=employee_id, area_id=area_id, verify=verify,
                                     force_skill=force_skill, run_mode=run_mode,
                                     attachments=attachments,
                                     reasoning_effort=reasoning_effort)
        async with self._cond:
            self._pending.append(WorkItem(session_id, project_id, text, think, deep_research, depth,
                                          employee_id, area_id, verify=verify, force_skill=force_skill,
                                          run_mode=run_mode, attachments=list(attachments or []),
                                          reasoning_effort=reasoning_effort,
                                          queued_seq=queued_seq or self._next_work_seq()))
            self._spawn_workers()       # in the same step as the append: see `_project_worker`
            self._cond.notify_all()
        await self._broadcast_queue_state()
        return True

    #: How long the worker waits after a failed round, doubling per consecutive failure. The catch-all
    #: below assumes an error is transient; one is not, and a permanent error repeated with no pause
    #: is a hot loop. A `Condition` built on a dead event loop raises the moment it is entered — no
    #: await, no yield — so the loop cannot even be interrupted. Observed 2026-09-19: 14h41m at 100%
    #: CPU writing one traceback at ~11 MB/s into a log that reached 261 GB. Capped, never given up
    #: on: the queue must still recover by itself the moment the cause clears.
    _WORKER_BACKOFF_BASE = 0.05
    _WORKER_BACKOFF_MAX = 5.0
    #: Full tracebacks for the first few; after that one line, because the first one already said it.
    _WORKER_TRACEBACKS = 3

    def _project_bound(self) -> int:
        """How many projects may run at once: the parallel slots of the main model's server, read
        live, and never below one. More runs than the orchestrator's server takes would only queue
        on its slots, each holding its repositories' locks while it waited. Derived, not a setting:
        nothing new for the person to keep up."""
        return _model_servers.main_parallel(getattr(self, "_llm_settings", None) or {})

    def _execution_slots(self, main_model: str, models: RunModels | None = None) -> int:
        """How many plan tasks can run at once, as task_write's answer says it ("one of N slots"):
        the configured `parallel` of the EXECUTION model's server — where each task's calls go, as
        the pool's width reads it — else the main model's server's. Never raises, never below one."""
        try:
            # Only the client's server is read here, so the run's tier and explicit choice
            # (`_llm_for`) do not matter.
            client = (_build_client(self.llm_factory, models.execution)
                      if models is not None and models.execution else self.llm_factory(main_model))
            server = getattr(client, "server", None)
            if isinstance(server, _model_servers.ModelServer):
                return max(1, _model_servers.configured_parallel(
                    server, getattr(client, "model", "") or ""))
        except Exception:   # noqa: BLE001
            pass
        return _model_servers.main_parallel(getattr(self, "_llm_settings", None) or {})

    def _may_start(self, project_id: str) -> bool:
        """May `project_id`'s worker take its next item now? Read under `_cond`.

        Not while the queue is paused (pause is global), not while that project already runs one,
        not while the SESSION of its next item runs in any project (a session must never run twice
        at once), not past the bound — and only when its next item is the first in the queue
        among the projects that COULD start. A project already running, or one whose next item's
        session is busy elsewhere, holds no one back; between startable projects the queue's own
        order decides: with a bound of one, projects take turns exactly as the single queue did."""
        if self._paused or project_id in self._running:
            return False
        if len(self._running) >= self._project_bound():
            return False
        busy = {r.session_id for r in self._running.values()}
        seen: set[str] = set()
        for w in self._pending:
            if w.project_id in self._running or w.project_id in seen:
                continue
            seen.add(w.project_id)              # `w` is this project's next item (FIFO)
            if w.session_id in busy:
                if w.project_id == project_id:
                    return False
                continue
            return w.project_id == project_id
        return False

    async def wake(self) -> None:
        """Have every waiting worker look again — for a change nothing else announces, such as the
        person raising `parallel` in Settings (the bound is read live, but only when a worker
        wakes)."""
        async with self._cond:
            self._cond.notify_all()

    async def _project_worker(self, project_id: str) -> None:
        """One project's worker: its items one at a time, in queue order, until it has none left.

        The loop must NEVER die on a stray error (a DB hiccup, a broadcast failure, a crash inside a
        run) — otherwise that project's queue silently stops and its tasks hang "queued" for ever.
        Every iteration is wrapped: only a CancelledError (clean shutdown) breaks out; anything else
        is logged, backed off and the loop continues. `_on_worker_done` revives it if it somehow
        still exits. It leaves by itself only when its project has nothing queued, deciding that
        and deregistering under `_cond` — the lock `enqueue` appends under — so an item queued a
        moment later finds no worker and starts a new one rather than waiting for this one."""
        fails = 0
        me = asyncio.current_task()
        while True:
            item = None
            try:
                async with self._cond:
                    await self._cond.wait_for(
                        lambda: not self._has_pending(project_id) or self._may_start(project_id))
                    if not self._has_pending(project_id):
                        if self._workers.get(project_id) is me:
                            del self._workers[project_id]
                        return
                    idx = next(i for i, w in enumerate(self._pending)
                               if w.project_id == project_id)
                    item = self._pending.pop(idx)
                    self._running[project_id] = item
                    # Every other worker looks again: one that was told "not yet" because this
                    # item was first in the queue may start now (the slot count allows it).
                    self._cond.notify_all()
                fails = 0      # it got as far as an item: whatever was wrong has cleared
                await self._work(item)
            except asyncio.CancelledError:
                raise                         # clean shutdown — let it propagate
            except Exception:
                fails += 1                    # anything else: log + keep the loop alive
                if item is not None and self._running.get(project_id) is item:
                    # `_work` clears this itself; this is for a failure it could not get past.
                    # Left set, the project would wait for ever on a run that is over.
                    del self._running[project_id]
                if fails <= self._WORKER_TRACEBACKS:
                    traceback.print_exc()
                elif fails == self._WORKER_TRACEBACKS + 1:
                    traceback.print_exc()
                    print(f"queue worker {project_id}: {fails} failed rounds in a row — further "
                          f"identical tracebacks suppressed while it keeps retrying", flush=True)
                # Yields as well as waits: without an await here a failure that raises before the
                # first one starves every other task on this loop, including the one that would
                # stop it.
                await asyncio.sleep(min(self._WORKER_BACKOFF_BASE * 2 ** (fails - 1),
                                        self._WORKER_BACKOFF_MAX))

    def _has_pending(self, project_id: str) -> bool:
        return any(w.project_id == project_id for w in self._pending)

    async def _work(self, item: WorkItem) -> None:
        """Run one item its project's worker took, and write everything it owes — its outcome on a
        crash, the queued-to-stopped correction — BEFORE it leaves `_running` (see the note at the
        end). Never raises an Exception: a crash inside the run is this item's, not the worker's."""
        # Counted on its model server for as long as it is alive — whatever ends it — so other runs
        # see the slot it holds (`spare_slots`). `_run` names the server once it knows its model.
        load_token = _model_servers.SERVER_LOAD.register_run()
        crashed = cancelled = False
        try:
            await self.db.delete_queue_item(item.session_id)  # dequeued → never re-run on crash
            await self._broadcast_queue_state()
            # Every repository the run may touch, for the whole run: its git never overlaps
            # a delivery, a route or another project's run in the same checkout. Accepted (C4
            # final review M3): a project whose repository another project's run holds waits
            # HERE, already counted against the bound — two projects sharing a repository take
            # turns, and while they do one slot is spent waiting.
            roots = await self._run_roots(item)
            async with self.repo_locks.for_roots(roots):
                # Stop reaches every call of this run held at the video gate — its sub-agents'
                # and the bounded orchestration calls' too, which pass no should_stop.
                _stop_token = _media_gate.run_stopped.set(
                    lambda sid=item.session_id: sid in self._stop_sessions)
                _session_token = _media_gate.run_session.set(item.session_id)
                try:
                    await self._run(item)
                finally:
                    _media_gate.run_session.reset(_session_token)
                    _media_gate.run_stopped.reset(_stop_token)
        except asyncio.CancelledError:
            cancelled = True     # a shutdown: what the person said stays in the database for the next start
            raise
        except Exception as exc:
            crashed = True
            traceback.print_exc()
            try:
                # The improve tail — which gives back the uncommitted work `prepare_fix` set
                # aside for this run — lives at the END of `_run` and is skipped entirely by
                # a raise. This is the only place that sees such a run, so the user's work
                # comes back here or not at all.
                # Under the run's own repository locks, as the run was: they are released by
                # the `async with` above as the exception leaves it, and a `stash pop` racing
                # an autopilot delivery in the same checkout is exactly what they exist to stop.
                from glyph.improve.setaside import restore_after_crash
                async with self.repo_locks.for_roots(await self._run_roots(item)):
                    await restore_after_crash(self.db, item.session_id)
            except Exception:
                traceback.print_exc()
            item.finished = True
            try:
                await self.db.set_session_status(item.session_id, "error")
                self.broadcast({"type": "session_status", "session_id": item.session_id,
                                "status": "error"})
                self._run_ended(item.session_id, item.project_id, "error",
                                stopped=item.stop_pressed or item.session_id in self._stop_sessions)
                nid = uuid.uuid4().hex
                src = await self._notif_source(item)
                body = _describe_exc(exc)
                await self.db.add_notification(nid, item.project_id, "error", "Run failed",
                                               body, item.session_id, item.area_id, source=src)
                self.broadcast({"type": "notification", "id": nid, "kind": "error",
                                "title": "Run failed", "body": body,
                                "session_id": item.session_id, "project_id": item.project_id,
                                "source": src})
            except Exception:
                traceback.print_exc()
        finally:
            # First, before any await: a cancel landing in the writes below must not leave a run
            # that is over counted on its server for the life of the process.
            _model_servers.SERVER_LOAD.release(load_token)
            # Backstop: a raise or Stop between the tail's `begin` and `_run`'s own `end` must not
            # leave the session reading "running" for good (`end` is idempotent).
            _live_view.end(item.session_id)
            async with self._cond:
                waiting = (any(w.session_id == item.session_id for w in self._pending)
                           or item.session_id in getattr(self, "_plan_reserved", set()))
            try:
                if item.run_mode == "execute_plan" and not waiting:
                    # The run wrote "queued" for its next round, and a Stop took that round out
                    # of the queue after the run's own last look: nothing is queued, and the
                    # status must not say otherwise.
                    sess = await self.db.get_session(item.session_id)
                    if (sess or {}).get("status") == "queued":
                        await self.db.set_session_status(item.session_id, "stopped")
                        self.broadcast({"type": "session_status",
                                        "session_id": item.session_id, "status": "stopped"})
            except Exception:
                traceback.print_exc()
            # What the person said while it ran and no turn answered: a run that raised past its tail
            # never settled it there (`_finish_run`). Here every path but a shutdown does.
            if not cancelled:
                try:
                    await self.settle_interjections(
                        item.session_id, failed=crashed,
                        stopped=item.stop_pressed or item.session_id in self._stop_sessions)
                except Exception:
                    traceback.print_exc()
            # Only NOW is this run over. `_running` is what `queue_idle` and the queue
            # snapshot read as "nothing is running", and clearing it above the correction
            # left a window where the engine looked finished while it still owed a write —
            # so a waiter could be told the queue had drained and then read a status the
            # run was about to change. Everything this run owes is written first.
            async with self._cond:
                if self._running.get(item.project_id) is item:
                    del self._running[item.project_id]
                # A slot is free and this project's next item may go: every waiting worker looks.
                self._cond.notify_all()
            try:
                await self._broadcast_queue_state()
            except Exception:
                traceback.print_exc()

    async def arm_pause_after_task(self, session_id: str) -> None:
        """Ask a running plan to stop when its current task finishes. Disarmed automatically when it
        fires, so the next run is not stopped by a stale request."""
        self._pause_after_task.add(session_id)
        await self._broadcast_queue_state()

    async def disarm_pause_after_task(self, session_id: str) -> None:
        self._pause_after_task.discard(session_id)
        await self._broadcast_queue_state()

    async def user_said(self, session_id: str, project_id: str, text: str, **kw) -> bool:
        """Everything the human types into a session. True when the running conversation took it —
        a plan's coordinator (at once when a slot is free, else at the next boundary) or an ordinary
        run's agent loop (at its next step) — rather than it being queued as a new task.

        The distinction is whether a run is READING this session's mailbox (`_hears`). Typing into a
        running session used to append a queue item — behind the run — so on a six-day run the
        reply arrived six days later. Typing into an idle one is an ordinary request and is
        unchanged: this must not quietly turn work into chatter."""
        # Something new from the person: a "not yet" they gave the plan offer is no longer the last
        # word (`hold_plan_start`). A clarify answer does not come through here.
        getattr(self, "_plan_held", set()).discard(session_id)
        # Only a run that READS the box may be diverted to: a plan's walk, or an ordinary run inside
        # its agent loop (`_hears`). Status is "running" for every queue item — a deep-research run,
        # an autopilot shift — and diverting on status meant the message was stored and read by nothing, with its attachments,
        # skill and depth dropped on the floor. It also stayed there: the next plan that session ran
        # answered a question from days earlier as if it had just been asked.
        # A message that carries FILES is work, not a question: diverting it to the next task
        # boundary answers it in prose and drops the attachments on the way. It goes to the queue,
        # where they survive — which is also what lets the paperclip stay usable mid-run.
        # Whether the walk is live is the engine's to say, not the stored status's: a file sent to
        # the running plan overwrote "running" with "queued", and every later message missed the box.
        # `_plan_sessions` holds a session exactly while its walk runs.
        running_plan = self._hears(session_id) and not (kw.get("attachments") or [])
        if not running_plan:
            await self.enqueue(session_id, project_id, text, **kw)
            return False
        # What the run has done so far is written first: an ordinary run writes its events at its
        # end, so the person's message — written now — would sit above all of it after a reload.
        _flush = (getattr(self, "_flushers", None) or {}).get(session_id)
        if _flush is not None:
            try:
                await _flush()
            except Exception:                  # noqa: BLE001 — the order is a nicety, the message is not
                traceback.print_exc()
        await self.db.add_message(uuid.uuid4().hex, session_id, "user", text,
                                  seq=await self.db.next_seq(session_id))
        # Kept in the database BEFORE it goes in the mailbox: a run that dies, or a process that
        # does, must leave it to be queued (settle_interjections, recover_interjections).
        iid = uuid.uuid4().hex
        await self.db.add_interjection(iid, session_id, text)
        # Asked again after those awaits: the walk may have ended during them, and its mailbox went
        # with it — a message put there now is read by nobody. Then it is what a message to an idle
        # session is, an ordinary request, already written above. From here to the put there is no
        # await, so the walk's `finally` (which drops the plan mark and empties the box in one
        # step) runs either wholly before this check or wholly after the put.
        if not self._hears(session_id):
            await self.db.delete_interjection(iid)
            await self.enqueue(session_id, project_id, text, recorded=True, **kw)
            return False
        self._mailbox(session_id).put(text, id=iid)
        return True

    def _hears(self, session_id: str) -> bool:
        """Is a run reading this session's mailbox right now — a plan's walk, or an ordinary run's
        agent loop? Only then may a message go to it rather than to the queue."""
        # Not a run the person stopped: it is winding down, and what it would take now is dropped
        # with it ("Stop. Do Y instead." is new work — it is queued, as for an idle session).
        if session_id in getattr(self, "_stop_sessions", set()):
            return False
        return (session_id in getattr(self, "_plan_sessions", set())
                or session_id in getattr(self, "_chat_sessions", set()))

    def _open_inbox(self, session_id: str):
        """An ordinary run's agent loop is about to read this session's mailbox: from now until
        the run ends (`settle_interjections`), what the person types goes to it."""
        chats = getattr(self, "_chat_sessions", None)
        if chats is None:
            self._chat_sessions = chats = set()
        chats.add(session_id)
        return self._mailbox(session_id)

    def _mailbox(self, session_id: str):
        """This session's mailbox, made on first use; an answered message's row is deleted."""
        from glyph.agent.interject import Interjection
        box = getattr(self, "_interject", None)
        if box is None:
            self._interject = box = {}
        if session_id not in box:
            box[session_id] = Interjection(on_settled=self._drop_interjection_rows)
        return box[session_id]

    def _drop_interjection_rows(self, ids: list[str]) -> None:
        """Delete answered messages' rows — from a synchronous mailbox call, so as a tracked task."""
        async def drop():
            for i in ids:
                try:
                    await self.db.delete_interjection(i)
                except Exception:          # noqa: BLE001 — a row left behind is queued at the next start
                    traceback.print_exc()
        try:
            task = asyncio.get_running_loop().create_task(drop())
        except RuntimeError:
            return
        tasks = getattr(self, "_bg_tasks", None)
        if tasks is not None:
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    async def settle_interjections(self, session_id: str, *, stopped: bool, failed: bool) -> None:
        """What the person said to a run that is over: answered, queued, or — after Stop — dropped.

        Whatever no turn took becomes an ordinary queued request (`recorded`: it is in the
        conversation already), as a message to an idle session is. What a turn took is answered
        when the run went well; when it failed, the answer may never have been given, so that is
        queued too. A Stop drops it all: Stop means stop. Every path out of a run comes here — the
        run tail and the worker's own `finally` — so an error that skips the tail still reaches it.

        The mark and the mailbox go first, with no await between: `user_said` puts with no await
        after its own check of the mark, so a message lands in the box before this, and is settled
        here, or after it, as an ordinary request."""
        plans = getattr(self, "_plan_sessions", None)
        if plans is not None:
            plans.discard(session_id)
        chats = getattr(self, "_chat_sessions", None)
        if chats is not None:
            chats.discard(session_id)
        (getattr(self, "_flushers", None) or {}).pop(session_id, None)
        box = (getattr(self, "_interject", None) or {}).pop(session_id, None)
        left = []
        if box is not None:
            taken, waiting = list(box._taken), list(box._waiting)
            box.unsettled()
            left = waiting + (taken if failed else [])
            answered = [i for _, i in (taken if not failed else []) if i] + list(box.answered)
        else:
            answered = []
        known = {i for _, i in left if i} | set(answered)
        try:
            rows = [r for r in await self.db.list_interjections() if r["session_id"] == session_id]
        except Exception:                              # noqa: BLE001
            rows = []
        # A row nothing in memory accounts for (its box went with a crash of the walk) is unanswered.
        left += [(r["text"], r["id"]) for r in rows if r["id"] not in known]
        if left and not stopped:
            try:
                sess = await self.db.get_session(session_id)
                await self.enqueue(session_id, (sess or {}).get("project_id") or "",
                                   "\n".join(t for t, _ in left), recorded=True)
            except Exception:                          # noqa: BLE001 — the rows stay for the next start
                traceback.print_exc()
                return
        for i in {i for _, i in left if i} | set(answered) | {r["id"] for r in rows}:
            try:
                await self.db.delete_interjection(i)
            except Exception:                          # noqa: BLE001
                traceback.print_exc()

    async def recover_interjections(self) -> None:
        """At start: what a process that died never answered becomes a queued request each."""
        try:
            rows = await self.db.list_interjections()
        except Exception:                              # noqa: BLE001
            traceback.print_exc()
            return
        by_session: dict[str, list[dict]] = {}
        for r in rows:
            by_session.setdefault(r["session_id"], []).append(r)
        for sid, mine in by_session.items():
            try:
                sess = await self.db.get_session(sid)
                if sess is not None:
                    await self.enqueue(sid, sess.get("project_id") or "",
                                       "\n".join(r["text"] for r in mine), recorded=True)
                for r in mine:
                    await self.db.delete_interjection(r["id"])
            except Exception:                          # noqa: BLE001
                traceback.print_exc()

    def say_to_running_plan(self, session_id: str, text: str) -> None:
        """Something to answer at the next task boundary, rather than after the whole plan.

        A message used to go to the back of the queue, and the queue IS the plan — so on a six-day
        run the reply came six days later. One worker and one process-wide model lock mean it still
        cannot be answered WHILE a task runs; the wait just becomes one task instead of one plan."""
        self._mailbox(session_id).put(text)

    def approve_plan_start(self, session_id: str) -> None:
        self._plan_approved.add(session_id)
        getattr(self, "_plan_held", set()).discard(session_id)

    def hold_plan_start(self, session_id: str) -> None:
        """The person answered the plan offer "not yet" / "only plan". Recorded so a run that starts
        while that answer is still the last word is read-only BY INTENT (loop.py
        `_finished_with_an_optional_offer`): one that changed nothing and ends "…skal jeg også rette
        den?" is not pushed to act against it. It lasts only until the person says something new —
        any message they type (`user_said`), a yes (`approve_plan_start`) or a new request that
        spends the approval (`forget_plan_approval`). It must not outlive that: an explicit "ret
        det" later in the session is a request to act, and a run that then only asks is pushed."""
        if getattr(self, "_plan_held", None) is None:
            self._plan_held = set()
        self._plan_held.add(session_id)

    def plan_start_is_held(self, session_id: str) -> bool:
        return session_id in getattr(self, "_plan_held", ())

    async def _password_for(self, session_id: str, emit, force: bool, key: str, prompt: str):
        """The sudo/ssh password for one machine, asking the human only when we don't have it.

        Held for as long as the session lives, because the alternative re-prompted in the middle
        of long work: a server update has minutes of `apt upgrade` between two sudo steps, and the
        old ~5-minute expiry (copied from sudo's own timestamp_timeout) turned that into a fresh
        prompt every time. Nothing is gained by the expiry either — `sudo` is on the risky-command
        list, so each command is still put to the human for approval; the expiry only re-asked for
        a password already given.

        `key` separates machines (`sudo`, `sudo:prod`, `ssh:prod`) so two servers with different
        passwords never overwrite each other. `force=True` is the wrong-password path: ask again, and
        replace what we had only if someone actually answers. RAM only — never written to disk, DB, log, an event or the model's
        context, and dropped by `forget_sudo`."""
        if self.approvals is None:
            return None
        by_key = self._sudo_pw.setdefault(session_id, {})
        if not force and by_key.get(key):
            return by_key[key]
        pid = uuid.uuid4().hex
        # Journalled BEFORE the question goes out, and nothing may be awaited between the emit and
        # `request` — `request` registers the future that the answer resolves without suspending,
        # so a suspension there is a window in which an answer arrives with nobody yet listening
        # for it, and the run waits for ever. Writing first also dates the row as it was asked.
        await self._journal_prompt(session_id, pid, prompt)
        emit(ev.PasswordRequested(id=pid, prompt=prompt))
        try:
            # The clock above this call bounds the TOOL's work; from here until they answer it is
            # measuring a person instead. Marked here rather than at each caller so it covers the
            # sudo password and the ssh login password alike.
            with humanwait.waiting_for_person():
                pw = await self.approvals.request(pid)
        except asyncio.CancelledError:
            # Whoever wanted this answer is gone — the command it belonged to died. Say so, or the
            # card sits there looking exactly like a question that still matters.
            emit(ev.PromptWithdrawn(id=pid))
            await self._settle_journalled_prompt(pid, "withdrawn")
            raise
        # `request` answers False when the session was stopped and "" when nobody is watching the
        # run at all. Both return None here; the journal keeps them apart, because "you pressed
        # Stop" and "there was no one to ask" are different stories about the same missing answer.
        await self._settle_journalled_prompt(
            pid, "answered" if isinstance(pw, str) and pw else
                 ("denied" if pw is False else "unattended"))
        if not isinstance(pw, str) or not pw:
            # Nobody answered — the card was dismissed, the session stopped, or the run is
            # unattended (approval.py answers `password_requested` with ""). That is not a
            # revocation, so whatever we already hold stays: if it really is wrong, the next
            # command fails and forces another ask anyway, and if it is right we just kept a
            # password the human typed. Dropping it here threw away correct passwords.
            return None
        by_key[key] = pw
        return pw

    async def _ask_approval(self, session_id: str, emit, command: str, delegation=None):
        """Put one command to the person on the approval card and wait for their answer.

        The wait is the person's time, not the asking tool's (`ApprovalManager.request` marks it),
        so it is unbounded here as every human gate is: an approval never times out into "the tool
        hung". Every way it can end is recorded as what it was, and a card whose question no longer
        stands is WITHDRAWN rather than left on screen (2026-10-02: three of them stayed up for
        commands that would never run):
          * answered   — the person said yes;
          * denied     — the person said no;
          * stopped    — Stop answered it False so the run could end (request_stop marks the
                         session first) — not the person's no, and the card goes;
          * unattended — ApprovalManager's backstop answered for a run nobody is watching;
          * withdrawn  — the call that asked was cancelled around it, and the card goes.
        `delegation` is the run's DelegationSlot, so a sub-agent's card is recorded as its own."""
        aid = uuid.uuid4().hex
        did = delegation["id"] if delegation is not None else None
        # Journalled BEFORE the card goes out, and nothing awaited between the emit and `request`
        # (see `_password_for`): an answer must never arrive with nobody listening for it.
        await self._journal_prompt(session_id, aid, command, kind="approval", delegation_id=did)
        emit(ev.ApprovalRequested(id=aid, command=command))
        try:
            answer = await self.approvals.request(aid)
        except asyncio.CancelledError:
            emit(ev.PromptWithdrawn(id=aid))
            await self._settle_journalled_prompt(aid, "withdrawn")
            raise
        if answer is False and session_id in getattr(self, "_stop_sessions", ()):
            emit(ev.PromptWithdrawn(id=aid))
            outcome = "stopped"
        elif self._approvals_answer_for_nobody(session_id):
            outcome = "unattended"
        else:
            outcome = "answered" if answer is True else "denied"
        await self._settle_journalled_prompt(aid, outcome)
        return answer

    def _approvals_answer_for_nobody(self, session_id: str) -> bool:
        """Whether ApprovalManager's backstop answers this session's cards itself — the predicate it
        decides by (`ApprovalManager.unattended`), asked the same way."""
        judge = getattr(self.approvals, "unattended", None)
        if not callable(judge):
            return False
        try:
            return bool(judge(session_id))
        except Exception:                               # noqa: BLE001 — bookkeeping never fails a gate
            return False

    async def _journal_prompt(self, session_id: str, pid: str, prompt: str,
                              kind: str = "password", delegation_id: str | None = None) -> None:
        """Record that a person was asked something (a password, an approval) — the question,
        never the answer.

        Best-effort on purpose: a bookkeeping failure must not cost the password someone is about
        to type, and the record exists to explain an incident afterwards, not to gate the run."""
        try:
            await self.db.log_prompt(pid, session_id, kind, prompt, delegation_id=delegation_id)
        except Exception as e:
            print(f"Glyph: prompt not journalled: {e}")

    async def _settle_journalled_prompt(self, pid: str, outcome: str) -> None:
        """How that question ended. A prompt left unsettled is itself the finding: nobody was ever
        going to answer it."""
        try:
            await self.db.settle_prompt(pid, outcome)
        except Exception as e:
            print(f"Glyph: prompt outcome not journalled: {e}")

    def forget_sudo(self, session_id: str) -> None:
        """Drop every password held for a session. Without this, "for as long as the session
        lives" would mean "until the server restarts"."""
        self._sudo_pw.pop(session_id, None)

    def forget_plan_approval(self, session_id: str) -> None:
        getattr(self, "_plan_approved", set()).discard(session_id)
        getattr(self, "_plan_held", set()).discard(session_id)

    def plan_is_approved(self, session_id: str) -> bool:
        return session_id in getattr(self, "_plan_approved", ())

    def is_pause_armed(self, session_id: str) -> bool:
        return session_id in getattr(self, "_pause_after_task", ())   # see `_registry_for` on __new__

    async def pause(self) -> None:
        async with self._cond:
            self._paused = True
        await self._broadcast_queue_state()

    async def resume(self) -> None:
        async with self._cond:
            self._paused = False
            self._cond.notify_all()
        await self._broadcast_queue_state()

    def is_paused(self) -> bool:
        return self._paused

    def is_auto_approved(self, session_id: str) -> bool:
        return session_id in self._auto_approve

    def is_unattended(self, session_id: str) -> bool:
        """Is this a run nobody is watching? Not the same as auto-approved: auto-approve is a
        person saying yes in advance, this is there being no person to ask.

        Read through `getattr` because ten test harnesses build an Engine with `__new__` and set
        only the attributes they need. Missing means ATTENDED, which is the safe direction: the
        run asks a human who may not be there, rather than answering for one who is."""
        return session_id in getattr(self, "_unattended", ())

    def _gui_approver(self, session_id: str, kind: str, emit, delegation=None):
        """The shell's and python's approver for a command that drives apps on the screen
        (glyph/tools/gui_commands.py), used when Cua Driver is NOT installed (installed, such a
        command is refused outright). The person's yes, per command, on the ordinary approval card:
        never answered by the per-session auto-approve — that is a yes to risky commands, not to
        acting on the person's screen — and never in a run nobody watches (unattended, or a plain
        cron's `scheduled` run, which counts as nobody watching as product_check's does)."""
        async def approve(command: str) -> bool:
            if self.is_unattended(session_id) or kind == "scheduled":
                return answer_unattended(emit, "gui", command)
            if self.approvals is None:
                return False
            return bool(await self._ask_approval(session_id, emit, (
                "This command drives apps on the screen, outside computer use's per-app card (it acts as you, on "
                f"your screen): {command}"), delegation=delegation))
        return approve

    def _wire_computer(self, reg, *, session_id: str, kind: str, emit) -> None:
        """Bind computer use to this run — the main registry of a session's own run, never a
        sub-agent's (the tool is in SUB_AGENT_DISABLED besides). Everything the tool asks is read
        when it is CALLED: nobody-watching can change mid-run, and so can the vision setting.

        The per-session auto-approve is deliberately not passed (D7): it is the person's yes to
        risky commands, not to operating another app — the app card is always asked."""
        tool = reg.get("computer") if reg is not None else None
        if tool is None or not hasattr(tool, "bind_run"):
            return
        tool.bind_run(
            session_id=session_id, kind=kind, emit=emit, approvals=self.approvals,
            attended=lambda: not self.is_unattended(session_id) and kind in COMPUTER_KINDS,
            refuse_unattended=lambda what: answer_unattended(emit, "computer", what),
            vision=lambda: bool((getattr(self, "_llm_settings", None) or {}).get("browser_vision")))

    def set_run_accounts(self, session_id: str, accounts: list) -> None:
        """The sign-ins an issue-desk run's browser gets (Glyph's own beta account) — by name only to
        the model; the browser types the credential itself."""
        if not hasattr(self, "_run_accounts"):
            self._run_accounts = {}
        self._run_accounts[session_id] = list(accounts or [])

    def set_run_origins(self, session_id: str, origins: set[str]) -> None:
        if not hasattr(self, "_run_origins"):
            self._run_origins = {}
        self._run_origins[session_id] = set(origins or ())

    async def set_unattended(self, session_id: str, enabled: bool) -> None:
        if enabled:
            self._unattended.add(session_id)
        else:
            self._unattended.discard(session_id)
        await self.db.set_unattended(session_id, enabled)

    async def load_unattended(self) -> None:
        self._unattended = await self.db.unattended_session_ids()

    def set_github_auth(self, auth) -> None:
        """The server's GithubAuth, so the engine reaches each repository with the same credential
        (the app covering it, else the PAT) as everything else."""
        self._github_auth = auth

    def _repo_manager(self):
        from glyph.github.manager import RepoManager
        from glyph import config
        auth = getattr(self, "_github_auth", None) or (lambda: self._llm_settings.get("github_bot_token", ""))
        return RepoManager(self.db, auth, config.DEFAULT_WORKSPACE)

    async def set_auto_approve(self, session_id: str, enabled: bool) -> None:
        if enabled:
            self._auto_approve.add(session_id)
        else:
            self._auto_approve.discard(session_id)
        await self.db.set_auto_approve(session_id, enabled)

    async def load_auto_approve(self) -> None:
        self._auto_approve = await self.db.auto_approved_session_ids()

    def pending_session_ids(self) -> list[str]:
        return [w.session_id for w in self._pending]

    def _is_running(self, session_id: str) -> bool:
        """Is a run of this session in progress, by the engine's own state — never the stored status,
        which a queued follow-up overwrites."""
        return any(r.session_id == session_id and not r.finished for r in self._running_items())

    async def drop_pending_plan(self, session_id: str) -> bool:
        """Take a session's WAITING plan runs out of the queue — for a Stop. Stop only ever reached
        the run in progress: the plan's next round, queued by the engine a moment before, started
        anyway, and discarded the stop flag as it did. Taken out under the lock with no await before
        it, so the worker cannot pop the item in between."""
        async with self._cond:
            before = len(self._pending)
            self._pending = [w for w in self._pending
                             if not (w.session_id == session_id and w.run_mode == "execute_plan")]
            dropped = len(self._pending) != before
            if dropped:
                self._cond.notify_all()
            still = any(w.session_id == session_id for w in self._pending)
            mine = next((r for r in self._running_items() if r.session_id == session_id), None)
            running = mine is not None
            held = running and mine.run_mode == "execute_plan" and not mine.started
        if held:
            # Its outcome is decided — it will not start (its Stop is stamped) — so a Run plan pressed
            # now is a new run, not a duplicate of this one to be refused.
            mine.finished = True
        if held and not still:
            # Taken off the queue, but still waiting for the git lock: the status should say so now
            # rather than when the lock frees.
            await self.db.set_session_status(session_id, "stopped")
            self.broadcast({"type": "session_status", "session_id": session_id, "status": "stopped"})
        if not dropped:
            return False
        await self.db.add_message(uuid.uuid4().hex, session_id, "note",
                                  "⏹ Stopped — the next round was not started. Run the plan again "
                                  "to carry on.", seq=await self.db.next_seq(session_id))
        if not still:
            await self.db.delete_queue_item(session_id)
            if not running:
                await self.db.set_session_status(session_id, "stopped")
                self.broadcast({"type": "session_status", "session_id": session_id,
                                "status": "stopped"})
        await self._broadcast_queue_state()
        return True

    async def remove(self, session_id: str, item_id: int | None = None) -> bool:
        """Drop queued work from the queue (and its persisted row). A running item is not in
        _pending, so this is a no-op for it (use the per-session stop to halt that).

        `item_id` (a row's `item_id` in `queue_snapshot`) names ONE item; without it every queued
        item of the session goes — deleting a session must not leave its second item behind. It
        used to pop the first item for the session_id whichever row was meant, and delete the
        session's one persisted row even while another of its items still waited."""
        async with self._cond:
            gone = [w for w in self._pending if w.session_id == session_id
                    and (item_id is None or w.queued_seq == item_id)]
            if gone:
                self._pending = [w for w in self._pending if not any(w is g for g in gone)]
                self._cond.notify_all()   # a project left with nothing queued: its worker leaves
            left = [w for w in self._pending if w.session_id == session_id]
        if left:
            await self._persist_queue_item(left[-1])
        else:
            await self.db.delete_queue_item(session_id)
        await self._broadcast_queue_state()
        return bool(gone)

    async def _persist_queue_item(self, w: "WorkItem") -> None:
        """Write `w` as its session's persisted queue row, keeping the queue's order.

        The table holds ONE row per session (session_id is its key) while memory may hold more, so
        the row is the session's newest item — the same one a fresh `add_queue_item` leaves."""
        await self.db.add_queue_item(w.session_id, w.project_id, w.think, w.deep_research, w.depth,
                                     employee_id=w.employee_id, area_id=w.area_id, verify=w.verify,
                                     force_skill=w.force_skill, run_mode=w.run_mode,
                                     attachments=w.attachments,
                                     reasoning_effort=w.reasoning_effort)
        await self.db.set_queue_positions([(x.session_id, i) for i, x in enumerate(self._pending)])

    async def remove_project_pending(self, project_id: str) -> list[str]:
        """Dequeue EVERY pending item of one project, taking them all out of `_pending` in a single
        `_cond` acquisition. Returns the session ids removed, in queue order, de-duplicated.

        Not a loop over `remove()`, and the difference is the whole point. `remove()` awaits
        `db.delete_queue_item` between one item and the next, and a project's worker re-checks its `wait_for`
        predicate every time it acquires `_cond` — so a worker that becomes free during that await
        pops whatever is still queued and hands it to `_run`, which begins by discarding that
        session's stop flag (`self._stop_sessions.discard(item.session_id)`). A caller that had just
        confirmed nothing of the project was executing would then be wrong, with no way to notice.
        The pop below has no `await` inside the lock, so there is no such window: by the time this
        suspends on the database, none of the project's items are reachable by the worker any more.

        Detecting the promotion afterwards would not do: `db.delete_queue_item` permanently deletes a
        pending session's queued work with nothing to rehydrate it on restart, so a caller that
        refused at that point would already have destroyed what it refused to touch.

        A session id can appear in `_pending` more than once (`enqueue` places no guard against a
        follow-up message for a session already queued); every WorkItem goes, and the row is deleted
        once."""
        async with self._cond:
            removed = [w.session_id for w in self._pending if w.project_id == project_id]
            self._pending = [w for w in self._pending if w.project_id != project_id]
            self._cond.notify_all()       # its worker finds nothing queued and leaves
        ids = list(dict.fromkeys(removed))
        for sid in ids:
            await self.db.delete_queue_item(sid)
        await self._broadcast_queue_state()
        return ids

    async def move(self, session_id: str, direction: str) -> bool:
        async with self._cond:
            idx = next((i for i, w in enumerate(self._pending) if w.session_id == session_id), None)
            if idx is None:
                return False
            j = idx - 1 if direction == "up" else idx + 1
            if j < 0 or j >= len(self._pending):
                return False
            self._pending[idx], self._pending[j] = self._pending[j], self._pending[idx]
            self._cond.notify_all()       # the queue's order decides which project goes next
            order = [(w.session_id, i) for i, w in enumerate(self._pending)]
        await self.db.set_queue_positions(order)
        await self._broadcast_queue_state()
        return True

    def _queue_order(self) -> list[str]:
        """Every running session (in the order their runs started), then the queue."""
        ids = [r.session_id for r in self._running_items()]
        ids += [w.session_id for w in self._pending]
        return ids

    @staticmethod
    def _item_label(w: "WorkItem") -> str:
        """What kind of run a queue row is — so a session queued three times reads as three
        different things, not three copies of its title."""
        if w.run_mode == "execute_plan":
            return "run plan"
        if w.run_mode and w.run_mode != "normal":
            return w.run_mode
        if w.force_skill:
            return w.force_skill
        return "research" if w.deep_research else "chat"

    async def queue_snapshot(self) -> dict:
        """One row per ITEM, running ones first. Each has its own `item_id` (for `remove`), `label`
        and `status` — the item's, never the session's: a session with one run going and two
        queued read as three "running" rows (observed 2026-10-13, session 23d42a01)."""
        rows = ([(w, "running") for w in self._running_items()]
                + [(w, "queued") for w in self._pending])
        sessions: dict[str, dict | None] = {}
        projects: dict[str, dict | None] = {}
        items = []
        for w, status in rows:
            sid = w.session_id
            if sid not in sessions:
                sessions[sid] = await self.db.get_session(sid)
            s = sessions[sid]
            if not s:
                continue
            if s["project_id"] not in projects:
                projects[s["project_id"]] = await self.db.get_project(s["project_id"])
            items.append({"item_id": w.queued_seq, "session_id": sid, "project_id": s["project_id"],
                          "project": (projects[s["project_id"]] or {}).get("name", ""),
                          "title": s["title"], "status": status, "label": self._item_label(w),
                          "employee_id": w.employee_id, "area_id": w.area_id})
        return {"paused": self._paused, "items": items,
                "pause_after_task": sorted(self._pause_after_task)}

    async def _broadcast_queue_state(self) -> None:
        self.broadcast({"type": "queue_state", **(await self.queue_snapshot())})

    async def load_persisted_queue(self) -> None:
        await self.db.reset_running_sessions()  # orphaned 'running' → error, never auto-re-run
        rows = await self.db.list_queue_items()
        pending: list[WorkItem] = []
        for r in rows:
            if not await self.db.get_session(r["session_id"]):
                await self.db.delete_queue_item(r["session_id"])  # session gone → clean orphan
                continue
            msgs = await self.db.get_messages(r["session_id"])
            text = next((m["content"] for m in reversed(msgs) if m["role"] == "user"), "")
            pending.append(WorkItem(r["session_id"], r["project_id"], text,
                                    bool(r["think"]), bool(r["deep_research"]), r["depth"],
                                    r["employee_id"], r["area_id"],
                                    verify=bool(r["verify"]) if r["verify"] is not None else True,
                                    force_skill=r.get("force_skill"),
                                    run_mode=r.get("run_mode") or "normal",
                                    attachments=json.loads(r["attachments"]) if r.get("attachments") else [],
                                    reasoning_effort=r.get("reasoning_effort") or "",
                                    queued_seq=self._next_work_seq()))
        async with self._cond:
            self._pending = pending
            self._spawn_workers()
            self._cond.notify_all()
        await self._broadcast_queue_state()

    async def queue_idle(self, timeout: float = 60.0) -> None:
        """Wait until nothing is pending and nothing is running — and RAISE if that never happens.

        Was `for _ in range(200): ... await asyncio.sleep(0.01)` followed by a bare `return`: a
        bounded wait wearing the name of an unbounded one. Two ways that lied. The budget is not
        what it reads as — under `-n auto` those 200 polls measured 2.2-3.4 s, not 2 s, because a
        loaded event loop does not hand back a 10 ms sleep in 10 ms. And the give-up was SILENT, so
        the ~100 call sites that read this as "the run finished" went on to assert on a plan still
        mid-leaf. The failure then surfaced as a lie about a node's status somewhere else entirely,
        which is why it read as flakiness rather than as a stuck queue: measured over a full suite
        run, this helper gave up 1-3 times, once on the very test that failed.

        So: budgeted by wall clock, never by poll count, and a give-up raises, naming what was still
        busy. A stuck queue must never be indistinguishable from a finished one.
        """
        deadline = time.monotonic() + timeout
        while True:
            if not self._pending and not self._running:
                return
            if time.monotonic() >= deadline:
                running = self._running_items()
                busy = ("running " + ", ".join(f"{r.session_id} ({r.run_mode})" for r in running)
                        if running else "nothing running")
                raise TimeoutError(
                    f"queue still busy after {timeout:g}s: {busy}, "
                    f"{len(self._pending)} pending "
                    f"({', '.join(w.session_id for w in self._pending) or 'none'})")
            await asyncio.sleep(0.01)

    async def _notif_source(self, item) -> str:
        """Human-readable sender label for an inbox notification (kept minimal post-org-removal)."""
        return ""

    def _safe_detect_engine(self, session, item, store) -> str:
        """Detect the target game engine for skill/tool gating. Never raises ('' = unknown)."""
        try:
            from glyph.agent.engine_detect import detect_engine, read_scope_technology
            work_cwd = (session or {}).get("working_dir") or ""
            root = str(store.project_dir) if hasattr(store, "project_dir") else ""
            tech = read_scope_technology(root, item.session_id) if root else ""
            return detect_engine(work_cwd, getattr(item, "text", "") or "", tech)
        except Exception:
            return ""

    def _session_has_tree(self, session, item, store) -> bool:
        """Does this session already have a task tree? Decides whether a run is shown the planning
        tools. Failure-safe: an error means "no tree" — the tools stay one find_tool away."""
        try:
            from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
            wd = (session or {}).get("working_dir") or ""
            base = resolve_blueprint_base(wd, str(store.project_dir), item.session_id)
            return BlueprintStore(base).has_nodes(item.session_id)
        except Exception:
            return False

    def _cpp_allowed(self, session, item, store):
        """Tri-state C++ permission for this run's files tools. Never raises (None on any error)."""
        try:
            from glyph.agent.engine_detect import (
                cpp_allowed_for, project_has_cpp, read_scope_technology, detect_engine,
            )
            work_cwd = (session or {}).get("working_dir") or ""
            root = str(store.project_dir) if hasattr(store, "project_dir") else ""
            tech = read_scope_technology(root, item.session_id) if root else ""
            # Use filesystem + scope-tech only (not item text) — the project directory is
            # authoritative; the task text describes what to do, not which engine the project is.
            engine = detect_engine(work_cwd, "", tech)
            return cpp_allowed_for(engine, tech, project_has_cpp(work_cwd))
        except Exception:
            return None

    async def _project_build_phase(self, item, store, *, advance: bool = False) -> tuple[str, str, bool]:
        """(phase, corrective_problems, ledger_active) for a forced project-build run — the
        CODE-side phase resolver. Derived entirely from on-disk state (scope file, component
        manifest, node list, requirements ledger), never persisted, so old sessions need no
        migration and a crash cannot strand a phase.

        A tree that exists but fails the plan review is reported as phase "tree" with the review's
        problems as corrective text — the model re-enters planning with the concrete gaps in front
        of it, instead of the app declaring the plan ready.

        For a ledger-backed session, a tree failing review sends it back into "tree" not only when
        every node is still untouched (`todo`) — as before this ledger existed — but on ANY tree,
        because "plan the rest" adds tasks to a project that already has progress, and those new
        tasks must cover the requirements too. Each such re-entry is checked against the ledger's
        own `tree_attempts`/`tree_error_codes` via `advance_tree_attempts` (plan_review.py): the
        cap trips ONLY when three consecutive reviews find the identical set of unresolved problems
        (by requirement/task identity, not merely by problem code) — a planner that clears one
        uncovered requirement per turn keeps changing that set and so never trips it, while one
        stuck repeating the same gaps is cut off after 3 attempts (phase "stuck", handled like
        "ready": no further LLM run).

        `advance` is what makes that cap count ATTEMPTS. This method is a pure resolver called up
        to four times in a single planning run — once before the model runs, once per nudge
        iteration, and once after the loop — and counting every call meant one run could spend the
        whole budget on a tree nobody had touched in between. Exactly one call site passes True:
        the post-nudge resolution, which is the only one that happens after the run has had all
        the turns it is going to get. Every other caller (and the run-gate path) only reads."""
        from glyph.agent.plan_phases import plan_phase
        from glyph.agent.planner import planner_phase
        from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
        from glyph.knowledge.components import ComponentStore
        from glyph.knowledge.plan_review import (
            plan_review, render_problems, uncovered_requirements, advance_tree_attempts,
        )
        from glyph.knowledge.project_spec import (
            ProjectSpec, SpecStore, advance_spec_plan_attempts, validate_spec_plan,
        )
        from glyph.knowledge.requirements import LedgerStore
        slug = item.session_id
        proj_dir = str(store.project_dir)
        scope_bp = BlueprintStore(proj_dir)
        sess = await self.db.get_session(slug)
        wd = (sess or {}).get("working_dir") or ""
        comps = ComponentStore(wd).load() if wd else []
        nodes = BlueprintStore(resolve_blueprint_base(wd, proj_dir, slug)).list_nodes(slug)
        _ss = SpecStore(proj_dir)
        _ls = LedgerStore(proj_dir)
        # ARMING: every fresh project build (no spec, no legacy ledger, no legacy scope, no tree)
        # starts on the unified ProjectSpec planner. Legacy sessions that already have a ledger or
        # scope file on disk keep working undisturbed.
        if not _ss.exists(slug) and not _ls.exists(slug) and not scope_bp.get_scope(slug) and not nodes:
            _ss.save(slug, ProjectSpec(mode="new", confirmed=False))
        if _ss.exists(slug):
            _spec = _ss.load(slug)
            if not _spec.confirmed:
                return "interview", "", False
            from glyph.agent.engine_detect import is_godot_fennara
            _fennara = is_godot_fennara(self._safe_detect_engine(sess, item, store),
                                        self._llm_settings.get("godot_backend", "both"))
            if not nodes:
                return "plan", "", False
            review = validate_spec_plan(nodes, _spec, comps or None, godot_fennara=_fennara)
            if not review.ok:
                stuck = (advance_spec_plan_attempts(_spec, review) if advance
                         else _spec.plan_attempts > 3)
                if advance:
                    _ss.save(slug, _spec)
                return ("stuck" if stuck else "plan"), render_problems(review), False
            if _spec.plan_attempts or _spec.plan_error_fp:
                _spec.plan_attempts, _spec.plan_error_fp = 0, []
                _ss.save(slug, _spec)
            return "ready", "", False
        ledger_active = _ls.exists(slug)
        _led = _ls.load(slug) if ledger_active else None
        ledger_uncovered = bool(_led and _led.confirmed and uncovered_requirements(nodes, _led))
        phase = plan_phase(scope_complete=scope_bp.scope_complete(slug),
                           has_working_dir=bool(wd),
                           components_complete=bool(comps),
                           node_count=len(nodes),
                           ledger_active=ledger_active,
                           ledger_confirmed=bool(_led and _led.confirmed),
                           ledger_uncovered=ledger_uncovered)
        problems = ""
        if phase == "ready" or (phase == "tree" and nodes):
            from glyph.agent.engine_detect import is_godot_fennara
            _fennara = is_godot_fennara(self._safe_detect_engine(sess, item, store),
                                        self._llm_settings.get("godot_backend", "both"))
            review = plan_review(nodes, scope_bp.scope_status(slug)["covered"], comps,
                                 godot_fennara=_fennara, ledger=_led if ledger_active else None)
            if not review.ok and (all(n.status == "todo" for n in nodes) or ledger_active):
                phase, problems = "tree", render_problems(review)
                if _led is not None:
                    # Read the cap on every resolution (so a run that has already tripped it
                    # short-circuits), but only ADVANCE it on a completed planning attempt.
                    stuck = (advance_tree_attempts(_led, review) if advance
                             else _led.tree_attempts > 3)
                    if advance:
                        _ls.save(slug, _led)
                    if stuck:
                        phase = "stuck"
            elif review.ok and _led is not None and (_led.tree_attempts or _led.tree_error_codes):
                # A plan that passes has nothing unresolved left to be stuck on. Without this the
                # counter survived the success, and the next planning attempt on this session —
                # "plan the rest", months later — started two-thirds of the way to cut off.
                _led.tree_attempts, _led.tree_error_codes = 0, []
                _ls.save(slug, _led)
        return phase, problems, ledger_active

    def _milestone_verifier(self, verifier_fn, bp, slug):
        """The milestone judge, as `milestone_sweep` wants it: (task, acceptance, node_id, reported).

        It reads the milestone's own `reference` off the node. `_judge_leaf` has always forwarded
        that field, but this one did not — so a container whose promise is "looks like the target
        image" was judged on the prose alone, without the file it names ever reaching the judge,
        which is the one thing the reference field exists to do."""
        async def _judge_milestone(task, acceptance, node_id, reported):
            node = bp.get_node(slug, node_id) if node_id else None
            from glyph.agent.milestones import every_task_under
            _how = (every_task_under(node, lambda nid: bp.get_node(slug, nid))
                    if node is not None else "done")
            return await verifier_fn(
                [{"role": "assistant", "content": (
                    f"Every task under this milestone is {_how}. They reported:\n"
                    + (reported or "(nothing)"))}],
                task=task,
                acceptance=("THIS IS A MILESTONE, not a single task: judge whether "
                            "its promise holds in the project as it is NOW. When the "
                            "promise is something a person would see, look at the "
                            "running app with `preview`. The promise: "
                            + (acceptance or "")),
                node_id=node_id,
                reference=getattr(node, "reference", "") or "")
        return _judge_milestone

    async def _plan_review_for(self, session_id: str) -> tuple[dict | None, list, "object"]:
        """(session, nodes, PlanReview) for a session's tree. Pure lookup + the deterministic
        review — shared by the run-plan gate and the GET endpoint so they can never disagree.

        Reaches the project's directory the same way every other engine method does — through
        `self.store_factory`, never `glyph.server`'s own `project_dir` helper, which would be a
        circular import (server imports the engine)."""
        from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
        from glyph.knowledge.components import ComponentStore
        from glyph.knowledge.plan_review import plan_review
        from glyph.knowledge.requirements import LedgerStore
        session = await self.db.get_session(session_id)
        if not session:
            return None, [], plan_review([])
        proj_dir = str(self.store_factory(session["project_id"]).project_dir)
        wd = session.get("working_dir") or ""
        bp = BlueprintStore(resolve_blueprint_base(wd, proj_dir, session_id))
        nodes = bp.list_nodes(session_id)
        scope = BlueprintStore(proj_dir).scope_status(session_id)["covered"]
        comps = ComponentStore(wd).load() if wd else []
        if comps and not await self._plan_works_in(session["project_id"], nodes, wd):
            # The components are the WORKING FOLDER's. A plan whose every task is addressed to
            # another repository builds none of them, and was told nine times that it should
            # (98947f0d: a Temporal plan for api + hive, opened in acme.example).
            comps = []
        from glyph.knowledge.project_spec import SpecStore, validate_spec_plan
        ss = SpecStore(proj_dir)
        if ss.exists(session_id):
            spec = ss.load(session_id)
            return session, nodes, validate_spec_plan(nodes, spec, comps or None)
        ls = LedgerStore(proj_dir)
        led = ls.load(session_id) if ls.exists(session_id) else None
        return session, nodes, plan_review(nodes, scope, comps, ledger=led)

    async def _plan_works_in(self, project_id: str, nodes: list, folder: str) -> bool:
        """Whether any task of the tree works in `folder`. A task without an address is taken to
        (it may — Glyph reads its repository off its checks later), and so is every task when the
        project's parts cannot be read: only a plan addressed wholly elsewhere is let off."""
        leaves = [n for n in nodes if not n.children]
        if not leaves or any(not (n.part or "").strip() for n in leaves):
            return True
        try:
            roots = {str(r.get("name") or ""): str(r.get("root_dir") or "")
                     for r in await self.db.list_parts(project_id)}
        except Exception:
            return True
        here = os.path.realpath(folder)
        return any(os.path.realpath(roots.get(n.part) or here) == here for n in leaves)

    async def request_plan_run(self, session_id: str, text: str, *, override: bool = False) -> dict:
        """The plan-run gate: queue the plan's execution, unless the tree fails review and nothing
        has waived that. Shared by the `/run-plan` endpoint and (Task 9) the chat tool, so a person
        typing "run it" and a person clicking Run get the exact same gate.

        The acceptance gate used to guard only a PRISTINE tree (every node still `todo`) — a tree
        with any progress was accepted once and stayed resumable forever, even for tasks ADDED to
        it afterwards ("plan the rest" on a built project). For a ledger-backed session that is
        wrong: new tasks must earn their own pass through review. `new_since_approval` widens the
        gate to any node the ledger has not yet seen approved, while a plain (non-ledger) session
        keeps exactly its old pristine-only behaviour.

        An `override` is the human's explicit waiver — allowed, but deliberate. Passing the gate
        (via override or a clean review) records every current node id as approved on the ledger,
        so the NEXT run's gate is scoped to whatever is added after this point."""
        from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
        from glyph.knowledge.requirements import LedgerStore
        session, nodes, review = await self._plan_review_for(session_id)
        if not session:
            return {"ok": False, "error": "no such session"}
        # Nothing to run yet. Accepting it queued an execute_plan behind the run that would write
        # the plan — or behind the chat turn that asked for one, so a third item for the session
        # (23d42a01, 2026-10-13). A plan-writing run still WAITING is not the plan either, even
        # with an older tree on disk: it is about to replace or extend it. One already running is
        # judged by what it has written: it asks "Shall I start on it?" from inside the run, and
        # Run plan pressed then must still work.
        writing = self._pending_plan_writer(session_id) is not None or (not nodes and any(
            r.session_id == session_id and r.run_mode == "normal"
            and r.force_skill in PLAN_WRITING_SKILLS and not r.finished
            for r in self._running_items()))
        if writing:
            return {"ok": False, "error": (
                "the plan is still being written — it is offered to run when it is ready, so "
                "there is nothing to run yet")}
        if not nodes:
            return {"ok": False, "error": (
                "this session has no task tree yet — plan the work first (plan_from_here, or "
                "plan_project for a whole project); the plan is offered to run once it is written")}
        proj_dir = str(self.store_factory(session["project_id"]).project_dir)
        from glyph.knowledge.project_spec import SpecStore
        ss = SpecStore(proj_dir)
        spec = ss.load(session_id) if ss.exists(session_id) else None
        ls = LedgerStore(proj_dir)
        led = ls.load(session_id) if (spec is None and ls.exists(session_id)) else None
        pristine = bool(nodes) and all(n.status == "todo" for n in nodes)
        new_since_approval = (
            (spec is not None and any(n.id not in set(spec.approved_nodes) for n in nodes))
            or (led is not None and any(n.id not in set(led.approved_nodes) for n in nodes))
        )
        scoped = bool(spec and spec.confirmed) or BlueprintStore(proj_dir).scope_complete(session_id)
        if (pristine or new_since_approval) and scoped and not review.ok and not override:
            return {"ok": False, "blocked": True, "review": review.to_dict()}
        if spec is not None:
            spec.approved_nodes = [n.id for n in nodes]
            ss.save(session_id, spec)
        elif led is not None:
            led.approved_nodes = [n.id for n in nodes]
            ls.save(session_id, led)
        queued = await self.enqueue(session_id, session["project_id"], text, run_mode="execute_plan")
        if queued is False:
            # A run of this plan is already waiting — the engine's own next round, or an earlier
            # press.
            return {"ok": True, "already_queued": True}
        if session.get("status") != "running":
            # A person asking for the plan to run is asking Glyph to try again: every milestone
            # gets its fix rounds back. Without this, a milestone handed over at the cap was only
            # judged again — the same no, the same escalation, and never another attempt to fix
            # it. The engine's own continuations never come through here, so its loop stays
            # bounded.
            wd = session.get("working_dir") or ""
            bp = BlueprintStore(resolve_blueprint_base(wd, proj_dir, session_id))
            for n in bp.list_nodes(session_id):
                if n.fix_rounds or n.handed_over:
                    fresh = bp.get_node(session_id, n.id)
                    if fresh is not None and (fresh.fix_rounds or fresh.handed_over):
                        fresh.fix_rounds, fresh.handed_over = 0, ""
                        bp.write_node(session_id, fresh)
        return {"ok": True}

    async def _prepare_ledger(self, item, store, llm) -> str:
        """Run the extraction pass once per ledger, in code, before the model's first scope turn.
        Returns what to say in chat when the pre-fill failed or some of the person's messages did
        not fit the extractor's prompt budget ("" otherwise, and on every later run — the note is
        stored on the ledger and said only once).

        Extraction is a mechanical read-and-cite job. Measured against a real reasoning model on a
        real 2193-character RTS message: with the run's own client (thinking on) it timed out at the
        old 180s bound — 0 candidates, silent fallback; with thinking off, 48s and 38 candidates, 0
        rejected. So this builds its OWN client with thinking off, exactly like `_classify_ending`'s
        `_ending_client` a few hundred lines below — never the run's own `llm`, since `_set_effort`
        on a shared object would switch the run's thinking off too. `llm` is kept as the fallback for
        when the factory hands back that same object (as test fakes do)."""
        from glyph.agent.requirements_extract import extract_requirements
        from glyph.knowledge.requirements import LedgerStore
        from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
        ls = LedgerStore(str(store.project_dir))
        led = ls.load(item.session_id)
        if led.extracted:
            return ""
        rows = await self.db.get_messages(item.session_id)
        msgs = [r.get("content") or "" for r in rows if r.get("role") == "user"]
        sess = await self.db.get_session(item.session_id)
        nodes = None
        if led.mode == "rest":
            wd = (sess or {}).get("working_dir") or ""
            nodes = BlueprintStore(resolve_blueprint_base(wd, str(store.project_dir), item.session_id)
                                   ).list_nodes(item.session_id)
        # Guarded like `_turn_recorder` above: tests build Engine via __new__ and skip __init__, so
        # a lightweight fake may have neither attribute — fall back to the run's own `llm` then.
        model_resolver = getattr(self, "model_resolver", None)
        llm_factory = getattr(self, "llm_factory", None)
        extract_llm = llm
        if callable(llm_factory):
            main_model, util_model = model_resolver(sess or {}) if callable(model_resolver) else (None, None)
            candidate = llm_factory(util_model or main_model)
            if candidate is not None:
                extract_llm = candidate
        if extract_llm is not llm:
            _set_effort(extract_llm, self._role_effort("utility", "off"))
        res = await extract_requirements(extract_llm, msgs, brief=(sess or {}).get("brief") or "",
                                         nodes=nodes)
        if res.candidates:
            ls.add(item.session_id, [dict(c, source="message", covered_by_done=c.get("done_nodes", []))
                                     for c in res.candidates])
        led = ls.load(item.session_id)
        led.extracted = True
        notes = []
        if not res.candidates:
            notes.append(
                "I could not pre-fill requirements from your messages "
                f"({res.failed}), so the questions start from scratch.")
        if res.truncated:
            notes.append(
                f"{res.truncated} of your earlier messages did not fit while pre-filling "
                "requirements, so anything you only said there is missing — please mention it "
                "again during the interview.")
        note = " ".join(notes)
        led.extraction_note = note
        ls.save(item.session_id, led)
        return note

    #: The project-build phases a run can move through, in order. Only a move FORWARD queues a run.
    _PHASE_ORDER = {"interview": 0, "plan": 1, "scope": 0, "components": 1, "tree": 2}

    async def _continue_to_next_phase(self, item, store, emit, collected, *, phase, ledger_active,
                                      confirmed_at_start) -> bool:
        """Queue the next project-build run when this one ended in a LATER phase than it started in,
        and that phase still has work for the model. True when it queued one.

        Each phase is its own run, and nothing queued the next: the instruction told the model "the
        app moves to the next phase", the model told the person so, and the session sat `done`. Twice
        on one plan: the person confirmed 70 requirements and no tree was written; then a components
        run went on to write the whole tree, the plan review rejected it (three quality goals with no
        reference, a one-task phase) and nobody was told — the model's last words were "the plan is
        written", and the Plan tab offered Run plan on a tree Run plan would refuse.

        Bounded: phases only move forward (interview → plan, or legacy scope → components → tree),
        a run that ends in the phase it started in queues nothing (the stuck notice covers that),
        and "ready"/"stuck" never queue."""
        if phase not in self._PHASE_ORDER:
            return False
        if item.stop_pressed or item.session_id in self._stop_sessions:
            return False
        if _run_failed(collected) is not None:
            return False
        if phase == "interview":
            if confirmed_at_start:
                return False
            from glyph.knowledge.project_spec import SpecStore
            if not SpecStore(str(store.project_dir)).load(item.session_id).confirmed:
                return False
            message = "📌 Project spec confirmed — designing the complete task plan next."
        elif phase == "scope":
            if not ledger_active or confirmed_at_start:
                return False
            from glyph.knowledge.requirements import LedgerStore
            if not LedgerStore(str(store.project_dir)).load(item.session_id).confirmed:
                return False
            message = "📌 Requirements confirmed — the task tree is next."
        else:
            now, problems, _ = await self._project_build_phase(item, store)
            if self._PHASE_ORDER.get(now, -1) <= self._PHASE_ORDER[phase]:
                return False
            message = ("📌 The plan review found problems in the task tree — fixing them next."
                       if now in ("tree", "plan") and problems else f"📌 Next: the {now} phase of the project build.")
        queued = await self.enqueue(item.session_id, item.project_id, "Continue the project build.",
                                    think=item.think, depth=item.depth, verify=item.verify,
                                    reasoning_effort=item.reasoning_effort,
                                    force_skill="project-build")
        if queued is False:
            return False
        item.moved_on = True
        emit(ev.Notice(message=message))
        return True

    async def _draft_scope_from_ledger(self, item, store, llm) -> None:
        """The eight dimensions, written from a CONFIRMED ledger so brief/context/ScopeCard keep
        working. Written guessed=False: they come from requirements the person confirmed."""
        from glyph.knowledge.blueprint import BlueprintStore
        from glyph.knowledge.requirements import LedgerStore
        from glyph.knowledge.scope import SCOPE_DIMENSIONS
        from glyph.knowledge.scope_draft import make_drafter
        led = LedgerStore(str(store.project_dir)).load(item.session_id)
        text = "\n".join(f"[{r.kind}] {r.text}" for r in led.requirements if r.status == "active")
        text += "\n" + "\n".join(f"{d.question} → {d.answer}" for d in led.decisions if d.answer)
        try:
            async with _offclock.bounded(SCOPE_DRAFT_TIMEOUT_S):
                drafted = await make_drafter(llm)(text)
        except Exception:
            drafted = {}
        bp = BlueprintStore(str(store.project_dir))
        for key, _label in SCOPE_DIMENSIONS:
            value = drafted.get(key)
            if value:
                bp.set_scope(item.session_id, key, value)
            else:
                bp.set_scope(item.session_id, key, "not stated — see the requirements ledger",
                             skipped=True)

    async def _plan_context(self, item, store, *, phase: str) -> str:
        """The deterministic facts block for a planning phase: recorded scope values always;
        the component manifest for the tree phase (where every component must gain a task); the
        requirements ledger for the tree phase of a ledger-backed session."""
        from glyph.knowledge.blueprint import BlueprintStore
        from glyph.knowledge.components import ComponentStore
        from glyph.knowledge.plan_context import plan_context_block
        from glyph.knowledge.requirements import LedgerStore
        if phase == "scope":
            return ""                          # nothing recorded yet worth injecting
        covered = BlueprintStore(str(store.project_dir)).scope_status(item.session_id)["covered"]
        sess = await self.db.get_session(item.session_id)
        wd = (sess or {}).get("working_dir") or ""
        comps = ComponentStore(wd).load() if wd else []
        led = None
        if phase == "tree":
            ls = LedgerStore(str(store.project_dir))
            led = ls.load(item.session_id) if ls.exists(item.session_id) else None
        return plan_context_block(covered, comps, include_components=phase == "tree", ledger=led)

    def _turn_recorder(self, session_id: str, delegation_id: str | None = None):
        """A `record_turn` callback bound to one run, or None when there is nothing to write to.

        Every model call's cost lands in `turn_metric` beside what Glyph BELIEVED it would cost.
        The pair is the point: `estimate` is the number the compaction gate and the split ratio are
        measured against, and with it stored only as a live event, "which window did that leaf have"
        was unanswerable a day later — one real diagnosis ended `unresolved` on exactly that.

        `getattr`: many tests build Engine via __new__ and skip __init__, so a read on the run path
        has to tolerate a missing db — as `persist_calib` already does at its own call site."""
        db = getattr(self, "db", None)
        if db is None or not hasattr(db, "add_turn_metric"):
            return None

        async def _record(**kw):
            await db.add_turn_metric(session_id=session_id, delegation_id=delegation_id, **kw)
        return _record

    def _context_decompose_on(self) -> bool:
        """Whether a leaf that outgrows its window is split AND decomposed into smaller subtasks.

        ONE predicate, because those are one decision. They were two, and they drifted: 8b4dc7c
        removed `not large_model_mode` (the switch the large tier replaced) from the split (below) and
        left it on the decomposer, so with that setting on, a leaf would emit ⟂SPLIT⟂ and the
        executor would find `on_over_context is None` and fall straight through to `blocked`. Every
        split became a guaranteed block. Measured: one plan stopped there overnight with 25 tasks
        still todo behind it."""
        enabled = self.auto_decompose_enabled
        return bool(enabled is not None and enabled())

    def _leaf_split_ratio(self) -> float | None:
        """The share of its window a plan leaf may use before it stops and is decomposed — or None
        to never split.

        Gated on auto-decompose alone. It used to be gated on the large tier as well, and that
        conflated two different things. The large tier means "this model is capable, drop
        the guard rails a small one needs", which is right for `auto_decompose_tree` — that one
        splits a leaf judged large by the LENGTH OF ITS TEXT, a judgement a capable model can be
        trusted to overrule. This one is measured from actual usage, and a context window is
        physics: a capable model with a 50k window can no more hold 157k tokens than a weak one.

        Measured on a real run of a large-tier model: one leaf produced 99 tool calls totalling
        ~157k tokens of output (another, 207 calls and ~261k) against a 50k window. The split never
        armed, so the run compacted from 45k and then died at 50k with nowhere left to go."""
        from glyph import config as _cfg          # local, like every other config use in this file
        return _cfg.CONTEXT_SPLIT_RATIO if self._context_decompose_on() else None

    async def _run_roots(self, item) -> list[str]:
        """Every repository a run of `item` may touch — the ones whose locks the worker holds for it:
        the session's working directory, the project's root and each registered part's root.

        A session with no folder works in the SHARED workspace (`config.DEFAULT_WORKSPACE` — every
        cron, every project without a root). That folder is
        locked like a repository, so two projects' folderless runs take turns in it as they did
        under the single worker, instead of writing the same files at once.

        Read before the run starts, the way the run itself reads them (`list_parts`, `root_dir`,
        `working_dir`). A read that fails is logged and the rest is still returned: a run is never
        refused because a lookup hiccuped. `Engine.__new__` harnesses without a database get none."""
        from glyph import config as _cfg
        roots: list[str] = []
        try:
            session = await self.db.get_session(item.session_id)
            # The folder the run works in, as `_run` resolves it: its own, or the shared workspace.
            roots.append((session or {}).get("working_dir") or _cfg.DEFAULT_WORKSPACE)
        except Exception:
            traceback.print_exc()
        try:
            project = await self.db.get_project(item.project_id)
            roots.append((project or {}).get("root_dir") or "")
        except Exception:
            traceback.print_exc()
        try:
            roots += [p.get("root_dir") or "" for p in await self.db.list_parts(item.project_id)]
        except Exception:
            traceback.print_exc()
        return [r for r in roots if r]

    async def _outstanding_roots(self, item, work_dir, store) -> list[str]:
        """Every place the git report looks: the run's folder, the project's, and every part's.

        EVERY repository the project has, not the one the run happened to be in: the failure was
        in the other one both times it happened (2026-09-20). One function, because the snapshot at
        the start and the report at the end must look at the same repositories — a repository only
        the end looked at would read as wholly the run's."""
        roots = [r for r in [work_dir, str(getattr(store, "project_dir", "") or "")] if r]
        try:
            roots += [p.get("root_dir") or "" for p in await self.db.list_parts(item.project_id)]
        except Exception:
            pass          # a project with no parts, or a store that cannot answer
        return [r for r in roots if r]

    async def _git_snapshot(self, item, work_dir, store) -> dict | None:
        """The project's repositories as the run found them — `{"roots", "state"}` — or None when
        they could not be read, which the report takes as "unknown" and never as "clean".

        The roots are frozen here. The report looks at exactly these: a repository added to the
        project mid-run has no "before", and everything already in it would read as the run's."""
        try:
            from glyph.agent.repo_state import snapshot
            roots = await self._outstanding_roots(item, work_dir, store)
            return {"roots": roots, "state": await asyncio.to_thread(snapshot, roots)}
        except Exception:
            traceback.print_exc()
            return None

    async def _report_outstanding_work(self, item, work_dir, store, collected, emit,
                                       before: dict | None = None) -> None:
        """Say what THIS run left uncommitted, unpushed, or outside every repository.

        A run reported 13/13 complete and left the change that makes the socket reach Redis
        uncommitted, in the second of two repositories — the one it had stopped thinking about
        (2026-09-20). `verification.py` already mentions uncommitted work, as an instruction to the
        model to go and look. This asks git, whose answer is free and true.

        Only what moved since `before`, the snapshot taken when the run started, and only in the
        repositories it looked at then. It used to report
        everything the repositories held at the end and title it "this run left" — and on 2026-09-23
        a benchmark run was told it left three files changed three days earlier by nobody in it.
        Dirt the run found and did not touch gets one line of its own, apart from what it left, and
        only when the run left something too: said on every run in a dirty checkout, it would be
        the wolf nobody reads. When the start is unknown (`before` is None) nothing is claimed about
        the repositories at all.

        It informs rather than blocks — two compiled CSS files nobody meant to commit are no reason
        to refuse a finished run, and a guard that cries wolf gets clicked through. Best-effort:
        the caller, `_run`'s tail, catches a failure and says so (`_tail_failed`), because
        bookkeeping must never be what breaks a run that worked."""
        from glyph.agent.repo_state import (describe, describe_already, difference, snapshot,
                                            unversioned)
        #: Only what the `files` tool wrote: those paths are explicit. Deriving paths from
        #: shell command text guesses, and a wrong name here reads as a missing file. A read or a
        #: list writes nothing — a read-only review (2026-10-09) listed `.git/refs/heads` and was
        #: told it had LEFT it, because every `files` call was taken for a write.
        written: list[str] = []
        for e in collected:
            if getattr(e, "type", None) != "tool_call_start" or getattr(e, "tool", "") != "files":
                continue
            args = _safe_args(getattr(e, "args_raw", "") or "")
            if args.get("action") not in ("write", "append", "edit"):
                continue
            path = args.get("path") or ""
            if path and os.path.isabs(path) and path not in written:
                written.append(path)
        rows, already = [], []
        if before is not None:
            after = await asyncio.to_thread(snapshot, before["roots"])
            rows, already = difference(before["state"], after)
        text = describe(rows, unversioned(written))
        if text:
            found = describe_already(already)
            if found:
                text += "\n\nAlready uncommitted before this run, and left as it was:\n" + found
            emit(ev.Notice(message="📋 Not finished in git — this run left:\n" + text))

    async def _report_left_running(self, mark: str, emit, *,
                                   project_id: str = "", session_id: str = "", cwd: str = "") -> None:
        """Ask about the programs this run started that are still running (glyph.leftovers).

        A game the agent launched through Wine to read its errors outlived the run and a Glyph
        restart for two hours, and Steam then refused the next launch as "already running"
        (2026-09-26). Nothing is stopped here: the card asks, and the person's answer stops them
        (`stop_left_running`) — a program the run started on purpose for them to use stays theirs.
        The Processes tab's background processes are left out; that tab already shows and stops
        them. Any detached survivor found here is also adopted into the Processes tab so everything
        Glyph started can be seen and stopped from one place."""
        from glyph import leftovers
        pm = getattr(self, "process_manager", None)
        skip = pm.tracked_pgids() if pm is not None and hasattr(pm, "tracked_pgids") else set()
        found = await asyncio.to_thread(leftovers.left_running, mark, skip_pgids=skip)
        if found:
            if pm is not None and hasattr(pm, "adopt_detached"):
                for p in found:
                    pid = p.get("pid")
                    if isinstance(pid, int):
                        await pm.adopt_detached(
                            pid, p.get("name") or str(pid), mark,
                            project_id=project_id, session_id=session_id, cwd=cwd,
                        )
            emit(ev.LeftRunning(id=uuid.uuid4().hex, run=mark, processes=found))

    async def stop_left_running(self, session_id: str, message_id: str, action: str) -> dict:
        """The person's answer to a left-running card: `stop` ends each listed program that still
        carries the run's mark; `keep` leaves them. Either way the card records the answer."""
        from glyph import leftovers
        row = await self.db.get_message(message_id)
        if row is None or row.get("session_id") != session_id or row.get("role") != "left_running":
            return {"ok": False, "error": "no such card"}
        card = json.loads(row.get("content") or "{}")
        if card.get("state") not in (None, "open"):
            return {"ok": True, **card}
        if action == "stop":
            pids = [int(p["pid"]) for p in card.get("processes", []) if str(p.get("pid", "")).isdigit()]
            result = await asyncio.to_thread(leftovers.stop, pids, card.get("run", ""))
            card.update(state="stopped", result=result)
        else:
            card.update(state="kept")
        await self.db.update_message(message_id, content=json.dumps(card))
        self.broadcast({"type": "left_running_update", "session_id": session_id,
                        "id": message_id, "state": card["state"], "result": card.get("result")})
        return {"ok": True, **card}

    async def _tail_failed(self, item, step: str, exc: BaseException, emit=None) -> None:
        """One step of a run's tail failed: print it, say so in the session, and let the tail go on.

        A run's tail is bookkeeping — reports, persistence, browsers, reflection, the status write.
        On 2026-09-23 two benchmark runs delivered their whole answer and were then marked `error`,
        because a lazy import in the tail raised (the server's checkout had moved to a branch that
        deleted the module) and the raise left `_run`, where the worker takes any exception to mean
        the run failed. The run had not failed; its bookkeeping had.

        `emit` while the run's events are still to be written (the tail's flush comes later and
        writes this with them, in order); without it the note is written here, because by then the
        flush has already happened and an emitted notice would live only in an open tab."""
        traceback.print_exception(type(exc), exc, exc.__traceback__)
        message = f"⚠ End of run: {step} failed — {_describe_exc(exc)}"
        try:
            if emit is not None:
                emit(ev.Notice(message=message))
                return
            self.broadcast({"type": "notice", "message": message, "session_id": item.session_id})
            await self.db.add_message(uuid.uuid4().hex, item.session_id, "note", message,
                                      seq=await self.db.next_seq(item.session_id))
        except Exception:
            traceback.print_exc()          # saying so failed too; the traceback above still stands

    #: Said at the start of a run whose server is running code older than its checkout.
    STALE_CODE_NOTICE = ("Glyph's code has changed on disk since the server started — restart "
                         "Glyph to run the new code; until then runs may fail.")

    async def _warn_if_code_changed(self, item, emit) -> None:
        """Say once, per server lifetime, that the checkout moved on since the server started.

        The server keeps what it has imported and imports the rest from whatever the checkout holds
        NOW — so a moved checkout fails a run at the first lazy import of a module the new branch
        changed or deleted (2026-09-23, `glyph.agent.offers`). A restart is the only fix; this says
        so before the failure rather than after. Best effort: no git, no notice, no error."""
        start = getattr(self, "_code_head_at_start", None)
        if not start or start == "unset" or getattr(self, "_stale_code_said", False):
            return
        try:
            from glyph.agent import code_version
            now = await asyncio.to_thread(code_version.checkout_head)
            # Asked again after the await: two projects' runs start at once, and both would say it.
            if not now or now == start or getattr(self, "_stale_code_said", False):
                return
            self._stale_code_said = True
            emit(ev.Notice(message="⚠ " + self.STALE_CODE_NOTICE))
            nid = uuid.uuid4().hex
            body = f"{self.STALE_CODE_NOTICE}\n\nStarted at {start[:12]}, the checkout is now at {now[:12]}."
            await self.db.add_notification(nid, item.project_id, "escalation", "Restart Glyph",
                                           body, item.session_id, item.area_id)
            self.broadcast({"type": "notification", "id": nid, "kind": "escalation",
                            "title": "Restart Glyph", "body": body,
                            "session_id": item.session_id, "project_id": item.project_id,
                            "source": ""})
        except Exception:
            traceback.print_exc()

    async def _load_global_tokens(self) -> None:
        """Load the all-time token totals for the "saved" meter, once per server lifetime.

        Checked again after the await: runs of two projects start at once, and the second to get
        there overwrote what the first had counted since with the stored total. There is no await
        between the second check and the writes, so exactly one run loads."""
        if self._global_loaded:
            return
        saved = await self.db.get_settings()
        if self._global_loaded:
            return
        self._global_in = int(saved.get("global_tokens_in", 0) or 0)
        self._global_out = int(saved.get("global_tokens_out", 0) or 0)
        self._global_loaded = True

    async def _end_of_run(self, session_id: str) -> None:
        """What a run must let go of, whatever ended it.

        A pause request belongs to the run it was made in: left standing, a run that ended for some
        OTHER reason would hand it to the next one, which would then stop before its first task
        having done nothing. Discarding here also covers the run that honoured it — twice costs
        nothing. Browsers go the same way, and for the same reason: they are the run's, not the
        server's."""
        for listener in list(getattr(self, "end_listeners", ())):
            try:
                await listener(session_id)
            except Exception:                           # noqa: BLE001 — a listener never stops the teardown
                pass
        await self._close_run_browsers()
        pending = getattr(self, "_pause_after_task", None)
        if pending is not None:
            pending.discard(session_id)

    async def _close_registry_browser(self, reg) -> None:
        """Close one registry's browser and forget the registry, so the run's sweep does not try
        again. Best-effort: a browser that will not close must not break its owner's teardown."""
        close = getattr(reg.get("browser"), "close", None)
        if close:
            try:
                await close()
            except Exception:
                traceback.print_exc()
        open_regs = getattr(self, "_open_registries", None)
        if open_regs is not None and reg in open_regs:
            open_regs.remove(reg)

    async def _close_run_browsers(self) -> None:
        """Close every browser this run opened — the main registry's and every sub-agent's.

        Best-effort per registry: one browser that will not close must not stop the next from being
        closed, and none of it may break the run's own teardown. A registry that never touched the
        browser has nothing to close and costs a `getattr`."""
        for reg in (getattr(self, "_open_registries", None) or []):
            close = getattr(reg.get("browser"), "close", None)
            if not close:
                continue
            try:
                await close()
            except Exception:
                traceback.print_exc()
        self._open_registries = None

    async def _run(self, item: WorkItem) -> None:
        item.started = True
        _stopped_at = getattr(self, "_stop_requested", {}).get(item.session_id, 0)
        if item.run_mode == "execute_plan" and _stopped_at > item.queued_seq:
            # Stopped after this plan run was asked for — the engine's next round, taken off the queue
            # a moment before the Stop landed. It is part of what was stopped: it does not start.
            await self.db.add_message(uuid.uuid4().hex, item.session_id, "note",
                                      "⏹ Stopped before the next round started — run the plan again "
                                      "to carry on.", seq=await self.db.next_seq(item.session_id))
            item.finished = True
            async with self._cond:
                another = (any(w.session_id == item.session_id and w.run_mode == "execute_plan"
                               for w in self._pending)
                           or item.session_id in getattr(self, "_plan_reserved", set()))
            if not another:                     # a Run plan pressed since then speaks for itself
                await self.db.set_session_status(item.session_id, "stopped")
                self.broadcast({"type": "session_status", "session_id": item.session_id,
                                "status": "stopped"})
            self._stop_sessions.discard(item.session_id)
            return
        self._open_registries = []      # see the attribute's own note; closed in this run's finally
        # A project that only just became Godot-shaped (its `project.godot` written by a prior
        # turn, possibly this run's own session) may not have a Fennara server in the live MCP
        # manager yet — provisioning at startup was a one-time snapshot. Give the manager a chance
        # to catch up before this run reaches for Godot tools. Best-effort: a provisioning problem
        # must never break the run itself.
        # getattr, not self.ensure_provisioned: several tests in test_delegation.py build an
        # Engine via `Engine.__new__(Engine)` and hand-set only the handful of attributes their
        # scenario needs, deliberately skipping most of __init__'s ~30 assignments (repo_locks,
        # context_learn, auto_decompose_enabled, etc.) — this is a long-standing, legitimate
        # fixture pattern, not an oversight to "fix" by adding one more line to each of them.
        if getattr(self, "ensure_provisioned", None) is not None:
            try:
                await self.ensure_provisioned(item.project_id)
            except Exception:
                pass
        session = await self.db.get_session(item.session_id)
        project = await self.db.get_project(item.project_id)
        # The run's system prompt, as named contributors (agent/manifest.py) — one per part the run
        # adds below, in the order it adds them, so the bill for any turn names what it is made of.
        # The loop puts `persona` first; run_task adds `memory` and `brief` last.
        base_role = (project or {}).get("role", "") or ""  # bare — utility side-calls (compress/reflect)
        manifest = Manifest()
        manifest.add("project_role", base_role)
        store = self.store_factory(item.project_id)
        disabled = await self.db.get_disabled(item.project_id)
        # The project's OWN tool/skill toggles, before engine gating or any run-kind block —
        # `facts_and_registry` needs these RAW sets to say a plugin is "switched off for this
        # project" rather than "not installed" (RunFacts.disabled_tools).
        _raw_disabled_tool = frozenset(disabled["tool"])
        _raw_disabled_skill = frozenset(disabled["skill"])
        # Engine gating: keep a Godot-only skill/tool from bleeding into a non-Godot (e.g. Unreal)
        # project — and the Unreal skill out of a Godot one. Deterministic, so the small model can't
        # drift to the wrong engine. Applied BEFORE disabled_tools is derived, so the main run AND
        # every sub-agent (which rebuild from disabled["tool"]/["skill"]) inherit it. Failure-safe.
        from glyph.agent.engine_detect import gate_for_engine, is_godot_fennara
        _engine = self._safe_detect_engine(session, item, store)
        _backend = self._llm_settings.get("godot_backend", "both")
        # `is_godot_fennara` is the entire gate for the tree phase's Fennara-only verification
        # paragraph (plan_phases.GODOT_FENNARA_VERIFICATION) — see its docstring for why that
        # comparison is a named, tested function rather than inlined here.
        _godot_fennara = is_godot_fennara(_engine, _backend)
        _gt, _gs = gate_for_engine(_engine, _backend)
        if _gt:
            disabled["tool"] = set(disabled["tool"]) | _gt
        if _gs:
            disabled["skill"] = set(disabled["skill"]) | _gs
        # Plugins whose off means absent (law 8) — e.g. the release gap in a one-repository project:
        # their on-request tools are not built at all, here or in any sub-agent, so find_tool does
        # not list them. `facts_and_registry` applies the same gate to the main registry from this
        # same `_early` (passed below), so the count is read once per run.
        _early = await early_facts(self.db, project_id=item.project_id)
        _off = plugins.gated_off(_early)
        if _off:
            disabled["tool"] = set(disabled["tool"]) | _off
        # (The engine hint and the Fennara preflight are the godot/engine_gateway plugins' words —
        # added right after the registry is built, below, still ahead of the charter.)
        disabled_tools = set(disabled["tool"])

        # Plan-mode: active only for normal chat runs (not execute_plan, not project-build).
        # Restricts the MAIN run's tools and injects a planning instruction.
        # Sub-agents (runner/runner_with_id/run_step) keep the full unrestricted tool set.
        # `preview` starts the project's dev environment: a side effect on the machine, and one a
        # run that may not act has no business causing. Planning does not need the app running.
        # (PLAN_MODE_BLOCKED is module-level — see `_run_kind_blocked_tools`, above `class Engine`.)
        plan_mode = (
            bool((session or {}).get("plan_mode"))
            and item.run_mode != "execute_plan"
            and item.force_skill != "project-build"
        )
        # A 'plan-task' run must PLAN, not start doing the work. The small model won't reliably obey a
        # "write the task tree, don't fix anything" instruction (it just starts fixing), so enforce it in
        # code: block the mutating tools and make files read-only. Surveying (read/code_search/godot
        # check/search/browser) + task_write remain, so writing the tree is the only productive move.
        # Auto-execute then runs the tree with the FULL tool set.
        _is_plan_task = item.force_skill == "plan-task" and item.run_mode != "execute_plan"
        # (PLAN_TASK_BLOCKED is module-level — see `_run_kind_blocked_tools`.)
        # A kind='github' dispatched run (issue triage/comment/fix, PR review, proactive review, and
        # the autonomous watcher) is a FOCUSED task: work directly + create issues/PRs. The interactive
        # planning tools were a foot-gun here — observed a proactive review loop on the since-removed
        # propose_plan 11× (STUCK, zero issues created). The checklist is blocked for the same reason:
        # the model just does the work. (GITHUB_BLOCKED is module-level.)
        _github_is = (session or {}).get("kind") == "github"
        # REVIEW_BLOCKED is module-level (see its definition above `class Engine`, with the full
        # reasoning) so tests can import it directly.
        _review_is = (session or {}).get("kind") == "review"
        _explore_is = (session or {}).get("kind") == "explore"
        # An investigation MAY execute. It gets the review's read-only set minus the block on
        # running things, because the question it exists to answer — "is this premise actually true
        # right now?" — is routinely settled by running one command and not by reading at all. A
        # claim that a library "always returns undefined" is three seconds of `node -e` and a
        # coin-flip of reasoning; a claim of "514 error suppressions" is one `grep` away from being
        # 514 docblock tags. Every worst finding of the day it was built for came from executing
        # something.
        #
        # `python` goes with it deliberately rather than as an oversight: `shell` can run it anyway,
        # so blocking one while allowing the other is theatre, and theatre in a permission set is
        # worse than an honest boundary.
        #
        # What still holds: `files` stays read-only (below), there is no branch and no commit, and
        # nothing here writes to GitHub. The realistic cost of a stray command is a file left in the
        # checkout — which `finalize_explore` now notices and reports rather than trusting it not to
        # happen. A fix run has had full shell in this same checkout all along; an investigation is
        # strictly the smaller risk, and it was the one thing that could not check its own claims.
        # (EXPLORE_BLOCKED is module-level.)
        # A kind='findings' run turns a review that already happened, in prose, into board items.
        # It reads and it files — the same read-only set as a review, minus the block on
        # `propose_improvements`, which is the entire point of the run. It must not edit: a run
        # asked to record what someone found has no business changing the thing they found it in.
        # (FINDINGS_BLOCKED is module-level.)
        _findings_is = (session or {}).get("kind") == "findings"
        _ideas_is = (session or {}).get("kind") == "ideas"
        # A kind='survey' run (business/survey.py, on the rhythm) runs the product checks and files
        # findings; it reads code and never writes it (SURVEY_BLOCKED, and `files` read-only below).
        _survey_is = (session or {}).get("kind") == "survey"
        # A kind='diagnose' run works out what ONE repository IS and records it. It gets the
        # ORDINARY tool set — shell and delegate included — deliberately: an earlier design gave it
        # read-only tools and built a consent apparatus around the single command it might want to
        # run, which made the agent incapable rather than judicious and protected against a risk the
        # codebase does not otherwise protect against at all: `_apply_approval_gate` (below, in this
        # same method) returns immediately whenever approve_risky is off — the default — so
        # shell.require_approval stays False and NO command is gated in a default install. One
        # setting, one behaviour, everywhere.
        # What this kind gains is `save_orientation`, registered below.
        #
        # What it LOSES is the six builtins that write GLYPH'S OWN structured artifacts into the
        # session working directory — which for this kind alone IS the user's checkout
        # (`dispatch_diagnostic_run` sets it to the part's root). §4: nothing writes to the user's
        # repositories. `task_write`/`task_decompose`/`task_next`/`task_status` resolve a
        # BlueprintStore at `<work_dir>/.glyph/` (`_BlueprintMixin._resolve_store`), and
        # `component_write`/`component_status` a ComponentStore at
        # `<work_dir>/docs/components/manifest.json` (`_ComponentMixin._components`) — two of the
        # three paths §2.1 names. The third, `docs/atlas/`, no longer exists as a write target at
        # all (the atlas that generated it is deleted); `reflect=not _diagnose_is` below still keeps
        # the whole background reflection pass — Glyph's own work, not this run's — from firing.
        # Nothing else composes a deny set for this kind: `disabled_tools` above is the project's own
        # tool toggles and nothing more, so without this line these are simply open.
        # The `.glyph/` write is the one to keep out, and the reason is that it is the quiet one:
        # `.glyph/` is gitignored (Glyph's own rule, `glyph_ignore.NESTED`, ignores everything there
        # but the repository's declarations), so `_emit_change_summary` returns early on an empty
        # `git status` and shows no card, and `undo_changes`' `git clean -fd` (no `-x`) will not
        # remove it — invisible AND un-undoable.
        # The auto-promotion guard further down (`not _diagnose_is`) triggers on a task_write having
        # ALREADY RUN, so it is the second line of defence, not the first; this is the first.
        # (glyph.improve imported here, not at module level: every other glyph.improve symbol in
        # this file is imported inside its own narrower `if`, and glyph.improve already imports
        # from glyph.agent — a module-level edge the other way is the direction that could cycle.)
        # (DIAGNOSE_BLOCKED is module-level.)
        from glyph.improve.diagnose import DIAGNOSE_KIND
        _diagnose_is = (session or {}).get("kind") == DIAGNOSE_KIND
        # Decide which server the main model lives on by ASKING, before anything below (and
        # model_resolver / build_llm, which read the listing cache this warms) makes a single-model
        # call on it. Bounded and never raising: an unreachable server just lists nothing.
        try:
            await _model_servers.main_server_id_async(self._llm_settings or {})
        except Exception:
            pass
        # The one decision of which models this run uses (agent/run_models.py). Every site below
        # reads `_models`, never a role setting, so a conversation's chosen model reaches them all.
        _models = await self._resolve_run_models(session)
        main_model, util_model = _models.main or None, _models.utility or None
        # Compaction, the behaviour bundle, the phase instruction and the tools shown follow the main
        # model's LISTED window, chosen or not — decided once, here. It used to be re-derived after the
        # context probe, so one run could be half "large", half "small".
        _large = large_tier(_models.window)
        _model_notes: list[str] = []
        _last_models = self.__dict__.setdefault("_last_run_model", {})
        _prev_model = _last_models.get(item.session_id)
        if _prev_model and _models.main and _prev_model != _models.main and not _models.fallback_note:
            _model_notes.append(f"Model → {_model_servers.plain(_models.main)}")
        if _models.main:
            _last_models[item.session_id] = _models.main

        # Planning (project-build) is decomposition-grade work — creating a detailed, well-explained
        # task tree. Run the whole planning conversation on the configured decomposition (big) model
        # when one is set, so the strong model writes the tasks; the orchestrator's main model would
        # otherwise. Setting main_model here routes the llm, context limit, and history all to it.
        #
        # Guarded by single_model: when the user has single_model on, model_resolver (above) already
        # collapsed every role onto the ONE model they picked, on purpose. Overriding main_model here
        # unconditionally used to undo that choice for plan runs specifically. build_llm honours
        # single_model separately, so inference still ran on the right model — but main_model (and
        # therefore context_resolver's context-window probe, and the history/limit derived from it)
        # silently pointed at decomposition_model instead. On a live box decomposition_model was a
        # stale, no-longer-loaded name; the context probe fell back to 32768 instead of the real
        # 262144 — an 8x underestimate that made Glyph compact far too early on exactly the runs
        # (project-build/plan-task) that most need the full window.
        # A decomposition model explicitly placed on ANOTHER model server is the one exception
        # single_model makes (model_servers.honoured_role) — build_llm honours it the same way.
        # A chosen model already IS the decomposition model (run_models), so there is nothing to swap.
        _plan_model = _models.decomposition
        if (not _models.chosen and item.force_skill in ("project-build", "plan-task")
                and await _model_servers.honoured_role_async(_plan_model, self._llm_settings)):
            main_model = _plan_model

        # The (facts, registry) this run composes from — the SAME construction `/api/plugins` uses
        # to list a session's plugins outside a run (glyph.plugins), so the two cannot disagree.
        # Passing what is already known here (`session`, `store`, the un-gated toggle sets,
        # `_engine`/`_backend`) avoids recomputing or re-reading any of it.
        # Shown: the top-level core. The run's evidence is added before its first turn, below.
        _facts, registry = await self.facts_and_registry(
            item.session_id, project_id=item.project_id, task_text=item.text, session=session,
            store=store, disabled_tool=_raw_disabled_tool, disabled_skill=_raw_disabled_skill,
            engine=_engine, backend=_backend, plan_mode=plan_mode, is_plan_task=_is_plan_task,
            early=_early, track=True)
        registry = expose_core(registry, TOP_LEVEL_CORE)
        # What this run's evidence is — gathered ONCE — and so which capabilities (glyph.plugins)
        # it has: their tools join the run's evidence below, their words join the prompt at the
        # position each one's inline code had (plugins.SLOTS). The first slot sits between the
        # project's role and the charter.
        for _n, _t in plugins.contributors(_facts, "after_role"):
            manifest.add(_n, _t)
        # The project's CHARTER — the durable mandate that steers autonomous work. It was only ever read
        # by the initiative finder and the user-test, so an ordinary chat couldn't even tell you what its
        # own project's charter said, let alone align with it. Bounded: a charter can run long, and this
        # rides in every turn's context.
        try:
            _charter = ((await self.db.get_steward(item.project_id)) or {}).get("charter") or ""
        except Exception:
            _charter = ""
        if _charter.strip():
            manifest.add("charter", "PROJECT CHARTER — the agreed mandate for this project. Align your "
                         "work with it, and treat it as the authority on what this project is for:\n"
                         + _charter.strip()[:3000])
        if (plan_mode or _is_plan_task or _review_is or _explore_is or _findings_is or _ideas_is
                or _survey_is or (session or {}).get("kind") in ("investigate", "test_pr", "hunt", "setup")):
            _files = registry.get("files")
            if _files is not None:
                _files.read_only = True
        _push_when_asking = pushes_when_asking(
            plan_mode=plan_mode, plan_task=_is_plan_task,
            kind=(session or {}).get("kind") or "")
        # The person said "not yet" / "only plan" to this session's plan: its runs are read-only by
        # intent until they say start (loop.py `_finished_with_an_optional_offer`).
        _read_only_intent = self.plan_start_is_held(item.session_id)

        if _diagnose_is:
            # Registered HERE and only here. `build_registry` takes a DENY set (server.py:544), and
            # an ordinary chat session has no deny set at all — `main_disabled` above is the
            # project's own tool toggles and nothing more — so a tool added to build_registry could
            # never be kept out of chat. Additive per-kind registration inverts that: the tool exists
            # for this run and for no other. Sub-agents rebuild from `registry_factory`, so a
            # delegated investigation cannot write either; the orchestrator records, the sub-agents
            # investigate.
            from glyph.improve.diagnose import wire_save_orientation
            from glyph.tools.save_orientation import SaveOrientationTool
            _so = SaveOrientationTool()
            if await wire_save_orientation(_so, self.db, item.project_id,
                                           (session or {}).get("part_id") or "",
                                           str(getattr(store, "project_dir", "") or ""),
                                           self.broadcast):
                registry.register(_so)

        # propose_improvements needs the db and the project_id to validate a proposal's part/category
        # and write to that project's board — wired on every sub-registry too, so a delegate/sub-agent
        # doing the actual review can also use it.
        # Its schema names the project's parts (and requires one) — read here, once, because the
        # schema is built synchronously on every turn and the parts live in the database.
        _pit_parts: list[str] | None = None
        if item.project_id:
            try:
                _pit_parts = [str(p.get("name") or "")
                              for p in await self.db.list_parts(item.project_id)] or None
            except Exception:                         # noqa: BLE001 — the schema just stays generic
                _pit_parts = None

        def _wire_propose_improvements(reg):
            pit = reg.get("propose_improvements")
            if pit is not None:
                pit.db = self.db
                pit.project_id = item.project_id
                pit.part_names = _pit_parts
                # The same local embedder: an idea the person dismissed is refused by its
                # meaning, not only its wording (improve/rejections.py).
                pit.embedder = self.embedder
                # The session's kind: a `findings` run files what the person asked to have filed,
                # which the cap on what Glyph proposes on its own does not limit
                # (improve/attention.py). Sub-agents of that run inherit it — same request.
                pit.session_kind = str((session or {}).get("kind") or "")
                # Whether anyone is there: a `normal` session is the person's chat — or autopilot's
                # Fix/Build run, marked unattended. Only the chat files over-cap items as deferred.
                pit.unattended = lambda: self.is_unattended(item.session_id)

                # The second check: a model's finding reaches the list only after a second model
                # has tried to disprove it. Its judge is a row in THIS session, stamped like a
                # verifier. The names below are bound further down this function; the checker is
                # only called once the run is under way.
                async def _checker(proposals):
                    return await self.check_findings(
                        item.project_id, proposals, session_id=item.session_id, emit=emit,
                        run_model=main_model, current_delegation=current_delegation,
                        disabled_tools=frozenset(disabled_tools), limit=limit, sub_cap=sub_cap,
                        effort=run_effort, models=_models)
                pit.checker = _checker
        _wire_propose_improvements(registry)

        # file_ideas: the project, its Glyph dir (the business picture), the embedder (a rejected
        # idea is refused by its meaning), and — for an ideas run — the rhythm it came from and a
        # fresh per-run map of what this run's searches returned, shared with the search tool, so a
        # URL is a source only when THIS run saw it say the quoted words.
        def _wire_file_ideas(reg):
            fi = reg.get("file_ideas")
            if fi is None:
                return
            fi.db = self.db
            fi.project_id = item.project_id
            fi.project_dir = str(getattr(store, "project_dir", "") or "")
            fi.session_id = item.session_id
            fi.embedder = self.embedder
            if (session or {}).get("kind") == "ideas":
                from glyph.business.ideas import rhythm_of
                fi.rhythm = rhythm_of(getattr(item, "text", "") or "")
                seen: dict = {}
                fi.seen_sources = seen
                _st = reg.get("search")
                if _st is not None:
                    _st.seen_sources = seen
        _wire_file_ideas(registry)

        # Recall tool: cross-run fallback so it can fetch full results from earlier completed
        # runs in this session (the in-run store is wired by run_agent itself).
        def _wire_recall(reg):
            rt = reg.get("recall")
            if rt is not None:
                rt.db = self.db
                rt.session_id = item.session_id
            # Same scope, same wiring: a delegation of another session is not this run's to read.
            dr = reg.get("delegation_read")
            if dr is not None:
                dr.db = self.db
                dr.session_id = item.session_id
        _wire_recall(registry)

        def _wire_brief(reg):
            bt = reg.get("brief")
            if bt is not None:
                bt.db = self.db
                bt.session_id = item.session_id
                bt.shell = reg.get("shell")
                bt.files = reg.get("files")
        _wire_brief(registry)

        def _wire_blueprint(reg):
            for name in ("scope_set", "scope_skip", "scope_status", "task_write", "task_next", "task_status", "task_decompose", "component_status", "component_write",
                        "ask_area", "req_add", "req_update", "req_drop", "area_settle", "ledger_status", "scope_confirm", "scope_skip_rest",
                        "ask_user", "update_spec", "confirm_spec", "skip_to_plan", "submit_plan",
                        "plan_project", "plan_run", "set_phase_stops", "plan_from_here", "file_findings", "keep_journey"):
                t = reg.get(name)
                if t is not None:
                    t.db = self.db
                    t.session_id = item.session_id
                    t.fallback_dir = str(store.project_dir) if hasattr(store, "project_dir") else None
                    # task_write/task_decompose/submit_plan write `checks` — wire the SAME engine
                    # already detected above (_engine) so they can refuse a raw Godot shell check.
                    if name in ("task_write", "task_decompose", "submit_plan"):
                        t.engine = _engine
                    if name == "task_write":
                        # The number in task_write's answer ("one of 4 slots"): the EXECUTION
                        # model's server, where the tasks run. Never fails the wiring.
                        try:
                            t.parallel = self._execution_slots(main_model, _models)
                        except Exception:              # noqa: BLE001
                            t.parallel = 0
            # req_add checks a requirement's quote against the person's own messages — never a
            # model's paraphrase of them.
            _ra = reg.get("req_add")
            if _ra is not None:
                async def _user_messages(_sid=item.session_id):
                    rows = await self.db.get_messages(_sid)
                    return [r.get("content") or "" for r in rows if r.get("role") == "user"]
                _ra.messages_provider = _user_messages
        _wire_blueprint(registry)

        # Driving the whole planning flow by TALKING (Task 9) — no buttons. Callbacks only, wired
        # here so they reach the MAIN registry alone: sub-agent registries are built separately
        # (`_wire_sub_interaction`), so a tool only wired here is unreachable from a sub-agent.
        _pp = registry.get("plan_project")
        if _pp is not None:
            async def _start_planning(mode, _item=item, _store=store, _session=session):
                from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
                from glyph.knowledge.requirements import LedgerStore
                # `_plan_sessions` holds a session only while `execute_plan` is actually running —
                # a plan paused at a phase stop is NOT in it, so a second `plan_project` call while
                # one is paused would otherwise sail past this check.
                if _item.session_id in self._plan_sessions:
                    return {"ok": False, "error": "a plan run is in progress"}
                proj_dir = str(_store.project_dir)
                wd = (_session or {}).get("working_dir") or ""
                bp = BlueprintStore(resolve_blueprint_base(wd, proj_dir, _item.session_id))
                nodes = bp.list_nodes(_item.session_id)
                # `mode="new"` on a tree that already has work done is destructive: it would wipe
                # an approved, extracted ledger and restart the interview on top of a live, partly-
                # executed task tree. Refuse outright rather than silently resetting state — the
                # person meant "rest" and the tool says so.
                if mode == "new" and any(n.status != "todo" for n in nodes):
                    return {"ok": False, "error": (
                        "this project is already under way — plan the rest of it instead "
                        '(mode "rest")')}
                from glyph.knowledge.project_spec import SpecStore
                ls = LedgerStore(proj_dir)
                ss = SpecStore(proj_dir)
                if ls.exists(_item.session_id) and not ss.exists(_item.session_id):
                    # Preserve legacy ledger sessions that already started on the old system.
                    led = ls.load(_item.session_id)
                    led.mode, led.confirmed, led.extracted = mode, False, False
                    ls.save(_item.session_id, led)
                else:
                    # All new plans (and existing spec-backed plans) use the unified ProjectSpec.
                    spec = ss.load(_item.session_id)
                    spec.mode, spec.confirmed, spec.skipped_rest = mode, False, False
                    ss.save(_item.session_id, spec)
                queued = await self.enqueue(_item.session_id, _item.project_id,
                                            "Continue the project build.",
                                            force_skill="project-build")
                if queued is False:
                    return {"ok": False, "error": "a plan run is already queued for this session"}
                return {"ok": True}
            _pp.start_planning = _start_planning
        # set_rhythm: the person's words are checked against their own messages, and the rhythm lands
        # in this project. Main registry only, like the planning tools above.
        _sr = registry.get("set_rhythm")
        if _sr is not None:
            async def _rhythm_messages(_sid=item.session_id):
                rows = await self.db.get_messages(_sid)
                return [r.get("content") or "" for r in rows if r.get("role") == "user"]
            _sr.db = self.db
            _sr.session_id = item.session_id
            _sr.project_id = item.project_id
            _sr.messages_provider = _rhythm_messages
        _pr = registry.get("plan_run")
        if _pr is not None:
            async def _run_plan(text, _sid=item.session_id):
                return await self.request_plan_run(_sid, text)
            _pr.run_plan = _run_plan

            async def _plan_run_messages(_sid=item.session_id):
                rows = await self.db.get_messages(_sid)
                return [r.get("content") or "" for r in rows if r.get("role") == "user"]
            _pr.messages_provider = _plan_run_messages
        _pfh = registry.get("plan_from_here")
        if _pfh is not None:
            async def _start_plan_task(text, force_skill, _item=item):
                queued = await self.enqueue(_item.session_id, _item.project_id, text,
                                            force_skill=force_skill)
                if queued is False:
                    return {"ok": False, "error": "a plan run is already queued for this session"}
                return {"ok": True}
            _pfh.start_plan_task = _start_plan_task
        _kj = registry.get("keep_journey")
        if _kj is not None:
            # The repository a kept journey belongs in — project root_dir first, else this
            # session's working directory. Deliberately the SAME resolution `server._improve_root`
            # uses to decide which root `load_journeys` reads, because a journey written anywhere
            # that reader does not look is a journey that can never be run.
            _journey_root = ((project or {}).get("root_dir")
                             or (session or {}).get("working_dir") or "")

            async def _accept_journey(_item=item, _root=_journey_root):
                from glyph.journeys.draft import journey_from_events
                from glyph.journeys.kept import save_kept_journey
                if not str(_root or "").strip():
                    return {"ok": False, "error": "this session has no project directory to keep "
                                                  "a journey in"}
                # `get_tool_events` returns the whole session, sub-agents included — filtered to
                # no `delegation_id`: a sub-agent's own exploration is not this conversation's
                # browser steps to keep.
                events = [e for e in await self.db.get_tool_events(_item.session_id)
                         if not e.get("delegation_id")]
                name = f"kept-{_item.session_id}-{int(time.time())}"
                journey, problems = journey_from_events(events, name=name)
                if not journey.steps:
                    return {"ok": False, "error": "no drivable browser steps were recorded in "
                                                   "this session to keep"}
                path = save_kept_journey(str(_root), journey)
                return {"ok": True, "path": str(path), "steps": len(journey.steps),
                        "note": f"Kept as a journey — {len(journey.steps)} step(s) saved to {path},"
                                " where Run journeys picks it up.",
                        **({"problems": problems} if problems else {})}
            _kj.accept_journey = _accept_journey

        await self._load_global_tokens()

        llm = self._llm_for(main_model, _models)
        _main_srv = getattr(llm, "server", None)
        _main_model_id = getattr(llm, "model", "") or ""
        _exec_probe = self._llm_for(_models.execution, _models) if _models.execution else llm
        _exec_srv = getattr(_exec_probe, "server", None)
        _exec_model_id = getattr(_exec_probe, "model", "") or ""
        # Warm Slipstream /router/status AND /v1/models (which caches advertised `reasoning_efforts`
        # and `vision` capabilities) on real HTTP servers before placing load / sizing slots /
        # resolving efforts, so a cold run right after a Glyph restart never falls back to shared
        # server slots or unadvertised effort guesses.
        if getattr(llm, "_client", None) is not None:
            try:
                from glyph import router_control as _rc
                _warm_servers = []
                for _s in (_main_srv, _exec_srv):
                    if (isinstance(_s, _model_servers.ModelServer)
                            and _s.base_url
                            and not any(w.id == _s.id and w.base_url == _s.base_url for w in _warm_servers)):
                        _warm_servers.append(_s)
                if _warm_servers:
                    await asyncio.gather(
                        _model_servers.list_chat_models(_warm_servers, timeout=2.0),
                        *(_rc.fetch_router_status(_s, timeout=2.0) for _s in _warm_servers),
                        return_exceptions=True,
                    )
            except Exception:                                    # noqa: BLE001
                pass
        # Where this run's orchestrator holds its sequence: other runs' branches share that pool
        # unless running a coexisting model on a disjoint Slipstream node.
        _model_servers.SERVER_LOAD.place(_main_srv, model=_main_model_id)
        # Proactively warm a stopped coexisting worker model on a disjoint Slipstream node in the
        # background so the first delegated wave does not pay a ~20s cold-start penalty.
        if (_exec_srv is not None and _exec_model_id
                and _exec_model_id.lower() != _main_model_id.lower()
                and _model_servers._server_key(_exec_srv) == _model_servers._server_key(_main_srv)):
            try:
                from glyph import router_control as _rc
                _rc.maybe_prewarm_model(_exec_srv, _exec_model_id, avoid_model=_main_model_id)
            except Exception:                                    # noqa: BLE001
                pass
        # The delegation plugin's evidence is the sub-agent's own server/model: known only now.
        # Everything that reads `_facts` for it — after_run_directives, `_run_evidence` — comes later.
        try:
            _spare = _model_servers.spare_slots(_exec_srv, model=_exec_model_id)
        except TypeError:
            _spare = _model_servers.spare_slots(_exec_srv)
        _facts = replace(_facts, spare_slots=_spare)
        # The engine owns task-vs-project; the client resolves that against role and global.
        # Kept in a local because EVERY client built later in this run needs the same answer —
        # prompt-based model routing and the execution / verification / decomposition sub-agents all
        # construct fresh clients, and a project set to `high` (or `off`) was being silently ignored
        # on all of those paths.
        run_effort = resolve_effort(item.reasoning_effort,
                                    (project or {}).get("reasoning_effort", "")) or ""
        # Workers (delegated execution / plan leaves) can optionally use a separate thinking depth
        # — e.g. high on the orchestrator, low on the worker — falling back to `run_effort`.
        worker_effort = self._role_effort(
            "execution", run_effort,
            session_override=(session or {}).get("worker_reasoning_effort", ""),
        )
        _set_effort(llm, run_effort)
        # "Do not think" no longer arrives as think=False. The composer expresses it as effort
        # `off` and leaves the legacy `think` flag at its default True (nothing in the frontend, the
        # CLI, the TUI or Electron sends `think` any more), so item.think alone can no longer tell
        # us the intent — which made loop.py's /no_think fallback unreachable. Ask the client for
        # the resolved answer: what goes on the wire is what the fallback must mirror.
        run_think = item.think and _effective_effort(llm) != "off"
        utility_llm = self.llm_factory(util_model) if util_model else llm
        self._apply_cold_start_node_hint(utility_llm, llm)

        # This run's mark: every shell it (and its sub-agents) runs carries it in the environment,
        # so at its end the programs it left running can be found however far they detached.
        _run_mark = uuid.uuid4().hex
        # Project secrets/vars → shell env (values never enter the prompt).
        project_env = await self.db.get_project_env(item.project_id)
        shell = registry.get("shell")
        if shell is not None and project_env:
            shell.env = project_env
            names = ", ".join(project_env.keys())
            manifest.add("env_vars", "Project environment variables available in the shell tool "
                         f"(use via $NAME — values are not shown to you): {names}")
        if shell is not None:
            shell.process_manager = self.process_manager
            shell._project_id = item.project_id
            shell._session_id = item.session_id
            shell.run_mark = _run_mark

        async def _improve_rc(argv, cwd):
            """Plain stdout runner for the improve hooks (branch prepare + the finalize gate)."""
            p = await asyncio.create_subprocess_exec(
                *argv, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await p.communicate()
            return (out or b"").decode("utf-8", "replace")

        # Session working directory: shell runs here by default and relative file paths
        # resolve here, so "work in this folder" just works for code tasks.
        work_dir = (session or {}).get("working_dir") or ""
        # This project's own repositories. Used twice: the working-directory note, so a multi-repo
        # solution reads as ONE boundary rather than one folder, and the shell approver, so a
        # command in a sibling part is treated as the project it is. A project with 0 or 1 parts
        # behaves exactly as before. Never costs the run — an unreadable project layer is a missing
        # note, not a failed task.
        try:
            _parts = [(str(p.get("name") or ""), str(p.get("root_dir") or ""))
                      for p in await self.db.list_parts(item.project_id)]
        except Exception:                           # noqa: BLE001
            _parts = []
        # ...EXCEPT when this run is fixing one proposal. Then the boundary is that proposal's own
        # repository, not the solution. A dependency advisory belongs to one manifest, `work_dir` is
        # already that part's root, and handing the run its siblings as equally-in-bounds is how a
        # fix for `acme-api` ended up branching, running `npm install` and committing three
        # times inside `acme.example` — mangling a lock file in a repository nobody had asked it
        # to touch, while the gate looked at the working directory and saw nothing.
        #
        # The widening exists for a CHAT session about the whole solution, where a change spanning
        # two parts is ordinary. A scoped fix is the opposite case, and scoping it back makes the
        # run behave exactly like the single-repository one it effectively is.
        _scope_part = await self._proposal_part(session)
        if _scope_part and len(_parts) > 1:
            _parts = [(n, r) for n, r in _parts if n == _scope_part] or _parts
        _part_roots = [r for _n, r in _parts if r]
        #: The same parts WITH their names, for filling a task's `part` from its checks
        #: (`backfill_parts`). Its own name: `_parts` is reused for something else further down.
        _named_parts = [(n, r) for n, r in _parts if n and r]
        #: The same parts, named, for checking the answer's citations at the end. Its own name:
        #: `_parts` is reused for something else further down this function.
        _citation_roots = [(n, r) for n, r in _parts if r]
        if not _citation_roots and work_dir:
            # No parts, but a folder the run works in: that folder is the code it cites.
            _citation_roots = [("", work_dir)]
        # Where local shell/file ops land by default. A real project folder when chosen; otherwise a
        # safe scratch workspace — NEVER the inherited backend cwd (which is the Glyph repo itself).
        from glyph import config as _cfg
        work_cwd = work_dir or _cfg.DEFAULT_WORKSPACE
        try:
            os.makedirs(work_cwd, exist_ok=True)
        except Exception:
            pass
        # Who works where in this run's repositories — the main run and every delegate it starts,
        # which since 9/10 run beside it in the same checkout (checkout_watch).
        from glyph.agent import checkout_watch as _checkout_watch
        _ledger = _checkout_watch.Ledger(_part_roots or [work_cwd])
        _process_alive = (self.process_manager.running
                          if getattr(self.process_manager, "running", None) else None)
        _main_watch = _checkout_watch.Watch(_ledger, "main", "the main run",
                                            process_alive=_process_alive)
        for _watched in ("shell", "python"):
            _wt_tool = registry.get(_watched)
            if _wt_tool is not None:
                _wt_tool.watch = _main_watch
        if shell is not None:
            shell.cwd = work_cwd
            shell.godot_fennara = _godot_fennara
            shell.godot_project = (_engine == "godot" and _backend != "cli"
                                   and bool(_godot_dirs_on_disk(work_cwd)))
        _cpp = self._cpp_allowed(session, item, store)
        # The MAIN registry is never scoped: the orchestrator plans across the whole project — only
        # the leaves that execute are bounded, each by the scope handed to `_wire_sub_shell` with its
        # own registry (a run-wide holder was read by whichever leaf wired next: two leaves launched
        # together could each be wired with the other's scope).
        files = registry.get("files")
        if files is not None:
            files.base_dir = work_cwd
            files.part_roots = _part_roots      # a sibling repo of this project is not 'outside'
            files.cpp_allowed = _cpp
            files.godot_fennara = _godot_fennara
        vision = registry.get("vision")
        if vision is not None:
            vision.base_dir = work_cwd
        _browser_main = registry.get("browser")
        if _browser_main is not None:
            _browser_main.base_dir = work_cwd   # where a download is saved, an upload chosen from
        from glyph.agent.investigate import wire_investigate
        wire_investigate(registry, session, work_cwd,
                         getattr(self, "_run_origins", {}).get(item.session_id, set()),
                         accounts=getattr(self, "_run_accounts", {}).get(item.session_id))
        from glyph.agent.desk_kinds import wire_accounts, wire_fix, wire_hunt, wire_setup, wire_test
        wire_accounts(registry, session)
        wire_setup(registry, session, work_cwd)
        wire_hunt(registry, session, work_cwd,
                  getattr(self, "_run_origins", {}).get(item.session_id, set()),
                  accounts=getattr(self, "_run_accounts", {}).get(item.session_id))
        wire_fix(registry, session, work_cwd,
                 getattr(self, "_run_origins", {}).get(item.session_id, set()))
        wire_test(registry, session, work_cwd,
                  getattr(self, "_run_origins", {}).get(item.session_id, set()),
                  accounts=getattr(self, "_run_accounts", {}).get(item.session_id))
        _py_main = registry.get("python")
        if _py_main is not None:
            _py_main.cwd = work_cwd        # else relative paths resolve against Glyph's own dir
            _py_main.session_id = item.session_id     # where its keep_copies copies are kept
        cs = registry.get("code_search")
        if cs is not None:
            cs.cwd = work_cwd
            # what `files` and the shell reach, code_search searches: a review of a four-repository
            # project refused `…/acme-render-v2/src` as "outside the working directory"
            # while the shell had just read it (session 4009c88d, 2026-10-11)
            cs.part_roots = list(_part_roots)
        # Last, because everything above points the tools at the project's folders: a desk run gets
        # its own copy and nothing of the person's (agent/desk_kinds.py).
        from glyph.agent.desk_kinds import own_copy_only
        own_copy_only(registry, session, work_cwd, list(_part_roots))
        godot = registry.get("godot")
        if godot is not None:
            godot.cwd = work_cwd
            godot.binary = self._llm_settings.get("godot_path") or None  # None → auto-detect
        # The working-dir boundary — appended to the main role AND every delegated sub-agent's
        # extra system, since the sub-agents are exactly the ones that wandered out of the folder.
        workdir_note = ""
        if work_dir:
            # A fix run puts itself on its own branch HERE, not at dispatch: the queue is serial and a
            # dispatched fix can wait hours, so a checkout done at button-press time belongs to
            # whatever ran back then. Before the checkpoint, so undo refers to the right branch.
            try:
                from glyph.improve.prepare import prepare_fix
                prep = await prepare_fix(self.db, item.session_id, work_dir, run_command=_improve_rc)
            except Exception as _e:
                prep = {"ok": False, "error": f"could not prepare the fix branch: {_e}"}
            if prep is not None and not prep.get("ok"):
                # Running on the wrong branch commits this fix onto another proposal's work. Fail the
                # run instead; the worker marks the session errored and the lease is reclaimable.
                raise RuntimeError(prep.get("error", "could not prepare the fix branch"))
            await self._capture_checkpoint(item.session_id, work_dir)  # for one-click undo
            from glyph.agent.repo_digest import project_headline
            digest = project_headline(work_dir, parts=_parts)
            if digest:
                manifest.add("project_map", "Project map (use this as a starting point — no need to "
                                            "re-survey the structure):\n" + digest)
            workdir_note = build_workdir_note(work_dir, parts=_parts)
            # Stripped: the note starts with its own blank line for the sub-agents' concatenation.
            manifest.add("workdir", workdir_note.strip())
        else:
            manifest.add("no_workdir", f"No project directory has been selected for this session. Local shell/"
                         f"file operations take place in a neutral working directory ({work_cwd}) — NEVER in Glyph's "
                         "own code or somewhere random. For server/deployment tasks you work primarily on the "
                         "remote server via ssh; only create local files where it makes sense, and only in the "
                         "working directory.")

        # (The ssh note — a remote host is a different machine — lives in `shell`'s description.)
        # The repositories as this run found them, so the end-of-run report can tell what the run
        # left from what was already there. After `prepare_fix` (a fix run's own branch, with the
        # person's work set aside) and before the run's first step.
        _git_before = await self._git_snapshot(item, work_dir, store)

        _living_plan = None
        _living_plan_base = ""
        if hasattr(store, "project_dir"):
            from glyph.knowledge.living_plan import LivingPlanStore, plan_stats as _lp_stats, resolve_plan_base
            _living_plan_base = resolve_plan_base(work_dir, str(store.project_dir))
            _living_plan = LivingPlanStore(_living_plan_base).load(item.session_id)
            _plan_tool = registry.get("plan")
            if _plan_tool is not None:
                _plan_tool.session_id = item.session_id
                _plan_tool.plan_base = _living_plan_base
                _plan_tool.work_dir = work_dir
                _plan_tool.in_plan_mode = plan_mode
                _plan_tool.on_change = lambda p, _sid=item.session_id: self.broadcast({
                    "type": "plan_updated", "session_id": _sid, "plan": p.to_dict(),
                })

        if plan_mode:
            from glyph.agent.living_plan_prompt import plan_mode_instruction
            manifest.add("plan_mode", plan_mode_instruction(
                empty_repo=self._is_empty_repo(work_dir),
                current_plan=_living_plan,
            ))
        elif (_living_plan is not None and _living_plan.approved
              and not _lp_stats(_living_plan)["all_done"]
              and item.run_mode != "execute_plan"
              and item.force_skill != "project-build"):
            from glyph.agent.living_plan_prompt import build_mode_instruction
            _w_model = _model_servers.plain(_models.execution) if _models.execution else ""
            _m_model = _model_servers.plain(_models.main) if _models.main else ""
            manifest.add("living_plan", build_mode_instruction(
                _living_plan,
                worker_model=(_w_model if _w_model and _w_model != _m_model else ""),
            ))

        # The code plugin's code_search hint goes here.
        for _n, _t in plugins.contributors(_facts, "after_workdir"):
            manifest.add(_n, _t)

        if item.deep_research:
            manifest.add("deep_research", DEEP_RESEARCH_NOTE)

        # The skills plugin's hint (only where the project or person HAS a skill of its own).
        for _n, _t in plugins.contributors(_facts, "after_research_note"):
            manifest.add(_n, _t)
        # (The recall hint is no longer here: the loop says it, once, when it first truncates a
        # result — the same moment it exposes `recall`. See loop.RECALL_NOTE.)

        def _run_evidence(reg, *, top_level: bool = True) -> list[str]:
            """What this run's own facts say a registry of it will need from its first turn — for
            the main run, every sub-agent and research sub-question alike. Per registry because the
            Fennara adapters are named in each one. Anything else is one `find_tool` away.
            `top_level=False` (a sub-agent, a plan leaf, a research sub-question) leaves out the
            plugins that are the top-level run's alone (`Plugin.top_level_only`: memory).

            The capabilities' part is the active plugins' (glyph.plugins); what stays here is the
            run-KIND rules — what a review, an investigation or a GitHub dispatch IS."""
            names: list[str] = plugins.evidence_tools(reg, _facts, top_level=top_level)
            # A reading run (session kind review/explore/findings — the same `kind` that picks
            # their deny sets above) reads code and LOOKS at the app; a findings run files with
            # propose_improvements, which review/explore deny, so for them exposing it is a no-op.
            if _review_is or _explore_is or _findings_is:
                names += ["propose_improvements", "preview", "code_search"]
            if _explore_is:                   # its directive (improve/dispatch.py) checks premises by
                names += ["search", "python"]  # searching and by running one command
            if _ideas_is:                     # its task (business/ideas.py) names exactly these
                names += ["business_picture", "search", "file_ideas"]
            if _survey_is:                    # its task (business/survey.py) names exactly these
                names += ["product_check", "code_search", "propose_improvements", "business_picture"]
            if _diagnose_is:                  # its directive (improve/diagnose.py) surveys with it
                names.append("code_search")
            if _github_is:                    # a dispatched GitHub run's whole job is the github tool
                names.append("github")
            if top_level and plan_mode:
                names += ["plan", "clarify", "code_search", "search"]
            elif top_level and _living_plan is not None:
                names.append("plan")
                if _living_plan.approved:
                    names.append("delegate")
                    from glyph.agent.living_plan_prompt import plan_needs_browser
                    if plan_needs_browser(_living_plan):
                        names += ["browser", "vision"]
            return names

        def _verifier_evidence(reg) -> list[str]:
            # What the active plugins give a judge (a Godot judge: the project's own Fennara tools).
            return plugins.evidence_tools(reg, _facts, verifier=True)

        collected: list = []
        # A screen that opens this session mid-run reads what is not written yet from here
        # (glyph/live.py). Opened before the first emit, so nothing the run says is in neither place.
        _live_view.begin(item.session_id)
        _seqs: list[int] = []   # the hub's seq for each entry of `collected`, by the same index
        current_delegation = DelegationSlot()   # per task: concurrent sub-agents each stamp their own
        # Serialises every timeline position this run takes: `next_seq` reads MAX(seq) + 1, so two
        # writers taking one at once were handed the same position — two sub-agents registering, or
        # a sub-agent registering while a flush writes. One lock for the delegation rows AND the
        # flush (`flush_persist`), so neither can take the other's. FIFO, so the concurrent
        # delegates of one turn take their places in the order the model asked for them.
        _flush_lock = asyncio.Lock()
        # Deep research persists its report incrementally (one row, updated each round) so a
        # hang/crash never loses the whole run. _persist then skips the final report event to
        # avoid a duplicate, and re-stamps this row's seq so it stays last in the timeline.
        report_state = {"id": None}

        # §1.3: this run works in the background while the user is on the Integrations panel. The
        # only meaningful asymmetry against a person running the commands themselves is that they
        # cannot see it — so its commands and its conclusions go to that panel's feed as they happen.
        _narrate = None
        if _diagnose_is:
            from glyph.improve.diagnose import narrator
            _narrate = narrator(item.project_id, self.broadcast)

        _shot_seen = [False]

        #: Whether a run boundary for THIS run — not one of its sub-agents — has gone out. The
        #: "thinking…" line is the session's `running` flag, and only a run_finished with no
        #: delegation_id clears it. `run_agent` emits its own; `execute_plan` is called instead of
        #: `run_agent` and emits none, so a finished task tree kept the light on for ever.
        _announced_end = [False]

        def emit(event):
            # The time is known HERE and nowhere later: a whole run is persisted in one loop after
            # it ends, so a row stamped at write time carries the persist instant instead of its
            # own. 7,063 actions across 63 times on one real session, 655 in the same second.
            if hasattr(event, "at") and getattr(event, "at", "skip") is None:
                object.__setattr__(event, "at", time.time())
            if getattr(event, "type", None) == "token_usage":  # accumulate the all-time meter
                self._global_in += getattr(event, "prompt", 0)
                self._global_out += getattr(event, "completion", 0)
            if current_delegation["id"] and hasattr(event, "delegation_id") and \
                    getattr(event, "delegation_id", "skip") is None:
                object.__setattr__(event, "delegation_id", current_delegation["id"])
            data = event.model_dump()
            data["session_id"] = item.session_id
            if current_delegation["actor"]:
                data["actor"] = current_delegation["actor"]
            if data.get("type") in ("run_finished", "run_error") and not data.get("delegation_id"):
                _announced_end[0] = True   # the run said so itself; the finally must not repeat it
            collected.append(event)
            try:
                self.broadcast(data)
            finally:
                _seqs.append(data.get("seq", 0))   # kept aligned with `collected` even if a socket raised
            # A step that took a screenshot is written to disk NOW rather than at the task boundary:
            # a task can run two hours, and until it ends its images live only in the browser — a
            # refresh lost three of them. After the RESULT, never at the screenshot itself, because
            # _persist holds the image in a local and attaches it to the next result. Scheduled
            # rather than awaited: emit is synchronous, and flush_persist serialises itself.
            _t = data.get("type")
            if _t == "screenshot":
                _shot_seen[0] = True
            elif should_flush_now(_t or "", shot_seen=_shot_seen[0]):
                if _t != "delegation_complete":
                    _shot_seen[0] = False
                try:
                    asyncio.get_running_loop().create_task(flush_persist())
                except RuntimeError:
                    pass          # no loop (a test calling emit directly): the boundary still writes
            if _narrate is not None:
                _narrate(data)
            # Remember prompts that await a user response, so a refresh can re-show them (the run is
            # still blocking on the answer; the prompt must not vanish).
            if data.get("type") in _PROMPT_EVENT_TYPES and hasattr(self.approvals, "note_prompt"):
                self.approvals.note_prompt(data)

        # Before any of the run's own rows: why this run answers in another voice than the last.
        for _note in _model_notes:
            emit(ev.Notice(message=_note))

        def _tell_the_session(message: str) -> bool:
            # A browser's word for the person (it fell back to a headless browser, and why) goes on
            # this session's bus as a Notice of the RUN — not of whichever sub-agent's browser hit it,
            # whose thread is collapsed. Synchronous: nothing else can emit between the swap and back.
            saved = (current_delegation["id"], current_delegation["actor"])
            current_delegation["id"] = current_delegation["actor"] = None
            try:
                emit(ev.Notice(message=message))
            finally:
                current_delegation["id"], current_delegation["actor"] = saved
            return True
        # Every browser this run opens — its own, each sub-agent's, a preview's, a verifier's —
        # inherits this (a ContextVar is copied into the tasks the run spawns). Cleared at the end.
        _browser_container.announcer.set(_tell_the_session)

        _persist_idx = [0]  # how many of `collected` are already written to the DB
        # A step's arguments, from its start until its result is written. A flush is scheduled from
        # emit and takes whatever has been collected when it runs, so a step's start and its result
        # can land in different batches — and the row was then written with no command at all.
        _start_args: dict[str, str] = {}
        # What each delegation has streamed and not yet written, carried the same way (_persist).
        _streams: dict = {"draft": {}, "reasoning": {}}

        async def flush_persist():
            """Persist newly-collected events since the last flush — so a LONG run (especially an
            execute_plan paused on a blocked task) rehydrates its progress on refresh, not only when the
            whole run finally returns. Flushed at safe boundaries (a completed leaf / a block) where no
            turn is mid-stream. Safe for any run: if never called mid-run, the finally flushes everything."""
            # Serialised: a screenshot flush is SCHEDULED from `emit` rather than awaited in
            # line, so two can overlap — and _persist reads next_seq from the database, which two
            # interleaved calls would hand the same position.
            async with _flush_lock, _live_view.lock(item.session_id):
                start = _persist_idx[0]
                new = collected[start:]
                if not new:
                    return
                _persist_idx[0] = len(collected)
                try:
                    await self._persist(item.session_id, new, start_args=_start_args,
                                        streams=_streams)
                except Exception:
                    traceback.print_exc()
                else:
                    # Only a write that landed moves the line: a failed one leaves its events where
                    # a joiner can still see them.
                    _live_view.persisted(item.session_id, max(_seqs[start:_persist_idx[0]], default=0))

        # A message the person types while this run works is written after what the run has done
        # so far (`user_said` flushes through this); dropped with the mailbox (`settle_interjections`).
        if getattr(self, "_flushers", None) is None:
            self._flushers = {}
        self._flushers[item.session_id] = flush_persist

        # Project build: CODE decides which phase this run is in and injects ONLY that phase's
        # instruction. The model no longer self-diagnoses its phase from prose — that is how a 14B
        # once read "one thing per run" as "one task_write" and shipped a one-node plan. The phase
        # is never persisted; it is derived from disk state on every run.
        await self._warn_if_code_changed(item, emit)

        _pb_phase = None       # set for project-build runs; the nudge loop below keys on it
        _pb_problems = ""
        _pb_ledger_active = False
        _pb_spec_active = False
        _pb_confirmed_at_start = False   # only a run that CONFIRMS the spec/requirements starts the next phase
        if item.force_skill == "project-build" and hasattr(store, "project_dir"):
            from glyph.agent.plan_phases import phase_instruction, phase_notice
            from glyph.agent.planner import lock_planner_registry, planner_instruction, planner_notice
            from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
            from glyph.knowledge.plan_review import plan_summary
            from glyph.knowledge.project_spec import (
                SpecStore, spec_context_block, spec_plan_summary, spec_to_brief,
            )
            from glyph.knowledge.requirements import LedgerStore
            _pb_phase, _pb_problems, _pb_ledger_active = await self._project_build_phase(item, store)
            _pb_spec_active = SpecStore(str(store.project_dir)).exists(item.session_id)
            if _pb_spec_active:
                _spec_now = SpecStore(str(store.project_dir)).load(item.session_id)
                _pb_confirmed_at_start = bool(_spec_now.confirmed)
                _sp_tool = registry.get("submit_plan")
                if _sp_tool is not None:
                    _sp_tool.godot_fennara = _godot_fennara
                if _pb_phase == "plan":
                    _spec_brief = spec_to_brief(_spec_now)
                    if _spec_brief and _spec_brief != ((session or {}).get("brief") or "").strip():
                        try:
                            await self.db.set_session_brief(item.session_id, _spec_brief)
                            session = await self.db.get_session(item.session_id) or session
                        except Exception:
                            pass
                if _pb_phase in ("ready", "stuck"):
                    if _pb_phase == "stuck":
                        emit(ev.AssistantMessageComplete(
                            content="I could not write a plan that covers every agreed item after 3 "
                                    "attempts. What is still missing:\n\n" + _pb_problems))
                    else:
                        _sess_ready = await self.db.get_session(item.session_id)
                        _wd_ready = (_sess_ready or {}).get("working_dir") or ""
                        _nodes_ready = BlueprintStore(
                            resolve_blueprint_base(_wd_ready, str(store.project_dir), item.session_id)
                        ).list_nodes(item.session_id)
                        emit(ev.AssistantMessageComplete(
                            content=spec_plan_summary(_nodes_ready, _spec_now) + "\n\nSay when to run it."))
                    await flush_persist()
                    await self.db.set_session_status(item.session_id, "done")
                    self.broadcast({"type": "session_status", "session_id": item.session_id,
                                    "status": "done"})
                    self._run_ended(item.session_id, item.project_id, "done",
                                    stopped=item.stop_pressed or item.session_id in self._stop_sessions,
                                    reason="stuck" if _pb_phase == "stuck" else "plan_review")
                    return
                manifest.add("plan_phase", planner_instruction(
                    _pb_phase, problems=_pb_problems, godot_fennara=_godot_fennara))
                _wd_now = ((await self.db.get_session(item.session_id)) or {}).get("working_dir") or ""
                _existing_nodes = BlueprintStore(
                    resolve_blueprint_base(_wd_now, str(store.project_dir), item.session_id)
                ).list_nodes(item.session_id)
                if _pb_phase == "plan" or _spec_now.goal or _spec_now.items:
                    manifest.add("plan_context", spec_context_block(
                        _spec_now, existing_nodes=_existing_nodes))
                emit(ev.Notice(message="📌 " + planner_notice(_pb_phase)))
            else:
                # Legacy ledger / 8-dimension project build path
                if _pb_phase == "scope" and _pb_ledger_active:
                    _note = await self._prepare_ledger(item, store, llm)
                    if _note:
                        emit(ev.Notice(message=_note))
                if _pb_ledger_active:
                    _led_now = LedgerStore(str(store.project_dir)).load(item.session_id)
                    _pb_confirmed_at_start = bool(_led_now.confirmed)
                    if _led_now.confirmed and not BlueprintStore(str(store.project_dir)).scope_complete(item.session_id):
                        await self._draft_scope_from_ledger(item, store, llm)
                        _pb_phase, _pb_problems, _pb_ledger_active = await self._project_build_phase(item, store)
                if _pb_phase in ("ready", "stuck"):
                    if _pb_phase == "stuck":
                        emit(ev.AssistantMessageComplete(
                            content="I could not write a plan that covers every requirement after 3 "
                                    "attempts. What is still missing:\n\n" + _pb_problems))
                    elif _pb_ledger_active:
                        _led_ready = LedgerStore(str(store.project_dir)).load(item.session_id)
                        _sess_ready = await self.db.get_session(item.session_id)
                        _wd_ready = (_sess_ready or {}).get("working_dir") or ""
                        _nodes_ready = BlueprintStore(
                            resolve_blueprint_base(_wd_ready, str(store.project_dir), item.session_id)
                        ).list_nodes(item.session_id)
                        emit(ev.AssistantMessageComplete(
                            content=plan_summary(_nodes_ready, _led_ready) + "\n\nSay when to run it."))
                    else:
                        emit(ev.Notice(message="✅ " + phase_notice("ready")
                                               + " — review the tree and click Run the plan."))
                    await flush_persist()
                    await self.db.set_session_status(item.session_id, "done")
                    self.broadcast({"type": "session_status", "session_id": item.session_id,
                                    "status": "done"})
                    self._run_ended(item.session_id, item.project_id, "done",
                                    stopped=item.stop_pressed or item.session_id in self._stop_sessions,
                                    reason="stuck" if _pb_phase == "stuck" else "plan_review")
                    return
                manifest.add("plan_phase",
                             phase_instruction(_pb_phase,
                                               large_model=_large,
                                               problems=_pb_problems,
                                               godot_fennara=_godot_fennara,
                                               ledger=_pb_ledger_active))
                _ctx = await self._plan_context(item, store, phase=_pb_phase)
                manifest.add("plan_context", _ctx)
                emit(ev.Notice(message="📌 " + phase_notice(_pb_phase)))
        # /skill: the user explicitly chose a skill — inject its full procedure so the agent
        # follows it deterministically (no reliance on the model listing/loading it itself).
        elif item.force_skill:
            chosen = next((s for s in store.list_skills()
                           if _slug(s.name) == item.force_skill and s.name not in disabled["skill"]),
                          None)
            if chosen:
                manifest.add("forced_skill", f"The user has explicitly chosen a skill you MUST follow for "
                                             f"this task: {chosen.name}\n\n{chosen.body}")
                emit(ev.Notice(message=f"📌 Following selected skill: {chosen.name}"))
            else:
                emit(ev.Notice(message=f"⚠️ Unknown skill \"{item.force_skill}\""
                                       " — running the task normally."))

        # The main run's evidence, applied before its first turn. The whole planning surface is
        # shown when the run is a project-build phase or the session already has a task tree. Plan
        # mode and plan-task are asked only to WRITE a tree after investigating, so they get the
        # task_* tools and the two they investigate with — not the interview and ledger (~2,600
        # tokens of schemas their text never mentions).
        _evidence = _run_evidence(registry)
        if _pb_phase is not None or self._session_has_tree(session, item, store):
            _evidence += planning_tool_names(registry.names())
        if plan_mode or _is_plan_task:
            _evidence += [n for n in registry.names() if n.startswith("task_")]
            _evidence += ["code_search", "search"]
        if hasattr(registry, "activate_tools"):
            registry.activate_tools(_evidence)
        # Hard phase isolation for the unified ProjectSpec planner: register ONLY this phase's
        # planner tools (so plain chats pay zero tokens for them in find_tool), wire their context,
        # REMOVE every tool outside the active phase's allow-list, and lock `files` read-only.
        if _pb_spec_active and _pb_phase in ("interview", "plan"):
            from glyph.agent.planner import lock_planner_registry
            from glyph.builtin.planner_tools import (
                AskUserTool, ConfirmSpecTool, SkipToPlanTool, SubmitPlanTool, UpdateSpecTool,
            )
            _phase_tools = (
                [AskUserTool(), UpdateSpecTool(), ConfirmSpecTool(), SkipToPlanTool()]
                if _pb_phase == "interview" else [SubmitPlanTool()]
            )
            for _pt in _phase_tools:
                if registry.get(_pt.name) is None:
                    registry.register(_pt)
                _pt_reg = registry.get(_pt.name)
                if _pt_reg is not None:
                    _pt_reg.db = self.db
                    _pt_reg.session_id = item.session_id
                    _pt_reg.fallback_dir = str(store.project_dir) if hasattr(store, "project_dir") else None
                    if _pt.name == "submit_plan":
                        _pt_reg.engine = _engine
                        _pt_reg.godot_fennara = _godot_fennara
            lock_planner_registry(registry, _pb_phase)

        # The plugins' directives that follow the plan phase / chosen skill.
        for _n, _t in plugins.contributors(_facts, "after_run_directives"):
            manifest.add(_n, _t)

        # Skills tool: on-demand procedure loading. Wired with the store + disabled set so the
        # model can list/load procedures; loading touches last_used + surfaces a live event.
        def _wire_skills(reg):
            sk = reg.get("skills")
            if sk is None:
                return
            sk.store = store
            sk.disabled = set(disabled["skill"])
            sk.registry = reg          # a loaded skill's cited tools are shown to this run

            def _on_load(s):
                try:
                    store.touch_skill(s.name, s.tier)
                except Exception:
                    pass
                emit(ev.KnowledgeUsed(skills=[s.name], memory=0))
            sk.on_load = _on_load
        _wire_skills(registry)

        # Blueprint task tools: wire emit so mutations broadcast blueprint_updated.
        # Scope tools: wire emit so mutations broadcast scope_updated.
        # Done here (after emit is defined), not in _wire_blueprint (which runs before emit).
        def _wire_blueprint_emit(reg):
            for name in ("task_write", "task_status", "task_decompose", "scope_set", "scope_skip",
                         "ask_user", "update_spec", "confirm_spec", "skip_to_plan", "submit_plan"):
                t = reg.get(name)
                if t is not None:
                    t.emit = emit
        _wire_blueprint_emit(registry)
        # A conversation run that starts a task of the plan hands the plan to the plan runner at its
        # end, instead of doing the task in its own thread (TaskStatusTool.hand_over).
        _plan_handover = [False]
        _ts = registry.get("task_status")
        if _ts is not None and item.run_mode != "execute_plan":
            _ts.hand_over = lambda: _plan_handover.__setitem__(0, True)
            if _pb_phase is not None:
                _ts.planning_only = True

        # MCP trust gate: wire an approver onto the gateway + pinned adapters so an UNTRUSTED server's
        # tool call routes through the approval prompt (trusted servers run freely). Per-run because the
        # approver closes over this run's emit + the approval manager.
        def _wire_mcp(reg, emit_fn):
            from glyph.agent.mcp_gate import make_mcp_approver
            mgr = None
            targets = []
            for name in reg.names():
                t = reg.get(name)
                if getattr(t, "_manager", None) is not None:
                    mgr = mgr or t._manager
                if hasattr(t, "_approver"):
                    targets.append(t)
            if mgr is None or not targets:
                return
            approver = make_mcp_approver(
                mgr, self.approvals, emit_fn,
                unattended=lambda gate, what: (_unattended_gate(gate, what)
                                               if self.is_unattended(item.session_id) else None))
            for t in targets:
                t._approver = approver
        _wire_mcp(registry, emit)

        # Clarify + escalate are normal interactions (not risky-gates). Define the callbacks
        # ONCE here so the SAME ones can be wired into sub-agent registries too — otherwise a
        # delegated sub-agent gets "not available" and is stranded.
        async def asker(question: str, options=None, multi: bool = False,
                        extra: dict | None = None) -> str:
            if self.is_unattended(item.session_id):
                # No card, no wait: `clarify` has no timeout by design (a person may be in a
                # meeting), so asking here is the shift stopping. Hand back the honest answer and
                # let the run decide on its own evidence — and say what it assumed.
                emit(ev.Notice(message=f"⚙ No one is watching this run, so it answered its own "
                                       f"question and carried on: {question[:200]}"))
                _qs = (extra or {}).get("questions")
                if _qs:
                    # ask_area needs a usable card submission, not the generic clarify answer —
                    # take every question's own recommendation, exactly as the person would if
                    # they clicked through the recommended defaults.
                    return json.dumps({"answers": [{"question": q["question"], "answer": q["recommended"]}
                                                    for q in _qs]})
                if extra and "confirm_default" in extra:
                    # scope_confirm: with nobody there to click a button, answer this run's own
                    # summary — same reasoning as every other gate answered on unattended's own
                    # evidence, and the only way the interview ends without a person watching.
                    return str(extra["confirm_default"])
                return str(UNATTENDED_ANSWERS["clarify_requested"])
            cid = uuid.uuid4().hex
            emit(ev.ClarifyRequested(id=cid, question=question, options=options or [], multi=multi,
                                     **(extra or {})))
            if self.approvals is None:
                return ""
            # "I'm waiting for you" must be as loud as "done" — but only when the user is actually
            # away: a present user mid-scoping answers within the grace window and gets no ping.
            fut = asyncio.ensure_future(self.approvals.request(cid))
            done_set, _ = await asyncio.wait({fut}, timeout=_ATTENTION_GRACE)
            if not done_set:
                try:
                    await notifier("Waiting for your answer", question[:300])
                except Exception:
                    pass
            ans = await fut
            return ans if isinstance(ans, str) else ""

        async def notifier(title: str, detail: str) -> None:
            nid = uuid.uuid4().hex
            src = await self._notif_source(item)
            await self.db.add_notification(nid, item.project_id, "escalation", title, detail,
                                           item.session_id, item.area_id, source=src)
            self.broadcast({"type": "notification", "id": nid, "kind": "escalation",
                            "title": title, "body": detail, "session_id": item.session_id,
                            "project_id": item.project_id, "source": src})

        def _wire_sub_interaction(reg):
            # Computer use's other door: the shell and python drive no app on the screen without
            # the person's per-command yes (every registry — main and sub-agent alike).
            _gui = self._gui_approver(item.session_id, str((session or {}).get("kind") or ""), emit,
                                      delegation=current_delegation)
            for _n in ("shell", "python"):
                _t = reg.get(_n)
                if _t is not None and hasattr(_t, "gui_approver"):
                    _t.gui_approver = _gui
            c = reg.get("clarify")
            if c is not None and self.approvals is not None:
                c.asker = asker
            for _n in ("ask_area", "scope_confirm", "ask_user", "confirm_spec"):
                _t = reg.get(_n)
                if _t is not None and self.approvals is not None:
                    _t.asker = asker
            e = reg.get("escalate")
            if e is not None:
                e.notifier = notifier
            # release_gap: the project's parts (db + project_id), its Glyph dir (where the answer to
            # "which part is the website" is remembered), and the one question it may ask. Wired
            # here because this runs for EVERY registry the run builds — main and sub-agent alike.
            rg = reg.get("release_gap")
            if rg is not None:
                rg.db = self.db
                rg.project_id = item.project_id
                rg.project_dir = str(getattr(store, "project_dir", "") or "")
                rg.asker = _asker_unless_unattended if self.approvals is not None else None
                # Read when the tool runs, not now: nobody-watching can change mid-run, and the
                # window (`limit`, resolved further down) may be corrected by the loop.
                rg.unattended = lambda: self.is_unattended(item.session_id)
                rg.context_limit = lambda: self._limit_for(main_model, limit)
            # business_picture: the same project context, plus a reading client of its own with
            # thinking off (a mechanical read-and-cite pass, like _prepare_ledger's) and the run's
            # own search providers.
            bpt = reg.get("business_picture")
            if bpt is not None:
                bpt.db = self.db
                bpt.project_id = item.project_id
                bpt.project_dir = str(getattr(store, "project_dir", "") or "")
                bpt.extraction_llm = _picture_reader
                _search = reg.get("search")
                bpt.providers = list(getattr(_search, "providers", None) or []) if _search is not None else None
                # Through the same guard as release gap: nobody watching → an empty answer, never
                # the unattended stand-in reply stored as what the person said (final review I3).
                bpt.asker = _asker_unless_unattended if self.approvals is not None else None
                bpt.session_id = item.session_id
                bpt.unattended = lambda: self.is_unattended(item.session_id)
                bpt.context_limit = lambda: self._limit_for(main_model, limit)

            # product_check: the server's runner (the same code each Improve button calls), who is
            # watching — read when it runs, because a user test is refused with nobody there — and
            # the person's own messages, so a quote is shown as theirs only when they said it. A
            # plain cron's run (kind `scheduled`) stays attended for its gates, but nobody reads it:
            # for a product check it counts as nobody watching (final review M4).
            pc = reg.get("product_check")
            if pc is not None:
                pc.project_id = item.project_id
                pc.runner = getattr(self, "product_checks", None)
                _pc_kind = str((session or {}).get("kind") or "")
                pc.unattended = lambda: (self.is_unattended(item.session_id)
                                         or _pc_kind == "scheduled")

                async def _pc_messages(_sid=item.session_id):
                    rows = await self.db.get_messages(_sid)
                    return [r.get("content") or "" for r in rows if r.get("role") == "user"]
                pc.messages_provider = _pc_messages

            # whole_system: the same wiring — its Glyph dir (gap list, remembered "leave it out"),
            # the one question it may ask, and who is watching. A gap-list change is announced so
            # an open Overview refreshes.
            ws = reg.get("whole_system")
            if ws is not None:
                ws.project_dir = str(getattr(store, "project_dir", "") or "")
                # A review/explore/findings/diagnose run judges or surveys; it has no business asking
                # the person anything (the same reason ask_area/scope_confirm are blocked there).
                ws.asker = (_asker_unless_unattended
                            if self.approvals is not None and not (
                                _review_is or _explore_is or _findings_is or _diagnose_is)
                            else None)
                ws.unattended = lambda: self.is_unattended(item.session_id)
                ws.on_gaps_change = lambda pid: self.broadcast({"type": "gaps_updated",
                                                                "project_id": pid})

        def _picture_reader():
            """A client of its own with thinking off — never the run's `llm` (setting effort on a
            shared object would switch the run's own thinking off)."""
            c = self.llm_factory(util_model or main_model) if callable(self.llm_factory) else None
            if c is None or c is llm:
                return c
            _set_effort(c, self._role_effort("utility", "off"))
            return c

        async def _asker_unless_unattended(question: str, options=None) -> str:
            # Nobody watching: say so with an empty answer — the tool then reports it could not
            # decide, instead of remembering an unattended run's stand-in reply as the person's.
            if self.is_unattended(item.session_id):
                return ""
            return await asker(question, options)

        _wire_sub_interaction(registry)

        # sudo password: asked once per machine per session, then fed to sudo via stdin in the
        # shell tool. Defined unconditionally (returns None when there's no approvals channel) so
        # EVERY shell — main and every sub-agent — can use it. The real work is `_password_for`,
        # which is reachable from a test; this closure only binds the session and the emitter.
        async def password_provider(force: bool, key: str = "sudo",
                                    prompt: str = "sudo password required"):
            return await self._password_for(item.session_id, emit, force, key, prompt)

        # Stay-in-the-project gate for the files tool: touching a path OUTSIDE the working dir asks
        # the user first (auto-approve mode skips it). Returns False (deny) if there's no one to ask.
        def _unattended_gate(gate: str, what: str) -> bool:
            """Answer one gate for a run nobody is watching — and SAY SO in the run's own timeline.

            A prompt is never emitted on this path: the card would offer buttons for a decision
            already made, and read as "this run is waiting" when it is not. The Notice is the
            record instead, so a shift that approved something can be read back afterwards."""
            return answer_unattended(emit, gate, what)

        # Computer use: the MAIN registry only (sub-agents never have the tool, D6).
        self._wire_computer(registry, session_id=item.session_id,
                            kind=str((session or {}).get("kind") or ""), emit=emit)

        async def files_approver(path: str, action: str) -> bool:
            if self.is_auto_approved(item.session_id):
                return True
            if self.is_unattended(item.session_id):
                return _unattended_gate("files_outside", f"{action} {path}")
            if self.approvals is None:
                return False
            return bool(await self._ask_approval(
                item.session_id, emit, f"files {action} outside the project directory: {path}",
                delegation=current_delegation))

        from glyph.agent.github_gate import make_github_approver, make_push_guard
        _push_guard = make_push_guard(self._repo_manager)
        github_approver = make_github_approver(
            db=self.db, approvals=self.approvals, emit=emit,
            is_auto_approved=lambda: self.is_auto_approved(item.session_id),
            unattended=lambda gate, what: (_unattended_gate(gate, what)
                                           if self.is_unattended(item.session_id) else None),
            is_unattended=lambda: self.is_unattended(item.session_id))

        def _apply_approval_gate(reg, cwd=None, roots=None):
            # "Boss approves" mode: gate risky shell/python commands behind user approval.
            # Applied to BOTH the main registry and every sub-agent registry so that delegated
            # sub-agents cannot bypass the gate — fixing a real security hole.
            # `cwd`/`roots`: the folder a command counts as confined to — the run's own unless a
            # sub-agent works elsewhere (its worktree, on a branch of its own), where the person's
            # checkout is OUTSIDE.
            if not (self.approvals and self.approval_required and self.approval_required()):
                return
            gate_dir = work_dir if cwd is None else cwd
            gate_roots = _part_roots if roots is None else roots
            sh = reg.get("shell")
            if sh is not None:
                sh.require_approval = True

                async def approver(command: str) -> bool:
                    if self.is_auto_approved(item.session_id):
                        return True
                    # A risky command that only touches the project folder is reversible (checkpoint/
                    # undo) and is usually part of the task — don't nag. Anything that can reach
                    # outside the project / escalate still needs the user's OK.
                    if auto_approved_dir(command, gate_dir, gate_roots):
                        return True
                    if self.is_unattended(item.session_id):
                        return _unattended_gate("shell", command)
                    return await self._ask_approval(item.session_id, emit, command,
                                                    delegation=current_delegation)

                sh.approver = approver

            # Python is arbitrary code → gated, BUT a snippet with no dangerous vectors that only
            # touches the project folder is reversible (checkpoint/undo) and needn't nag.
            py = reg.get("python")
            if py is not None:
                py.require_approval = True

                async def py_approver(code: str) -> bool:
                    if self.is_auto_approved(item.session_id):
                        return True
                    from glyph.tools.shell import confined_python
                    if gate_dir and confined_python(code, gate_dir):
                        return True
                    if self.is_unattended(item.session_id):
                        return _unattended_gate("python", code)
                    return bool(await self._ask_approval(item.session_id, emit,
                                                         f"python: {code[:200]}",
                                                         delegation=current_delegation))

                py.approver = py_approver

        def _wire_sub_shell(reg, cwd=None, roots=None, scope=None, *,
                            hard_write_boundary: bool = False):
            # Give a sub-agent's shell the same run-scoped wiring as the main shell — the sudo
            # password_provider AND the safe working dir, so a sub-agent never falls back to the
            # backend's own cwd (the Glyph repo) and pollutes/edits Glyph itself.
            # `cwd`/`roots`: where this sub-agent works and what it is confined to — the run's own
            # unless given (a branch's worktree, so its shell, files and approvals all stay there).
            # `scope`: the component scope of THIS sub-agent (a plan leaf's), None for every other.
            sub_cwd = work_cwd if cwd is None else cwd
            wire_roots = _part_roots if roots is None else roots
            sh = reg.get("shell")
            if sh is not None:
                sh.password_provider = password_provider
                sh.process_manager = self.process_manager
                sh._project_id = item.project_id
                sh._session_id = item.session_id
                sh.run_mark = _run_mark
                sh.cwd = sub_cwd
                if project_env:
                    sh.env = project_env
                sh.component_scope = scope    # always assign — see the files note below
                sh.component_approver = files_approver
                sh.push_guard = _push_guard   # a shell `git push` never merges around an open PR
                sh.godot_fennara = _godot_fennara
                sh.godot_project = (_engine == "godot" and _backend != "cli"
                                    and bool(_godot_dirs_on_disk(sub_cwd)))
            py = reg.get("python")
            if py is not None:
                # unconditional: without a cwd, a snippet's relative paths resolve against the
                # BACKEND process's dir — Glyph's own repo. The approval gate used to set this,
                # which silently left every sub-agent unconfined when boss-mode was off.
                py.cwd = sub_cwd
                py.session_id = item.session_id
            fl = reg.get("files")
            if fl is not None:
                fl.base_dir = sub_cwd
                fl.part_roots = wire_roots
                fl.cpp_allowed = _cpp
                fl.godot_fennara = _godot_fennara
                fl.approver = files_approver
                fl.hard_write_boundary = bool(hard_write_boundary)
                # Component scope is owned HERE and nowhere else — _wire_sub_shell runs for every
                # sub-registry (delegate, plan leaf, verifier, improve), so this is the single choke
                # point. Always ASSIGN, including None: a scope left over from a plan leaf leaking
                # into a delegate or improve run would be a silent, very confusing restriction.
                fl.component_scope = scope
            gt = reg.get("github")
            if gt is not None:
                gt.manager = self._repo_manager()
                gt.approver = github_approver
            vz = reg.get("vision")
            if vz is not None:
                vz.base_dir = sub_cwd
                vz.approver = files_approver
            bz = reg.get("browser")
            if bz is not None:
                bz.base_dir = sub_cwd       # where a download is saved, an upload chosen from
            csr = reg.get("code_search")
            if csr is not None:
                csr.cwd = sub_cwd
                # the project's other repositories may be searched by absolute path, as `files`
                # may read them — a verifier has to be able to find work done in a sibling
                csr.part_roots = list(wire_roots or [])
                csr.component_scope = scope   # always assign — see the files note above
            gd = reg.get("godot")
            if gd is not None:
                gd.cwd = sub_cwd
                gd.binary = self._llm_settings.get("godot_path") or None
            _apply_approval_gate(reg, cwd, roots)

        if shell is not None:
            shell.password_provider = password_provider
            shell.push_guard = _push_guard  # a shell `git push` never merges around an open PR
        if files is not None:
            files.approver = files_approver
        if vision is not None:
            # assigned here, not at the base_dir wiring above: files_approver is a local defined
            # further down this function, so touching it earlier is an UnboundLocalError
            vision.approver = files_approver

        gh_tool = registry.get("github")
        if gh_tool is not None:
            gh_tool.manager = self._repo_manager()
            gh_tool.approver = github_approver
            # So an omitted slug means "the repository I am working in". A session on a multi-repo
            # project is scoped to one part, and a part IS a repository — without this the model
            # had to name `owner__name` on every call and could only get it by listing repos first.
            gh_tool.base_dir = work_cwd

        _apply_approval_gate(registry)

        # User message and title were persisted in enqueue; fetch prior for history-build.
        prior = await self.db.get_messages(item.session_id)
        # The user row this item answers: the carried snapshot (agent/carried.py) is filed against it.
        _answered_uid = next((m["id"] for m in reversed(prior)
                              if m["role"] == "user" and not m.get("delegation_id")), None)
        _carried_saved = False      # whether this item saved what the next run starts from

        await self.db.set_session_status(item.session_id, "running")
        self.broadcast({"type": "session_status", "session_id": item.session_id,
                        "status": "running"})

        limit = self.context_limit
        self.clear_corrected_windows()   # a correction belongs to the run that observed it
        if self.context_resolver:
            try:
                # The resolver weighs the user's pin, any learned ceiling and a live probe against
                # each other and returns one number. It is the ONLY place that decides — applying
                # `_ctx_override` on top again would be a second cache of the same fact, and the
                # two went out of step exactly when it mattered (a ceiling cleared in one lived on
                # in the other until the process restarted).
                limit = await self.context_resolver(main_model)
            except Exception:
                emit(ev.Notice(
                    message=f"⚠️ Could not detect the model's context window; using {limit} as a fallback."
                ))
        else:
            learned = (getattr(self, "_ctx_override", None) or {}).get(main_model)
            if learned and learned < limit:
                # No resolver (embedded/test use): a window the provider itself named when it
                # refused a prompt beats what it advertises.
                limit = learned
        # What this model handles well, below its window (agent/context_budget.py): the gates of every
        # run below measure against it; `limit` stays the window the server holds.
        _budget = _context_budget(_model_servers.plain(main_model or ""), limit)
        _main_answered = self._on_model_answered

        # Step cap for this run: <= 0 means "no cap, keep going until done" — which is the default,
        # because tool calls are the work and there is no volume at which work becomes too much.
        # What still stops a run going nowhere, checked against the code: a call repeated verbatim
        # is skipped and eventually aborts the run (REPEAT_NUDGE/TOTAL/ABORT), the same call three
        # times in a row draws the read-loop nudge, a call that keeps FAILING the same way draws the
        # no-progress nudge, and turns that produce nothing at all trip the unproductive breaker.
        # Every one of them keys on repetition or failure — a run making NEW, SUCCEEDING, useless
        # calls trips none, and is bounded only by the context window and the person's Stop button.
        # The quiet-stretch Notice in the loop tells them when that may be happening. Sub-agents
        # (delegate + the verifier) inherit the SAME cap — the verifier's before/after
        # comparison needs room, and the loop's own guards (repeat-abort, read-loop nudge,
        # wrap-up nudge) prevent runaways without a hard step count.
        step_cap = self.step_limit() if self.step_limit else self.max_steps
        sub_cap = step_cap

        def _sub_manifest(sub_role: str, brief: str, playbook_block: str, prior: str,
                          workdir: str | None = None, branch_note: str = "") -> Manifest:
            """A delegated sub-agent's prompt, by name: the role it is handed, the project's memory
            and brief, the working-dir boundary (sub-agents are the ones that wandered; the ssh
            note travels in `shell`'s description), its playbook, what earlier sub-tasks found, and the rule that its final
            message IS the result. Both runners build theirs here, so they cannot drift apart."""
            from glyph.agent.context import add_project_context
            m = Manifest()
            m.add("sub_role", sub_role)
            add_project_context(m, store, brief, disabled["skill"])
            # Stripped where the text carries its own leading blank line for string concatenation.
            m.add("workdir", (workdir if workdir is not None else workdir_note).strip())
            m.add("branch_worktree", branch_note)
            m.add("playbook", playbook_block)
            m.add("prior_work", prior)
            m.add("delegation_result", DELEGATION_RESULT_NOTE.strip())
            return m

        # Sub-agent runner: a fresh nested agent loop with a sub-registry that EXCLUDES
        # delegate, so it cannot recurse. Defined unconditionally; only its assignment to the
        # `delegate` tool is gated.
        def _playbook_label(playbook: str | None) -> str:
            """The playbook a sub-agent runs, as clients label it ("research", "implement"); "" for
            a plain sub-agent or a name that is not a playbook (it then runs plain)."""
            name = (playbook or "").strip().lower()
            return name if name in PLAYBOOKS else ""

        async def _through_cancel(coro) -> None:
            """Run a bookkeeping write to the end whatever cancels the task that asked for it —
            shielded, and waited for through every further cancel — then pass the cancel on. A
            delegation's row and its outcome are what its line on screen says; a Stop landing in
            the middle of either write left the line `running` with no end."""
            write = asyncio.ensure_future(coro)
            again = False
            while not write.done():
                try:
                    await asyncio.shield(write)
                except asyncio.CancelledError:
                    again = True
            if again:
                raise asyncio.CancelledError
            write.result()

        async def _record_cancelled(did: str, before=None, landing=None, finished=None,
                                    slot=None) -> None:
            """A sub-agent cancelled before it finished: by Stop (the loop cancels a concurrent
            turn's branches), or its run going away. The row must not say `running` for ever — the
            panel then shows a sub-agent still working, a lie the user cannot check.

            Awaited from an `except CancelledError`, so a SECOND cancel — Stop's, then the run's
            own as it leaves the turn — would land in the middle of the write and lose it. Shielded,
            and waited for through any further cancel (then passed on): the record is written, and
            written before the branch ends — so the run's tail never reads the row before it."""
            async def _write() -> None:
                stopped = item.session_id in self._stop_sessions
                status = "stopped" if stopped else "error"
                text = ("Stopped before the sub-task finished." if stopped
                        else "The sub-task was cancelled before it finished.")
                if landing is not None and landing():
                    # It had finished: the Stop came in the middle of its landing, which ran to
                    # its end. "Before it finished" over work now on the person's branch is a lie.
                    text = _worktrees.STOPPED_WHILE_LANDING
                elif stopped and finished is not None and finished():
                    # Finished, and waiting its turn to land when the Stop came.
                    text = STOPPED_BEFORE_LANDING
                if before is not None:
                    # A branch's sub-agent: what became of its work (kept on its branch, or — a
                    # Stop that arrived while it was landing — where it landed), inside the same
                    # shielded write, so the row that says it stopped also says where the work is.
                    extra = await before()
                    if extra:
                        text = f"{text} {extra}"
                if slot is not None:
                    # …and the call's result says the same (the loop reads it off the slot).
                    slot.stopped_text = text
                await self.db.set_delegation_result(did, status, text)
                emit(ev.DelegationComplete(id=did, ok=False, result=text, status=status))
            await _through_cancel(_write())

        async def _shielded(coro):
            """`_through_cancel`, for a step whose answer is needed: run it to its end whatever
            cancels the caller, return what it returned — or, if a cancel arrived meanwhile, raise
            that cancel now that the step is done. A landing half-way through a cherry-pick, or a
            commit half-made, is worse than one that finished."""
            step = asyncio.ensure_future(coro)
            again = False
            while not step.done():
                try:
                    await asyncio.shield(step)
                except asyncio.CancelledError:
                    again = True
            if again:
                raise asyncio.CancelledError
            return step.result()

        async def _branch_worktree(did: str):
            """(worktree, the sub-agent's working dir in it) for a branch call keyed by `did`: off
            the checkout's HEAD, under Glyph's data dir. The working dir is the run's own folder's
            place in the worktree (the run may work in a sub-folder of its repository)."""
            proc = await asyncio.create_subprocess_exec(
                "git", "rev-parse", "--show-toplevel", cwd=work_dir,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await proc.communicate()
            top = (out or b"").decode("utf-8", "replace").strip() or work_dir
            wt = await _worktrees.prepare(top, did, Path(_cfg.GLYPH_HOME))
            rel = os.path.relpath(os.path.realpath(work_dir), os.path.realpath(top))
            return wt, (wt.path if rel in (".", "") else os.path.join(wt.path, rel))

        def _branch_subject(subtask: str) -> str:
            """The commit Glyph makes of a sub-agent's uncommitted work: the task's first line."""
            first = next((ln.strip() for ln in (subtask or "").splitlines() if ln.strip()), "")
            return (first or "Sub-agent work")[:72]

        def _branch_keeper(wt, did: str, subject: str):
            """`(bstate, keep_work)` for a sub-agent on a branch — a delegate of a concurrent turn or
            a plan leaf. `bstate` says what became of the branch's work, decided once: `keep` its
            branch (work that did not land), and `line` — what the result says about it.
            `keep_work()` is for a branch ending without landing (stopped, failed, cancelled):
            commit what the sub-agent left, keep the branch if that makes any commit, and say where
            it is. With no worktree, both are inert. `wt` may be a plan leaf's `Copy`: then every
            repository of it is committed, and the line names the ones holding work."""
            bstate = {"resolved": False, "keep": False, "line": ""}

            async def _keep_copy() -> str:
                if not bstate["resolved"]:
                    bstate["resolved"] = True
                    trees = _trees(wt)
                    try:
                        got = await _worktrees.collect_copy(wt, subject, f"Glyph-Subagent: {did}")
                        holding = [t for t in trees if got.get(t.repo)]
                    except Exception:                     # noqa: BLE001 — keep what is committed
                        holding = []
                        for t in trees:
                            try:
                                if await _worktrees.has_work(t):
                                    holding.append(t)
                            except Exception:             # noqa: BLE001 — unsure: say it may be
                                holding.append(t)
                    bstate["keep"] = bool(holding)
                    bstate["line"] = (f"Did not land; the work is on {_kept_where(wt, holding)}"
                                      if holding else "No changes")
                return bstate["line"] + "." if bstate["line"] else ""

            async def _keep_work() -> str:
                if wt is None:
                    return ""
                if isinstance(wt, _worktrees.Copy):
                    return await _keep_copy()
                if not bstate["resolved"]:
                    bstate["resolved"] = True
                    try:
                        shas = await _worktrees.collect(wt, subject, f"Glyph-Subagent: {did}")
                    except Exception:                     # noqa: BLE001 — keep what is committed
                        shas = [None] if await _worktrees.has_work(wt) else []
                    bstate["keep"] = bool(shas)
                    bstate["line"] = (f"Did not land; the work is on branch {wt.branch}"
                                      if shas else "No changes")
                return bstate["line"] + "." if bstate["line"] else ""

            return bstate, _keep_work

        async def _close_branch(wt, bstate: dict, keep_work) -> None:
            """Remove a branch's worktree, whatever cancels the caller: what it left is committed
            first, and its branch is kept iff it holds work that did not land."""
            async def _cleanup() -> None:
                if not bstate["resolved"]:
                    await keep_work()
                if isinstance(wt, _worktrees.Copy):
                    # each repository's branch is kept only where it holds commits
                    await _worktrees.discard_copy(wt, keep_branches=bstate["keep"])
                    return
                await _worktrees.discard(wt, keep_branch=bstate["keep"])
            await _through_cancel(_cleanup())

        async def runner(subtask: str, playbook: str | None = None, *, cap: bool = True) -> str:
            """A delegate call. One the loop launched as a BRANCH of a concurrent turn (it handed
            this task a landing slot) runs on a branch of its own, in its own worktree, and lands
            in the order the model asked (`_delegate_run`); any other runs as it always has."""
            slot = _worktrees.take_landing_slot()
            if slot is not None and is_read_only_playbook(playbook):
                slot.done()                 # a reader never branches (the loop never hands one)
                slot = None
            if slot is None:
                return await _delegate_run(subtask, playbook, cap=cap)
            try:
                return await _delegate_run(subtask, playbook, cap=cap, slot=slot)
            finally:
                slot.done()                 # however it ended, the next branch may land

        async def _delegate_run(subtask: str, playbook: str | None = None, *, cap: bool = True,
                                slot=None) -> str:
            # A fresh sub-agent that isolates a subtask in its own context (drill-in via the
            # delegation_id tag). Generic — runs with the project role + tools (no recursion).
            # An optional playbook prepends a mode-specific instruction block; a read-only one
            # (research) also gets a registry that cannot write — see lock_read_only.
            did = uuid.uuid4().hex
            # The `delegate` call this runs inside: its line and this sub-agent's are one line.
            from glyph.agent import progress as _progress
            call_id = _progress.call_id.get() or ""
            # seq puts the sub-agent's line where it happened in the conversation; without one it
            # sorts below everything ever said in the session.
            async with _flush_lock:
                await self.db.add_delegation(did, item.session_id, None, subtask,
                                             seq=await self.db.next_seq(item.session_id),
                                             playbook=_playbook_label(playbook), call_id=call_id)
            # A branch: its own worktree, prepared before anything is wired, so every tool of the
            # sub-agent (files, code_search, shell, python, the approval gate) points at it.
            wt = None
            sub_cwd, sub_roots = work_dir, _part_roots
            if slot is not None:
                try:
                    wt, sub_cwd = await _branch_worktree(did)
                except asyncio.CancelledError:
                    emit(ev.DelegationStarted(id=did, employee="", task=subtask,
                                              playbook=_playbook_label(playbook), call_id=call_id))
                    await _record_cancelled(did)
                    raise
                except Exception as exc:                  # noqa: BLE001 — its own result, not a crash
                    text = f"delegation failed: could not prepare a worktree for it: {exc}"
                    emit(ev.DelegationStarted(id=did, employee="", task=subtask,
                                              playbook=_playbook_label(playbook), call_id=call_id))
                    await self.db.set_delegation_result(did, "error", text)
                    emit(ev.DelegationComplete(id=did, ok=False, result=text, status="error"))
                    return text
                sub_roots = [wt.path]
                slot.branch = wt.branch
                await self.db.set_delegation_branch(did, wt.branch)
            bstate, _keep_work = _branch_keeper(wt, did, _branch_subject(subtask))
            try:
                return await _delegate_body(subtask, playbook, cap, did, slot, wt, sub_cwd,
                                            sub_roots, bstate, _keep_work, call_id)
            finally:
                if wt is not None:
                    await _close_branch(wt, bstate, _keep_work)

        async def _delegate_body(subtask, playbook, cap, did, slot, wt, sub_cwd, sub_roots,
                                 bstate, _keep_work, call_id="") -> str:
            _branch_kw = ({"before": _keep_work, "landing": lambda: bstate.get("landing", False),
                           "finished": lambda: bstate.get("finished", False), "slot": slot}
                          if wt is not None else {})
            try:
                sub_registry = self._registry_for(store, set(disabled["tool"]) | SUB_AGENT_DISABLED, item.project_id)
                # A playbook names the tools its mode starts with (research → search, browser …).
                expose_core(sub_registry, SUB_AGENT_CORE,
                            _run_evidence(sub_registry, top_level=False) + list(playbook_tools(playbook)))
                _wire_propose_improvements(sub_registry)
                _wire_skills(sub_registry)
                _wire_recall(sub_registry)
                # cwd + sudo password_provider + process_manager + env — a branch's all in its worktree
                if wt is not None:
                    _wire_sub_shell(sub_registry, sub_cwd, sub_roots, scope=None,
                                    hard_write_boundary=True)
                else:
                    _wire_sub_shell(sub_registry, scope=None)
                _wire_sub_interaction(sub_registry)  # clarify/escalate reach the user from sub-agents too
                if sub_cwd:  # sub-agents inherit the session's working directory (a branch: its worktree)
                    _sub_files = sub_registry.get("files")
                    if _sub_files is not None:
                        _sub_files.base_dir = sub_cwd
                        _sub_files.part_roots = sub_roots
                        _sub_files.cpp_allowed = _cpp
                        _sub_files.godot_fennara = _godot_fennara
                    _sub_cs = sub_registry.get("code_search")
                    if _sub_cs is not None:
                        _sub_cs.cwd = sub_cwd
                sess = await self.db.get_session(item.session_id)
                cur_brief = _brief_in_force(work_dir, (sess or {}).get("brief") or "")
                sub_role = (project or {}).get("role", "") or ""
                from glyph.agent.playbooks import playbook_text
                pb = playbook_text(playbook)
                # What the session's earlier sub-tasks concluded. Their findings travel forward; the
                # parent conversation still does not. Without this a "collect the findings" sub-task
                # was dispatched with no findings and wrote its report from nothing.
                from glyph.agent.prior_work import block_budget, prior_work_block
                _prior = prior_work_block(await self.db.list_delegations(item.session_id),
                                          current_id=did, max_chars=block_budget(limit))
            except asyncio.CancelledError:
                # Its row exists, so its line has to — but an end with no start is a line no
                # client has, so say it started first, then how it ended.
                emit(ev.DelegationStarted(id=did, employee="", task=subtask,
                                          playbook=_playbook_label(playbook),
                                          branch=wt.branch if wt is not None else None,
                                          call_id=call_id))
                await _record_cancelled(did, **_branch_kw)
                raise
            # Sub-agents inherit the working-dir boundary too — they're the ones that wandered. A
            # branch's boundary is its worktree, and it is told what that worktree lacks.
            if wt is not None:
                sub_manifest = _sub_manifest(sub_role, cur_brief, pb, _prior,
                                             workdir=build_workdir_note(sub_cwd),
                                             branch_note=branch_worktree_note(sub_cwd, wt.branch))
            else:
                sub_manifest = _sub_manifest(sub_role, cur_brief, pb, _prior)

            emit(ev.DelegationStarted(id=did, employee="", task=subtask,
                                      playbook=_playbook_label(playbook),
                                      branch=wt.branch if wt is not None else None,
                                      call_id=call_id))
            captured: list[str] = []
            errored: list[str] = []

            def sub_emit(ev_obj):
                t = getattr(ev_obj, "type", None)
                if t == "assistant_message_complete":
                    captured.append(ev_obj.content)
                elif t == "run_error":
                    errored.append(getattr(ev_obj, "message", "error"))
                emit(ev_obj)

            from glyph.agent.loop import run_agent
            current_delegation["id"] = did
            current_delegation["actor"] = ""
            # Model-tiering: delegated execution runs on the configured execution model when set,
            # while the orchestrator keeps its (planning) model; empty = the same llm as now.
            sub_llm = self._llm_for(_models.execution, _models) if _models.execution else llm
            self._apply_cold_start_node_hint(sub_llm, llm)
            # Delegated execution worker: honours worker_reasoning_effort (session > global) or
            # inherits the parent run's effort. Client is freshly built, so re-apply every time.
            _set_effort(sub_llm, worker_effort)
            _wire_mcp(sub_registry, sub_emit)
            if is_read_only_playbook(playbook):
                lock_read_only(sub_registry)
            elif is_report_only_playbook(playbook):
                lock_report_only(sub_registry)
            # Its commands go into the run's ledger; a review's are checked against git.
            sub_watch = _checkout_watch.Watch(_ledger, did, (subtask.strip().splitlines() or
                                                             ["sub-task"])[0],
                                              report_only=is_report_only_playbook(playbook),
                                              process_alive=_process_alive)
            for _watched in ("shell", "python"):
                _wt_tool = sub_registry.get(_watched)
                if _wt_tool is not None:
                    _wt_tool.watch = sub_watch
            await sub_watch.start()
            try:
                # An execution model on another server runs with its own window, not the main model's.
                _sub_window, _sub_key = await self._window_for_client(sub_llm, main_model, limit)
                _sub_server = getattr(sub_llm, "server", None)
                _answered = self._on_model_answered
                # While it runs it holds a sequence on its server/model: other runs' slot counts see it.
                with _model_servers.SERVER_LOAD.branch(_sub_server,
                                                       model=getattr(sub_llm, "model", "") or ""):
                    await run_agent(subtask, sub_llm, sub_registry, sub_emit,
                                    manifest=sub_manifest, max_steps=sub_cap,
                                    context_limit=_sub_window, model=_sub_key,
                                    history=None,  # delegated sub-agents get fresh context (brief + task only) — not the parent conversation
                                    should_stop=lambda: item.session_id in self._stop_sessions,
                                    persist_calib=self.db.set_ctx_calib,
                                    record_turn=self._turn_recorder(item.session_id, did),
                                    on_context_overflow=self._learn_context_window,
                                    on_model_answered=_answered,
                                    large_model=_large,
                                    context_budget=_context_budget(_sub_key, _sub_window))
            except Exception as exc:  # run_agent shouldn't raise, but never crash the parent task
                errored.append(f"delegation failed: {exc}")
            except asyncio.CancelledError:
                # Cancelled mid-run — the tool timeout used to do this at 180s, and Stop does it to
                # the concurrent delegates of one turn. Record what actually happened, then let the
                # cancellation continue.
                await _record_cancelled(did, **_branch_kw)
                raise
            finally:
                current_delegation["id"] = None
                current_delegation["actor"] = None
                # Close THIS sub-agent's browser now, not at the end of the run. The run's own
                # teardown is the backstop that guarantees nothing leaks, but a 33-task plan is ONE
                # run: waiting for it would hold a headful Chromium per browser-using task, hours
                # apart, all at once. A sub-agent that never opened one closes nothing.
                await self._close_registry_browser(sub_registry)
                _ledger.close_actor(did)    # its background processes stop counting, however it ended
            _status, result = delegation_outcome(captured, errored)
            _watch_line = await sub_watch.close()
            if _watch_line:
                # Said by code, not the sub-agent: a review that changed the checkout — even one
                # that put it back — is named in the report the orchestrator reads, and to the person.
                result = f"{result}\n\n{_watch_line}" if result else _watch_line
                emit(ev.Notice(message=_watch_line))
            ok = _status == "done"
            if result.startswith(_cfg.STUCK_SENTINEL):
                # A stuck sub-agent returned the control sentinel. Surface it to the orchestrator as a
                # FAILED delegation with a clean explanation (never the raw marker) so it reacts sensibly
                # instead of treating the marker as a successful result. (The execute_plan path uses
                # runner_with_id, which keeps the raw sentinel so the executor can block the leaf.)
                ok = False
                _status = "error"
                result = "The sub-task got stuck in a loop and was stopped before completing."
            if wt is not None:
                # A branch: commit what it left, wait its turn, land — and say how that went.
                bstate["finished"] = ok
                try:
                    line = await _land_branch(subtask, did, slot, wt, ok, bstate)
                except asyncio.CancelledError:
                    await _record_cancelled(did, **_branch_kw)
                    raise
                result = f"{result}\n\n{line}" if result else line
                if bstate.get("keep"):
                    # Its work did not land: not `done`, whatever the sub-agent said. The line in
                    # the conversation read done (a tick) over work that is not on the branch.
                    ok = False
                    _status = "stopped" if item.session_id in self._stop_sessions else "error"
                if slot is not None:
                    # Its result is decided. A Stop that reaches this task from here on (the row's
                    # write, the worktree's removal) must not turn it into a bare "stopped" in the
                    # model's transcript while the row says what really happened.
                    slot.stopped_text = _cap_delegation_result(result, did, self._limit_for(main_model, limit)) if cap else result

            async def _finish() -> None:
                await self.db.set_delegation_result(did, _status, result)
                emit(ev.DelegationComplete(id=did, ok=ok, result=result, status=_status))
            # The outcome is decided (a branch's may have landed): the row and the event are written
            # whatever cancels now. Cut off by a Stop, the line said `running` until a reload, and no
            # completion was ever sent — a branch's and a plain delegate's alike.
            await _through_cancel(_finish())
            # The row and the event carry the whole thing; only the orchestrator's copy is capped.
            if not cap:
                return result
            capped = _cap_delegation_result(result, did, self._limit_for(main_model, limit))
            if capped is not result and hasattr(registry, "activate_tools"):
                # The cut copy tells the orchestrator to call delegation_read — so show it the tool,
                # the same way a truncated tool result shows `recall`.
                registry.activate_tools(["delegation_read"])
            return capped

        # The lock a branch lands under: that of the repository it lands INTO. It excludes every other
        # writer of the checkout, but the queue worker holds it for the WHOLE of a run — from this
        # run's own task. A branch is another task: it could never take it, and would wait for ever
        # on its own parent. When the run already holds it, every other writer is already excluded,
        # and the branches of the run serialise on a lock of the run's own; otherwise (a repository
        # outside the run's, or a run started some other way) they take the repository's lock
        # itself, and wait for whoever holds it.
        _run_task = asyncio.current_task()
        _run_landing_lock = asyncio.Lock()

        def _landing_lock(repo: str):
            lock = self.repo_locks.for_root(repo)
            if lock.held_by(_run_task):
                return _run_landing_lock
            return lock

        # The same, for a plan leaf's copy of every repository of the project: it lands into all
        # of them, so it holds all of their locks. The queue worker holds every one of them for the
        # whole run (`_run_roots`); the copies of the run then serialise on the run's own lock. A
        # repository the run does NOT hold is taken for itself, after the run's own lock, in the
        # one order `for_roots` takes locks — never one the run's task holds, from another task,
        # which would wait for ever on its own parent.
        @contextlib.asynccontextmanager
        async def _copy_landing_lock(repos):
            held = [r for r in repos if self.repo_locks.for_root(r).held_by(_run_task)]
            rest = [r for r in repos if r not in held]
            async with contextlib.AsyncExitStack() as stack:
                if held:
                    await stack.enter_async_context(_run_landing_lock)
                if rest:
                    await stack.enter_async_context(self.repo_locks.for_roots(rest))
                yield

        async def _land_branch(subtask: str, did: str, slot, wt, ok: bool, bstate: dict) -> str:
            """A finished branch's work onto the person's checkout, in its turn: commit what the
            sub-agent left (Glyph's commit, the task's first line + `Glyph-Subagent: <id>`), wait
            until every branch asked for before it has landed or given up, then cherry-pick under
            its repository's lock. A branch that failed, or a run that was stopped, lands nothing — its work
            stays on its branch. Returns the one line its result ends with.

            Three steps, three cancel rules: the commit and the landing run to their end whatever
            cancels them (half a cherry-pick is worse than either outcome); the WAIT is where a Stop
            takes effect, so nothing lands after it. `bstate` is kept current at every step, so a
            cancel's record says what really became of the work."""
            stopped = lambda: item.session_id in self._stop_sessions      # noqa: E731

            async def _commit() -> list:
                # One shielded step: the commit AND its record, so a cancel arriving meanwhile
                # still finds `bstate` saying the branch holds work (and keeps it).
                bstate["resolved"] = True
                try:
                    shas = await _worktrees.collect(wt, _branch_subject(subtask),
                                                    f"Glyph-Subagent: {did}")
                except Exception as exc:                  # noqa: BLE001 — its result, not a crash
                    # Whatever it committed itself stays — and only a branch that holds some is
                    # kept and named: an empty one said "anything it committed is on branch X".
                    bstate["keep"] = await _worktrees.has_work(wt)
                    bstate["line"] = (f"Did not land — its work could not be committed ({exc})"
                                      + (f"; what it committed itself is on branch {wt.branch}"
                                         if bstate["keep"] else ""))
                    return None
                bstate["keep"] = bool(shas)
                bstate["line"] = (f"Did not land; the work is on branch {wt.branch}" if shas
                                  else "No changes")
                return shas

            shas = await _shielded(_commit())
            if shas is None:
                return bstate["line"]
            if not shas:
                return "No changes"
            if not ok or stopped():
                why = "stopped" if stopped() else "the sub-task did not finish"
                bstate["line"] = f"Did not land — {why}; the work is on branch {wt.branch}"
                return bstate["line"]
            await slot.my_turn()

            async def _land() -> str:
                if stopped():                   # a Stop that came while it waited: land nothing
                    bstate["line"] = f"Did not land — stopped; the work is on branch {wt.branch}"
                    return bstate["line"]
                bstate["landing"] = True        # from here a Stop lets it finish, and says so
                try:
                    out = await _worktrees.land(
                        wt, _landing_lock(wt.repo), Path(_cfg.GLYPH_HOME),
                        meta={"session_id": item.session_id, "delegation_id": did,
                              "task": _branch_subject(subtask), "base": wt.base})
                except Exception as exc:                  # noqa: BLE001 — its result, not a crash
                    out = _worktrees.Blocked("git", [], wt.branch, str(exc))
                if isinstance(out, _worktrees.Landed):
                    bstate["keep"] = False
                    bstate["line"] = _worktrees.describe_landed(out)
                    self._note_landed(item.session_id, out)
                elif isinstance(out, (_worktrees.Conflict, _worktrees.Blocked)):
                    bstate["keep"] = True
                    bstate["line"] = (f"Did not land — {_worktrees.describe_not_landed(out)}; "
                                      f"the work is on branch {wt.branch}")
                    if getattr(out, "kind", "") == "interrupted":
                        # Half-applied fast-forward on disk: surface to the user immediately.
                        await _raise_conflict_card(did, subtask, wt, out, bstate["line"])
                    else:
                        # Defer user-facing conflict cards until run end so the orchestrator can
                        # merge/resolve its own sub-agent branches without spamming the user mid-run.
                        _deferred_conflicts.append((did, subtask, wt, out, bstate["line"]))
                else:
                    bstate["keep"] = False
                    bstate["line"] = "No changes"
                return bstate["line"]

            line = await _shielded(_land())
            slot.done()                         # landed (or not): the next may go now
            return line

        _deferred_conflicts: list[tuple] = []

        async def _settle_deferred_conflicts() -> None:
            """At run end, clean up any sub-agent branches the orchestrator already merged, retry
            branches that were merely blocked by a dirty/busy checkout mid-run, and only raise a
            user-facing BranchConflict card for work that genuinely remains unmerged."""
            if not _deferred_conflicts:
                return
            pending = list(_deferred_conflicts)
            _deferred_conflicts.clear()
            stopped = item.session_id in self._stop_sessions
            for did, subtask, wt, out, line in pending:
                try:
                    state = await _worktrees.settle_branch(wt.repo, wt.branch, wt.base)
                except Exception:                              # noqa: BLE001
                    state = "unmerged"
                if state in ("gone", "merged"):
                    continue
                # If the worker only failed to land because the checkout was dirty/busy mid-run,
                # try landing it cleanly now that the run has settled.
                if (not stopped
                        and isinstance(out, _worktrees.Blocked)
                        and out.kind in ("dirty", "busy", "moved")):
                    try:
                        retry = await _worktrees.land_branch(
                            wt.repo, wt.branch, wt.base, _landing_lock(wt.repo),
                            Path(_cfg.GLYPH_HOME),
                            meta={"session_id": item.session_id, "delegation_id": did,
                                  "task": _branch_subject(subtask), "base": wt.base})
                    except Exception:                          # noqa: BLE001
                        retry = None
                    if isinstance(retry, _worktrees.Landed):
                        try:
                            await _worktrees.delete_branch(wt.repo, wt.branch)
                        except Exception:                      # noqa: BLE001
                            pass
                        self._note_landed(item.session_id, retry)
                        emit(ev.Notice(message=f"Landed sub-agent work: {_worktrees.describe_landed(retry)}"))
                        continue
                    if isinstance(retry, (_worktrees.Conflict, _worktrees.Blocked)):
                        out = retry
                        line = (f"Did not land — {_worktrees.describe_not_landed(out)}; "
                                f"the work is on branch {wt.branch}")
                await _raise_conflict_card(did, subtask, wt, out, line)

        async def _raise_conflict_card(did: str, subtask: str, wt, out, line: str) -> None:
            """The question to the person: what to do with a branch that did not land. Not awaited —
            the run carries on, and the model has `line`. What answering it needs is kept with it,
            because the worktree is gone by then. Stuck is as loud as done: one inbox notification,
            as a blocked task sends — a card is only on the screen of the session that raised it."""
            # A landing cut short is keyed by its landing: a restart raises it under the same id.
            cut_short = getattr(out, "kind", "") == "interrupted"
            cid = (getattr(out, "landing", "") if cut_short else "") or uuid.uuid4().hex
            card = {"session_id": item.session_id, "delegation_id": did,
                    "task": _branch_subject(subtask), "repo": wt.repo, "branch": wt.branch,
                    "base": wt.base, "files": list(out.files),
                    "kind": "conflict" if isinstance(out, _worktrees.Conflict) else out.kind,
                    "reason": _worktrees.describe_not_landed(out),
                    # the branch it was to land on: a Retry lands there or not at all
                    "onto": getattr(out, "onto", "") or "",
                    # a landing cut short: what to run by hand to settle it (Glyph runs none)
                    "commands": list(getattr(out, "commands", ()) or ()),
                    "landing": getattr(out, "landing", "") or ""}
            self._conflicts()[cid] = card
            emit(ev.BranchConflict(id=cid, delegation_id=did, task=card["task"],
                                   branch=wt.branch, files=card["files"], kind=card["kind"],
                                   reason=card["reason"], onto=card["onto"],
                                   commands=card["commands"]))
            try:
                await notifier(f"Did not land: {card['task']}", line[:400])
            except Exception:                              # noqa: BLE001 — the card still stands
                pass

        #: Delegations in which a model call actually came back (a message or a tool call). A run whose
        #: model never answered — the server down — did nothing, whatever the tree now looks like.
        _answered_dids: set[str] = set()
        #: What each plan task's own runs wrote, by task id, across its attempts in this run: `paths`
        #: (absolute, as they are in the checkout once landed) and `code` (it changed something that
        #: is not prose). Its verifier is sent there (`changed`), and judges it by its kind — git sees
        #: none of a file outside every repository, which is where a plan document often lives.
        _leaf_writes: dict[str, dict] = {}

        def _note_leaf_writes(node_id: str, seen: dict, wt) -> None:
            if not node_id:
                return
            mine = _leaf_writes.setdefault(node_id, {"paths": [], "code": False})
            for p in seen.get("paths") or ():
                if wt is not None:
                    # A branch's worktree is removed once it lands: its file is the checkout's.
                    for t in _trees(wt):
                        rel = os.path.relpath(os.path.realpath(p), os.path.realpath(t.path))
                        if rel != ".." and not rel.startswith(".." + os.sep):
                            p = os.path.normpath(os.path.join(t.repo, rel))
                            break
                if p not in mine["paths"]:
                    mine["paths"].append(p)
            mine["code"] = mine["code"] or bool(seen.get("code"))

        async def runner_with_id(subtask: str, playbook: str | None = None, model: str | None = None,
                                 context_split_ratio: float | None = None,
                                 title: str = "", node_id: str = "",
                                 start_tools: tuple[str, ...] = (), *,
                                 component_scope=None, branch=None, did: str | None = None,
                                 prior: str | None = None, width: int = 1):
            """Like runner() but also returns the delegation id — used by execute_plan.
            Optional model overrides the run's execution model for this delegation (e.g. escalation model).
            `title` is what the conversation calls this sub-agent; `subtask` is the whole prompt,
            which on real runs is thousands of characters opening with a shared orientation block.
            `component_scope` bounds THIS sub-agent's files/shell/code_search (a plan leaf's own).

            `branch=(handle, sub_cwd)`, prepared by the caller under `did`: a plan leaf on a branch
            of its own — `handle` a `worktrees.Copy` of the project (every repository), or one
            `Worktree`. The runner owns it from its first line. It returns a `LeafRun`:
            finished and committed on its branch, NOT landed — its row stays `running` until
            `_LeafBranches.land` (or `drop`) ends it with what became of the work. On any other way
            out (a cancel, a crash) the work is kept on its branch, the worktree removed, and the
            row says where the work is. `prior` is its prior-work block when the caller built it
            (with the brief, against the same tree); `width` how many leaves run beside it."""
            did = did or uuid.uuid4().hex
            wt, leaf_cwd = branch if branch is not None else (None, work_dir)
            bstate, _keep_work = _branch_keeper(wt, did, _branch_subject(title or subtask))
            handed = False
            try:
                out = await _runner_with_id_body(
                    subtask, playbook, model, context_split_ratio, title, node_id, start_tools,
                    component_scope, did, wt, leaf_cwd, prior, width, bstate, _keep_work)
                handed = wt is not None
                return out
            finally:
                if wt is not None and not handed:
                    await _close_branch(wt, bstate, _keep_work)

        def _observe_installs(reg, wt, installs: list) -> None:
            """Watch a branch leaf's shell: a command after which an ignored dependency folder exists
            in a worktree of it that did not before is an install, and is recorded as it was run,
            with the repository it ran in. Its work is judged in the checkout, where that folder is
            not — the command is run there again once the work lands (`_LeafBranches.land`).
            Observed, never guessed from a manifest. `wt`: a `Worktree` or a `Copy` (every
            repository's worktree is watched)."""
            sh = reg.get("shell")
            if sh is None:
                return
            inner = sh.run
            trees = _trees(wt)

            async def run(args):
                before = {t.path: await _worktrees.dependency_dirs(t.path) for t in trees}
                out = await inner(args)
                try:
                    cmd = str(getattr(args, "command", "") or "")
                    if not getattr(args, "background", False) and cmd:
                        for t in trees:
                            made = sorted(await _worktrees.dependency_dirs(t.path) - before[t.path])
                            if not made:
                                continue
                            base = str(getattr(sh, "cwd", None) or t.path)
                            cwd = str(getattr(args, "workdir", None) or base)
                            cwd = cwd if os.path.isabs(cwd) else os.path.join(base, cwd)
                            rel = os.path.relpath(os.path.realpath(cwd), os.path.realpath(t.path))
                            if rel != ".." and not rel.startswith(".." + os.sep):
                                installs.append((cmd, rel, made, t.repo))
                except Exception:                     # noqa: BLE001 — watching never fails the call
                    pass
                return out
            sh.run = run

        async def _runner_with_id_body(subtask, playbook, model, context_split_ratio, title, node_id,
                                       start_tools, component_scope, did, wt, leaf_cwd, prior,
                                       width, bstate, _keep_work):
            _branch_kw = {"before": _keep_work} if wt is not None else {}
            started = ev.DelegationStarted(id=did, employee="", task=title or subtask, node_id=node_id,
                                           playbook=_playbook_label(playbook),
                                           branch=_branch_of(wt) if wt is not None else None)

            # seq puts the sub-agent's line where it happened in the conversation; without one it
            # sorts below everything ever said in the session.
            async def _open_row() -> None:
                async with _flush_lock:      # its position, never a flush's (see _flush_lock)
                    await self.db.add_delegation(did, item.session_id, None, subtask, title=title,
                                                 seq=await self.db.next_seq(item.session_id),
                                                 node_id=node_id, playbook=_playbook_label(playbook))
                if wt is not None:
                    await self.db.set_delegation_branch(did, _branch_of(wt))
            if wt is None:
                await _open_row()
            else:
                try:
                    await _through_cancel(_open_row())
                except asyncio.CancelledError:
                    emit(started)            # the row exists: say so, then how it ended
                    await _record_cancelled(did, **_branch_kw)
                    raise
            sub_registry = self._registry_for(
                store, set(disabled["tool"]) | (BRANCH_LEAF_DISABLED if wt is not None
                                                else PLAN_LEAF_DISABLED), item.project_id)
            # `start_tools`: what the caller knows this leaf needs (its orientation brief cites a
            # cut summary → delegation_read).
            expose_core(sub_registry, SUB_AGENT_CORE,
                        _run_evidence(sub_registry, top_level=False) + list(playbook_tools(playbook))
                        + list(start_tools))
            _wire_propose_improvements(sub_registry)
            _wire_skills(sub_registry)
            _wire_recall(sub_registry)
            if wt is not None:
                # a branch: its shell, files, code_search and approvals all in its worktree(s)
                _wire_sub_shell(sub_registry, leaf_cwd, [t.path for t in _trees(wt)],
                                scope=component_scope, hard_write_boundary=True)
            else:
                _wire_sub_shell(sub_registry, scope=component_scope)
            _wire_sub_interaction(sub_registry)
            installs: list = []
            if wt is not None:
                _observe_installs(sub_registry, wt, installs)
            if leaf_cwd:
                _sub_files = sub_registry.get("files")
                if _sub_files is not None:
                    _sub_files.base_dir = leaf_cwd
                    _sub_files.part_roots = ([t.path for t in _trees(wt)] if wt is not None
                                             else _part_roots)
                    _sub_files.cpp_allowed = _cpp
                    _sub_files.godot_fennara = _godot_fennara
                _sub_cs = sub_registry.get("code_search")
                if _sub_cs is not None:
                    _sub_cs.cwd = leaf_cwd
                    _sub_cs.part_roots = list([t.path for t in _trees(wt)] if wt is not None
                                              else _part_roots)
            try:
                sess = await self.db.get_session(item.session_id)
                cur_brief = _brief_in_force(work_dir, (sess or {}).get("brief") or "")
                sub_role = (project or {}).get("role", "") or ""
                from glyph.agent.playbooks import playbook_text
                pb = playbook_text(playbook)
                # What the session's earlier sub-tasks concluded. Their findings travel forward; the
                # parent conversation still does not. Without this a "collect the findings" sub-task
                # was dispatched with no findings and wrote its report from nothing.
                from glyph.agent.prior_work import block_budget, prior_work_block
                _prior = (prior if prior is not None else
                          prior_work_block(await self.db.list_delegations(item.session_id),
                                           current_id=did, max_chars=block_budget(limit)))
            except asyncio.CancelledError:
                emit(started)                # the row exists: say so, then how it ended
                await _record_cancelled(did, **_branch_kw)
                raise
            if wt is not None and len(_trees(wt)) > 1:
                # A copy of several repositories: its boundary is every worktree of it, and it is
                # told what the copy lacks.
                sub_manifest = _sub_manifest(
                    sub_role, cur_brief, pb, _prior,
                    workdir=build_workdir_note(leaf_cwd, parts=[
                        (os.path.basename(t.repo), t.path) for t in _trees(wt)]),
                    branch_note=copy_worktree_note(wt.root, _branch_of(wt)))
            elif wt is not None:
                # A branch's boundary is its worktree, and it is told what that worktree lacks.
                sub_manifest = _sub_manifest(sub_role, cur_brief, pb, _prior,
                                             workdir=build_workdir_note(leaf_cwd),
                                             branch_note=branch_worktree_note(leaf_cwd, _branch_of(wt)))
            else:
                sub_manifest = _sub_manifest(sub_role, cur_brief, pb, _prior)

            emit(started)
            captured: list[str] = []
            errored: list[str] = []

            def sub_emit(ev_obj):
                t = getattr(ev_obj, "type", None)
                if t in ("assistant_message_complete", "tool_call_start"):
                    _answered_dids.add(did)
                if t == "assistant_message_complete":
                    captured.append(ev_obj.content)
                elif t == "run_error":
                    errored.append(getattr(ev_obj, "message", "error"))
                emit(ev_obj)

            from glyph.agent.loop import run_agent
            current_delegation["id"] = did
            current_delegation["actor"] = ""
            _wrote: dict = {}
            _eff_model = model or _models.execution
            sub_llm = self._llm_for(_eff_model, _models) if _eff_model else llm
            self._apply_cold_start_node_hint(sub_llm, llm)
            # Delegated plan leaf: escalation uses `escalation` effort (never inherits worker's
            # `low`); normal leaves use `worker_effort`. Client is freshly built, so re-apply.
            _leaf_effort = (
                self._role_effort("escalation", run_effort)
                if (model and model == _models.escalation and model != _models.execution)
                else worker_effort
            )
            _set_effort(sub_llm, _leaf_effort)
            _wire_mcp(sub_registry, sub_emit)
            try:
                # An execution model on another server runs with its own window, not the main model's.
                _sub_window, _sub_key = await self._window_for_client(sub_llm, main_model, limit)
                _answered = self._on_model_answered
                # Every leaf, one at a time or one of a wave: while it runs, a sequence on its server
                # that slot counts see — other runs', and this run's own reply beside its work
                # (`reply_slots`), which must not take the slot a sequential leaf is using.
                _load = _model_servers.SERVER_LOAD.branch(getattr(sub_llm, "server", None),
                                                          model=getattr(sub_llm, "model", "") or "")
                with _load:
                    await run_agent(subtask, sub_llm, sub_registry, sub_emit, changes=_wrote,
                                    manifest=sub_manifest, max_steps=sub_cap, context_limit=_sub_window,
                                    model=_sub_key,
                                    history=None,  # executor leaves get fresh, tailored context (brief + task) — not the main conversation
                                    should_stop=lambda: item.session_id in self._stop_sessions,
                                    persist_calib=self.db.set_ctx_calib,
                                    record_turn=self._turn_recorder(item.session_id, did),
                                    on_context_overflow=self._learn_context_window,
                                    on_model_answered=_answered,
                                    context_split_ratio=context_split_ratio,
                                    large_model=(large_tier(_sub_window) if sub_llm is not llm else _large),
                                    context_budget=_context_budget(_sub_key, _sub_window))
            except Exception as exc:
                errored.append(f"delegation failed: {exc}")
            except asyncio.CancelledError:
                # Cancelled mid-run — the tool timeout used to do this at 180s, Stop does it to the
                # leaves of a wave, and the row was left saying `running` forever on a session that
                # had finished. Record what actually happened — shielded against a second cancel, and
                # for a branch with where its work is — then let the cancellation continue.
                await _record_cancelled(did, **_branch_kw)
                raise
            finally:
                current_delegation["id"] = None
                current_delegation["actor"] = None
                _note_leaf_writes(node_id, _wrote, wt)
                # Close THIS sub-agent's browser now, not at the end of the run. The run's own
                # teardown is the backstop that guarantees nothing leaks, but a 33-task plan is ONE
                # run: waiting for it would hold a headful Chromium per browser-using task, hours
                # apart, all at once. A sub-agent that never opened one closes nothing.
                await self._close_registry_browser(sub_registry)
            _status, result = delegation_outcome(captured, errored)
            ok = _status == "done"
            if wt is not None:
                # Commit what it left (shielded: half a commit is worse than either outcome) and hand
                # it over, not landed. Its row is ended by whoever lands or drops it.
                try:
                    await _shielded(_keep_work())

                    async def _waiting() -> None:
                        # Finished, not landed: its row and its line say so, with its report — a
                        # line reading `running` through a sibling's verdict and two retries lied.
                        await self.db.set_delegation_result(did, "landing", result)
                        emit(ev.DelegationLanding(id=did, result=result))
                    await _through_cancel(_waiting())
                except asyncio.CancelledError:
                    await _record_cancelled(did, **_branch_kw)
                    raise
                return LeafRun(did=did, result=result, branch=_branch_of(wt),
                               handle=_LeafWork(wt=wt, bstate=bstate, status=_status, ok=ok,
                                                title=title or _branch_subject(subtask),
                                                installs=installs))

            async def _finish() -> None:
                await self.db.set_delegation_result(did, _status, result)
                emit(ev.DelegationComplete(id=did, ok=ok, result=result, status=_status))
            await _through_cancel(_finish())
            return did, result

        delegate = registry.get("delegate")
        if delegate is not None:
            delegate.runner = runner
            # Writing sub-agents of one turn may each run on a branch of their own — asked at each
            # turn, since the tree the orchestrator just edited is dirty: a git checkout, clean, one
            # repository (`worktrees.branching_blocker`). No folder, no branching.
            delegate.branching = ((lambda: _worktrees.branching_blocker(work_dir, _part_roots) is None)
                                  if work_dir else None)
            # Where its sub-agents' calls go (the runner's `sub_llm`): on the orchestrator's own
            # server the loop keeps one slot back for it unless they run on disjoint Slipstream
            # nodes; on another server, they get all of that one's.
            _sub_probe = self._llm_for(_models.execution, _models) if _models.execution else llm
            delegate.subagent_server = getattr(_sub_probe, "server", None)
            delegate.subagent_model = getattr(_sub_probe, "model", "") or ""
            # Which of the run's repositories a task is about: the paths it names. Not where the
            # run started — session 9d8674e1 started in acme-api, and a review of
            # acme.example waited for an api writer as though it read the api.
            delegate.repos_of = lambda text: _ledger.named(text, work_cwd)

        # Build the history to feed the model (prior turns only; the current task
        # is appended by run_agent). Best-effort: a compression failure must not
        # abort the run — fall back to the raw prior conversation.
        try:
            history = await self._build_history(item.session_id, utility_llm, limit, main_model, role=base_role, large=_large, budget=_budget, summary_llm=llm)
        except Exception:
            traceback.print_exc()
            history = [{"role": m["role"], "content": m["content"]} for m in prior
                       if m["role"] in ("user", "assistant")]

        # Optional LLM prompt-routing: evaluate the task to pick the model. The router
        # emits its own "Evaluerer prompt…" notice + reasoning; never fail the task over it.
        # An explicit choice beats a classifier: a conversation that chose its model is not routed.
        if self.prompt_router is not None and not _models.chosen:
            try:
                routed = await self.prompt_router(item.text, emit)
            except Exception:
                traceback.print_exc()
                routed = None
            if routed:
                main_model = routed
                llm = self.llm_factory(routed)
                # A fresh client starts blank, so re-apply what this run already decided. Without
                # it, switching on prompt-based model routing silently discarded the project's
                # effort setting: the routed client is the same role in the same run, only under a
                # different model name, so it carries over verbatim.
                _set_effort(llm, run_effort)
        # Composed only now: the decomposition swap and the router above decide what really ran.
        if _models.fallback_note:
            emit(ev.Notice(message=_fallback_note(str((session or {}).get("model") or ""),
                                                  main_model or "", self._llm_settings or {},
                                                  _models.fallback_reason or "not listed")))
        if _models.worker_fallback_note:
            emit(ev.Notice(message=_models.worker_fallback_note))

        # Cleared as a run starts — but not a Stop pressed after this plan run was asked for, while
        # it was still starting up: discarded here, the whole plan (or its next round) ran anyway.
        if not (item.run_mode == "execute_plan"
                and getattr(self, "_stop_requested", {}).get(item.session_id, 0) > item.queued_seq):
            self._stop_sessions.discard(item.session_id)
        transcript = None
        try:
            if item.deep_research:
                from glyph.agent.research import deep_research
                sub_disabled = set(disabled["tool"]) | SUB_AGENT_DISABLED | {"skills", "image", "video"}   # research reads; it does not make files
                clarify = registry.get("clarify")

                def _sub_registry():
                    r = self._registry_for(store, sub_disabled, item.project_id)
                    # A research sub-question is the research playbook in all but name.
                    expose_core(r, SUB_AGENT_CORE,
                                _run_evidence(r, top_level=False) + list(playbook_tools("research")))
                    _wire_propose_improvements(r)
                    _wire_recall(r)
                    _wire_sub_shell(r, scope=None)  # sudo password_provider + cwd + env for research sub-agents
                    _wire_sub_interaction(r)  # clarify/escalate reach the user from research sub-agents
                    _wire_mcp(r, emit)  # trust gate: untrusted MCP calls still route through approval
                    # Researchers run several at once, so each is read-only in fact — the same
                    # allow-list as a research delegate, applied after every piece of wiring.
                    lock_read_only(r)
                    return r

                async def as_delegation(title: str, work) -> str:
                    """One researcher, run as its own delegation — the mechanism a delegate's runner
                    uses. Researchers run several at once; unmarked, their tokens landed in the
                    orchestrator's stream buffer and garbled it, and their steps interleaved with
                    nobody's name on them. Its own row (the sub-question), its own start and end,
                    and every event it emits stamped with its id (`current_delegation`, per task),
                    so each keeps its own stream and clients show one line per researcher. Every
                    researcher takes this path, one at a time or several — one mechanism."""
                    did = uuid.uuid4().hex
                    started = ev.DelegationStarted(id=did, employee="", task=title,
                                                   playbook="research")

                    async def _open() -> None:
                        async with _flush_lock:  # its position, never a flush's (see _flush_lock)
                            await self.db.add_delegation(did, item.session_id, None, title,
                                                         title=title,
                                                         seq=await self.db.next_seq(item.session_id),
                                                         playbook="research")

                    async def _close(status: str, result: str) -> None:
                        await self.db.set_delegation_result(did, status, result)
                        emit(ev.DelegationComplete(id=did, ok=status == "done", result=result,
                                                   status=status))

                    # Stop can land in the middle of any of its own writes (the watchdog cancels
                    # this task); each is finished first, so a line that started always ends.
                    try:
                        await _through_cancel(_open())
                    except asyncio.CancelledError:
                        emit(started)                  # the row exists: say so, then how it ended
                        await _record_cancelled(did)
                        raise
                    emit(started)
                    current_delegation["id"] = did
                    current_delegation["actor"] = ""
                    try:
                        found = await work()
                    except asyncio.CancelledError:
                        await _record_cancelled(did)   # stopped, or skipped as silent
                        raise
                    except Exception as exc:
                        why = f"The sub-question failed: {exc}"[:300]
                        await _through_cancel(_close("error", why))
                        raise                          # deep_research makes it this branch's finding
                    finally:
                        current_delegation["id"] = None
                        current_delegation["actor"] = None
                    _status, _result = delegation_outcome([found] if (found or "").strip() else [], [])
                    await _through_cancel(_close(_status, _result))
                    return found

                async def record(text: str):
                    sid = item.session_id
                    if report_state["id"] is None:
                        report_state["id"] = uuid.uuid4().hex
                        async with _flush_lock:  # a position of its own (see _flush_lock)
                            await self.db.add_message(report_state["id"], sid, "assistant", text,
                                                      seq=await self.db.next_seq(sid))
                    else:
                        await self.db.update_message(report_state["id"], content=text)

                from glyph.agent.context import project_context_block
                _sess = await self.db.get_session(item.session_id)
                # The run's composed parts as one block (never the persona: each loop adds its own).
                ctx_block = project_context_block(manifest.render(), store, (_sess or {}).get("brief") or "")
                await deep_research(
                    item.text, item.depth, llm=llm,
                    registry_factory=_sub_registry,
                    # Each research sub-agent closes its own browser as it ends. Without this the
                    # run's end-of-run sweep held one headful Chromium per sub-question at once —
                    # the same leak the verifier had, and `_sub_registry` cannot fix it itself
                    # because a factory is never told when the thing it built is finished with.
                    release=self._close_registry_browser,
                    store=store, emit=emit,
                    asker=(clarify.asker if clarify is not None else None),
                    should_stop=lambda: item.session_id in self._stop_sessions,
                    context_limit=self._limit_for(main_model, limit), record=record, context_block=ctx_block,
                    delegation=as_delegation,
                )
            else:
                if item.run_mode == "execute_plan":
                    from glyph.agent.plan_executor import execute_plan
                    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base, truncate_result
                    sess0 = await self.db.get_session(item.session_id)
                    wd = (sess0 or {}).get("working_dir") or ""
                    bp = BlueprintStore(resolve_blueprint_base(wd, str(store.project_dir), item.session_id))
                    slug = item.session_id
                    # goal source for the orientation brief — the FILE when the human edited one
                    cur_brief = _brief_in_force(work_dir, (sess0 or {}).get("brief") or "")

                    # Snapshot at plan start — mid-run settings changes are not picked up until the next run.
                    _esc_model = _models.escalation
                    _exec_model = _models.execution
                    escalate_enabled = (bool(_esc_model)
                                        and _model_servers.plain(_esc_model) != _model_servers.plain(_exec_model)
                                        and await _model_servers.honoured_role_async(_esc_model, self._llm_settings))

                    #: What the rescue before blocking may lean on (see `_machine_check`): leaves on
                    #: which some model call in this run came back, and leaves whose tree as it stands
                    #: was last rejected by a MACHINE verdict (a failed check, a regression, a crossed
                    #: boundary) rather than an opinion.
                    _leaf_answered: set[str] = set()
                    _machine_rejected: set[str] = set()

                    #: Parallel C3. What each plan leaf on a branch LANDED, per node, in order — after a
                    #: landing the checkout is clean, so this is what the verdict reads instead.
                    _landings: dict[str, list[LandingRecord]] = {}
                    #: The project's own checks run on a CLEAN checkout, by (HEAD, command): the
                    #: regression baseline of a landed leaf is the run at its first `pre`. Filled only
                    #: while branch mode is on (`_branch_run`), so a sequential run is unchanged.
                    _regress_at: dict[tuple[str, str], tuple[int, str]] = {}
                    _branch_run = {"on": False}
                    #: Uncommitted paths that appeared in the checkout while Glyph's OWN checks ran
                    #: there in branch mode (the verdict, the rescue, a pre-landing baseline) — so a
                    #: notice about a changed checkout says whose they are.
                    _glyph_dirt: set[str] = set()
                    #: The same for each OTHER repository Glyph's checks ran in (`_work_regression`),
                    #: by real top directory: a sibling's suite can leave a cache or a build too.
                    _glyph_dirt_in: dict[str, set[str]] = {}

                    async def _porcelain() -> set[str]:
                        from glyph.agent.dev_env import _git as _dev_git
                        code, out = await _dev_git(work_dir, "status", "--porcelain", "-z")
                        return ({e[3:] for e in out.split("\0") if len(e) > 3}
                                if code == 0 else set())

                    async def _observed(fn, *args):
                        """Run one of Glyph's own checks in the checkout, noting what it left."""
                        if not _branch_run["on"] or not work_dir:
                            return await fn(*args)
                        before = await _porcelain()
                        out = await fn(*args)
                        _glyph_dirt.update(await _porcelain() - before)
                        return out

                    async def _head_if_clean() -> str | None:
                        """The checkout's HEAD when nothing in it is uncommitted, else None."""
                        from glyph.agent.dev_env import _git as _dev_git
                        code, st = await _dev_git(work_dir, "status", "--porcelain")
                        if code != 0 or st.strip():
                            return None
                        code, head = await _dev_git(work_dir, "rev-parse", "HEAD")
                        return head.strip() if code == 0 and head.strip() else None

                    #: Every repository of the project — the run's own working directory and each
                    #: registered part. A check that runs in a sibling repository has to be
                    #: recognisable as this task's own too.
                    try:
                        _roots = [work_dir] + [p.get("root_dir") or "" for p in
                                               await self.db.list_parts(item.project_id)]
                    except Exception:
                        _roots = [work_dir]

                    def _judge_dir(node) -> str:
                        """Where a leaf is judged: the run's working folder."""
                        return work_dir

                    def _judge_roots(node) -> list[str]:
                        """The repositories a leaf's baseline and ownership are read over: every
                        repository of the project."""
                        return _roots

                    # A tree written before tasks carried their repository gets it now, read off each
                    # task's own checks — only an empty part is filled (task_part.backfill_parts).
                    # Relative paths in them are read from the working folder, where explicit checks
                    # run: the Acme tree's were relative, and none was addressed without it.
                    if len(_named_parts) >= 2:
                        from glyph.agent.task_part import backfill_parts
                        backfill_parts(bp, slug, dict(_named_parts), base=work_dir or "")

                    async def _heads_before_first_attempt(fresh):
                        """Where every repository was before this task's FIRST attempt, for a task
                        that ran before anything recorded it. Taken at the retry instead, whatever
                        that attempt committed — its own gate included — read as already there.
                        None when nothing says when that attempt began: its history is unknown."""
                        from glyph.agent.dev_env import repository_heads_at
                        try:
                            rows = await self.db.list_delegations(item.session_id)
                        except Exception:
                            rows = []
                        # Its own rows, and rows from before delegations named their task, matched by
                        # title — together: a first attempt from before that change and a retry after
                        # it are both this task's, and the retry alone dates it too late.
                        mine = [r for r in rows if (r.get("node_id") or "") == fresh.id
                                or (not r.get("node_id") and fresh.title
                                    and (r.get("title") or "") == fresh.title)]
                        started = sorted(str(r.get("created_at") or "") for r in mine
                                         if r.get("created_at"))
                        if not started:
                            return None, ""
                        at = _a_second_before(started[0])
                        return await repository_heads_at(_judge_roots(fresh), at), at

                    async def _plan_started_at(nodes) -> str:
                        """When the first task of this tree started, as a date git reads — "" when
                        nothing dates it. Read off the delegations, which outlive every run: the
                        baselines on the tasks are let go as each one finishes. A delegation from
                        before rows named their task is matched by title.

                        The very second the first row was written, not a second before it: Glyph's
                        own baseline commit lands in that second, and read as the plan's work it made
                        a plan that changed nothing look like one that built a `.gitignore`. What that
                        costs is a commit a sub-agent makes in the second its row was written, which
                        no model call is quick enough to do."""
                        from datetime import datetime
                        ids = {n.id for n in nodes}
                        titles = {n.title for n in nodes if n.title}
                        try:
                            rows = await self.db.list_delegations(item.session_id)
                        except Exception:
                            return ""
                        started = []
                        for r in rows:
                            if not ((r.get("node_id") or "") in ids
                                    or (not r.get("node_id") and (r.get("title") or "") in titles)):
                                continue
                            try:
                                started.append(datetime.strptime(str(r.get("created_at") or ""),
                                                                 "%Y-%m-%d %H:%M:%S"))
                            except ValueError:
                                continue
                        return min(started).strftime("%Y-%m-%d %H:%M:%S +0000") if started else ""

                    async def _ensure_baseline(node, at_landing: bool = False):
                        """Record, ON the task, what the repositories looked like when it FIRST started.

                        On the task rather than in this run: a retry in a later run, a restart and a
                        split all used to start counting from scratch, and handed a task back the
                        gate its earlier attempt had written as if it were independent evidence. A
                        task that already ran once (a delegation, a result, a verdict on record) gets
                        no fingerprint of "what was already there" — whatever that attempt left
                        uncommitted would read as pre-existing — and its heads from before that
                        attempt. Over-attributing costs a verification; under-attributing lets a task
                        close on its own test."""
                        from glyph.agent.dev_env import repository_heads, worktree_fingerprint
                        fresh = bp.get_node(slug, node.id)
                        if fresh is None or fresh.baseline:
                            return
                        anc = bp.get_node(slug, fresh.parent) if fresh.parent else None
                        while anc is not None:              # a task written under a leaf that ran
                            if anc.baseline:
                                fresh.baseline = dict(anc.baseline)
                                bp.write_node(slug, fresh)
                                return
                            anc = bp.get_node(slug, anc.parent) if anc.parent else None
                        try:
                            # A task whose ownership was settled and that was then reopened starts
                            # against the tree as it is: what it wrote before is in `touched` already.
                            # `at_landing`: a leaf on a branch, about to land its first attempt of
                            # this run — the checkout is clean and at the head it lands on, and no
                            # other landing can move it, so NOW is its baseline. Its delegation is
                            # already on record (that attempt ran), which would otherwise date it
                            # back to its launch — before a sibling's landing it would then own.
                            ran_before = not at_landing and not fresh.settled_at and bool(
                                fresh.delegation_id or fresh.result or fresh.check_results
                                or fresh.touched)
                            if ran_before:
                                heads, at = await _heads_before_first_attempt(fresh)
                                dirty = None
                            else:
                                at = _a_second_before(None)
                                heads = await repository_heads(_judge_roots(fresh))
                                dirty = await worktree_fingerprint(_judge_roots(fresh), work_dir)
                        except Exception:
                            return
                        if heads is not None and not heads and dirty is None:
                            return          # nothing readable to anchor on
                        fresh = bp.get_node(slug, node.id)
                        if fresh is None or fresh.baseline:
                            return
                        fresh.baseline = bp.baseline_for(slug, heads, dirty, at=at)
                        fresh.settled_at = ""
                        bp.write_node(slug, fresh)

                    #: Stamped on a passing check when what the task committed cannot be told apart
                    #: from the rest of the history.
                    _HISTORY_UNKNOWN = ("what this task committed cannot be told apart from the history "
                                        "before it, so no check that ran counts as independent evidence")

                    async def _touched_by(node):
                        """What this task changed since it first started, in every repository —
                        committed or not, this attempt or an earlier one — and whether its history
                        could be read: `(paths, known)`.

                        `paths` is None when no repository could be read, which is not the same as
                        "nothing": the caller has to say so rather than conclude that every check is
                        independent evidence. `known` is False when what it COMMITTED cannot be told
                        apart (no baseline, a recorded head that is gone, a task from before any of
                        this that no delegation dates): every uncommitted path then counts, and the
                        caller treats every passing check that ran as possibly its own."""
                        from glyph.agent.dev_env import (changed_between, committed_since,
                                                         worktree_fingerprint)
                        fresh = bp.get_node(slug, node.id) or node
                        now = await worktree_fingerprint(_judge_roots(fresh), work_dir)
                        if now is None:
                            return None, True
                        # What a task split off another task wrote is the pieces' too: the parent
                        # keeps its first attempt's paths on itself, and a piece that did not look
                        # there counted that attempt's gate as independent evidence. Up to and
                        # including a fix task, never past it into the milestone it serves.
                        inherited: set[str] = set()
                        anc, seen = fresh, {fresh.id}
                        while anc.parent and anc.parent not in seen and anc.parent != (anc.fix_for or None):
                            anc = bp.get_node(slug, anc.parent)
                            if anc is None:
                                break
                            seen.add(anc.id)
                            inherited.update(anc.touched or [])
                        b = fresh.baseline or {}
                        heads = b.get("heads") if b else None
                        committed = (await committed_since(heads, work_dir, _judge_roots(fresh),
                                                           at=str(b.get("at") or ""))
                                     if isinstance(heads, dict) else None)
                        before = bp.dirty_of(slug, b)
                        if committed is None or before is None:
                            dirty_part = sorted(now)        # no picture of what was already there
                        else:
                            dirty_part = changed_between(before, now)
                        return (sorted(set(committed or []) | set(dirty_part) | set(fresh.touched or [])
                                       | inherited),
                                committed is not None)

                    def _repo_label(top: str) -> str:
                        """A repository as the person knows it: its part's name, else its folder."""
                        real = os.path.realpath(top)
                        for n, r in _named_parts:
                            if os.path.realpath(r) == real:
                                return n
                        return os.path.basename(real.rstrip(os.sep)) or top

                    async def _where_the_work_is(node) -> list[str]:
                        """The repositories of the project this task changed — committed since its
                        baseline, or uncommitted and not there at its baseline — by their top
                        directory: the session's own repository first if it changed, then the others.

                        A project can be several repositories side by side, and the session sits in
                        one of them. A task's work can be anywhere in the project, so a judgement
                        that only looks in the session's folder blocks finished work: a fix committed
                        in a sibling repository read as missing four times (Acme, task 05).
                        Read off the same baseline `_touched_by` reads; [] when nothing changed or
                        nothing could be read."""
                        return (await _work_of(node))[1]

                    async def _work_of(node):
                        """`(paths, repositories)`: every path the task changed, absolute (None when
                        nothing could be read), and the repositories holding them as
                        `_where_the_work_is` orders them."""
                        from glyph.agent.dev_env import project_repositories, repositories_holding
                        touched, _known = await _touched_by(node)
                        if touched is None:
                            return None, []
                        paths = [os.path.normpath(os.path.join(work_dir, p)) for p in touched if p]
                        if not paths:
                            return [], []
                        tops = await project_repositories(_judge_roots(node))
                        return paths, repositories_holding(touched, tops, work_dir)

                    #: The repository top of each folder asked about, once per run (cheap, but a
                    #: verification asks more than once).
                    _top_of_cache: dict[str, str] = {}

                    async def _top_of(folder: str) -> str:
                        """The repository `folder` is in, by its top directory — "" when none."""
                        if folder not in _top_of_cache:
                            from glyph.agent.dev_env import _tops
                            try:
                                found = await _tops([folder])
                            except Exception:
                                found = []
                            _top_of_cache[folder] = found[0] if found else ""
                        return _top_of_cache[folder]

                    async def _nowhere_else(node) -> bool:
                        """The ordinary single-repository case, where nothing needs reading: every
                        root this leaf is judged over IS the run's folder — where a check read out of
                        prose resolves from — and that folder is in a git repository.

                        Decided by repository, never by folder: a session in a plain folder above
                        several repositories has every root below it and is not one repository. (A
                        task that worked in a copy is judged here too, after its work has landed.)"""
                        return await _only_this_folder(work_dir, _judge_roots(node))

                    async def _only_this_folder(folder: str, roots) -> bool:
                        """Every root IS `folder`, and `folder` is inside a git repository. "Below
                        it" was not enough: below a plain parent folder there are several
                        repositories, and parts that are subfolders of the session's own repository
                        (mono/api, mono/web) are other places to look."""
                        roots = [r for r in roots if r]
                        real = os.path.realpath(folder) if folder else ""
                        # Every root IS the folder — not merely below it: parts that are subfolders
                        # of the session's repository (session at mono, parts mono/api, mono/web)
                        # are other places to look, and a check that names web/'s file must find it.
                        if not real or any(os.path.realpath(r) != real for r in roots):
                            return False
                        return bool(await _top_of(folder))

                    async def _changed_only_elsewhere(paths, judged_in: str) -> str:
                        """Why the suite of `judged_in` is not evidence for this task — "" when it
                        is: the task changed something in the REPOSITORY that holds `judged_in` (or,
                        outside git, in the folder itself), changed nothing at all, or what it
                        changed could not be read — the last two exactly as before."""
                        from glyph.agent.accept_runner import path_holds
                        paths = [p for p in (paths or []) if p]
                        if not paths or not judged_in:
                            return ""
                        where = await _top_of(judged_in) or judged_in
                        if any(path_holds(where, p) for p in paths):
                            return ""
                        label = _repo_label(where)
                        return f"it is the suite of {label}, and this task changed nothing in {label}"

                    def _part_places(node) -> list[tuple[str, str]]:
                        """Every registered part of the project, as `(label, root)`. A task that
                        worked in a copy is judged after its work landed in these, so they are where
                        its work is."""
                        return [(_repo_label(r), r) for r in _part_roots if r]

                    async def _repos_the_work_is_in(node) -> list[str] | None:
                        """The repositories this task changed, by top directory — from evidence that
                        does not over-count, or None when there is none.

                        `_touched_by` over-counts on purpose (an over-attribution there costs only a
                        verification): with no picture of the tree before the task, EVERY uncommitted
                        path in every repository is called its work. Choosing which suites decide a
                        verdict from that would let a sibling's leftover files block a task that never
                        touched it, or close a task that did nothing. So only: its landings when it ran
                        in a copy; else what was committed since its baseline plus what changed
                        against the recorded picture of the tree."""
                        from glyph.agent.dev_env import (changed_between, committed_since,
                                                         project_repositories, repositories_holding,
                                                         worktree_fingerprint)
                        if _branch_run["on"]:
                            recs = _landings.get(node.id) or ()
                            if not recs:
                                return None
                            tops = []
                            if any(r.pre and r.post and r.pre != r.post for r in recs):
                                tops.append(await _top_of(work_dir) or work_dir)
                            for r in recs:
                                tops.extend(t for t in (r.elsewhere or {}) if t not in tops)
                            return tops
                        fresh = bp.get_node(slug, node.id) or node
                        b = fresh.baseline or {}
                        heads = b.get("heads") if b else None
                        if not isinstance(heads, dict):
                            return None
                        roots = _judge_roots(fresh)
                        committed = await committed_since(heads, work_dir, roots, at=str(b.get("at") or ""))
                        before = bp.dirty_of(slug, b)
                        now = await worktree_fingerprint(roots, work_dir)
                        if committed is None or before is None or now is None:
                            return None
                        paths = sorted(set(committed) | set(changed_between(before, now)))
                        if not paths:
                            return []
                        return repositories_holding(paths, await project_repositories(roots), work_dir)

                    async def _work_suites(node) -> tuple[list, str]:
                        """The project checks of each repository this task changed OUTSIDE the one
                        it is judged in, as `[(label, top, checks)]` — and why the judged folder's
                        own suite is no evidence for it ("" when it is, or nothing says it is not).

                        `detect_project_checks` answers for the session's folder alone. A session
                        that sat in the website repository judged all 34 admin tasks of a plan with
                        the website's `npm test/lint/build`, every one stamped "not the work", while
                        the admin repository's own phpunit never ran: every verdict fell to a model.
                        Read off git (`_repos_the_work_is_in`), never the task's `part` — where it
                        says it works is a claim, what it changed is evidence. No evidence: nothing
                        here, and the verdict is reached exactly as before."""
                        from glyph.agent import accept_runner as _ar_w
                        from glyph.agent.accept_runner import path_holds
                        if await _nowhere_else(node):
                            return [], ""
                        try:
                            tops = await _repos_the_work_is_in(node)
                        except Exception:
                            tops = None
                        if not tops:
                            return [], ""
                        judged = _judge_dir(node)
                        here = await _top_of(judged) or judged
                        out = []
                        for top in tops:
                            if path_holds(top, here) or path_holds(here, top):
                                continue
                            try:
                                checks = _ar_w.detect_project_checks(top)
                            except Exception:
                                checks = []         # a malformed manifest must not take the verdict down
                            if checks:
                                out.append((_repo_label(top), top, checks))
                        if not out:
                            return [], ""
                        in_here = any(path_holds(here, t) or path_holds(t, here) for t in tops)
                        return out, ("" if in_here else
                                     f"it is the suite of {_repo_label(here)}, and this task changed "
                                     f"nothing in {_repo_label(here)}")

                    async def _baseline_in(top: str, cmd: str):
                        """`run_baseline` in another repository of the project."""
                        from glyph.agent.dev_env import run_on_baseline

                        async def _raw_run(c):
                            try:
                                from glyph.tools.captured import run_shell_captured
                                return await run_shell_captured(c, cwd=top)
                            except Exception as e:
                                return 1, str(e)

                        return await run_on_baseline(top, cmd, run_command=_raw_run)

                    async def _work_regression(suites) -> dict:
                        """`run_project_regression` over `_work_suites`' repositories, each in its
                        own folder against its own baseline; results named and marked by repository."""
                        from glyph.agent import accept_runner as _ar_w
                        from glyph.agent.dev_env import _git as _dev_git

                        async def _porcelain_in(top):
                            code, out = await _dev_git(top, "status", "--porcelain", "-z")
                            return ({e[3:] for e in out.split("\0") if len(e) > 3}
                                    if code == 0 else set())

                        ok, ran, results = True, 0, []
                        for _label, _top, _checks in suites:
                            before = await _porcelain_in(_top) if _branch_run["on"] else None
                            out = await _ar_w.run_project_regression(
                                _checks,
                                run_after=lambda c, _t=_top: run_command(c, cwd=_t),
                                run_baseline=lambda c, _t=_top: _baseline_in(_t, c))
                            if before is not None:
                                # what it left there, so a checkout that can no longer be copied
                                # says whose the files are (`_what_changed`)
                                _glyph_dirt_in.setdefault(os.path.realpath(_top), set()).update(
                                    await _porcelain_in(_top) - before)
                            for r in out["results"]:
                                r["name"] = f"{r['name']} ({_label})"
                                r["repo"] = _top        # where the work is: never "not the work"
                            ok, ran, results = ok and out["ok"], ran + out["ran"], results + out["results"]
                        return {"ok": ok, "ran": ran, "results": results}

                    async def _elsewhere(node):
                        """Where a check read out of prose may also find its path, in order: the
                        repositories the task changed, then every part (`run_synthesized_checks`)."""
                        if await _nowhere_else(node):
                            return [], []
                        paths, changed = await _work_of(node)
                        return [(_repo_label(t), t) for t in changed], _part_places(node), paths

                    async def _where_note(node) -> str:
                        """What the verifier is told about where this task's work is: each
                        repository it changed, by name and path, with what git shows changed there
                        since the task's baseline. "" when the work is only in the repository the
                        leaf is judged in — a single-repository project reads exactly as before."""
                        from glyph.agent.accept_runner import path_holds
                        from glyph.agent.dev_env import changes_since_note
                        judged_in = _judge_dir(node)
                        if await _nowhere_else(node):
                            return ""
                        try:
                            changed = await _where_the_work_is(node)
                        except Exception:
                            return ""
                        # Only work OUTSIDE the folder it is judged in needs saying: a repository
                        # that holds that folder, or sits inside it, is already "here".
                        if not any(not path_holds(t, judged_in) and not path_holds(judged_in, t)
                                   for t in changed):
                            return ""
                        fresh = bp.get_node(slug, node.id) or node
                        _b = fresh.baseline or {}
                        heads = dict((_b.get("heads") or {}))
                        by_real = {os.path.realpath(k): v for k, v in heads.items()}
                        # Said as observed: no recorded starting point at all, one that recorded no
                        # repository's commit (git could not be read then), or one with no entry for
                        # this repository — never "no baseline" for the last two.
                        missing = ("no starting point was recorded for this task" if not _b
                                   else "the task's starting point recorded no repository's commit"
                                   if not heads
                                   else "the task's starting point has no entry for this repository")
                        blocks = []
                        for top in changed:
                            try:
                                what = await changes_since_note(
                                    top, by_real.get(os.path.realpath(top)), missing=missing)
                            except Exception:
                                what = ""
                            blocks.append(f"- {_repo_label(top)} — {top}"
                                          + ("\n" + "\n".join("  " + ln for ln in what.splitlines())
                                             if what else ""))
                        return ("WHERE THE WORK IS: this project is several repositories, and git shows "
                                "this task's changes — including any earlier attempt at it, or at the "
                                "task it was split from — in these:\n" + "\n".join(blocks) +
                                f"\nNot all of them are inside the session's folder ({judged_in}). "
                                "Look for the promised deliverable in the repositories above, by their "
                                "absolute paths.")

                    def _stamp_own(results, touched, known=True):
                        from glyph.agent import accept_runner as _ar_s
                        for r in results or []:
                            r.pop("self_authored", None)
                            why = _ar_s.self_authored_check(r, touched) if touched else ""
                            if (not why and not known and r.get("passed") is True
                                    and r.get("type") in _ar_s._FUNCTIONAL):
                                why = _HISTORY_UNKNOWN
                            # (`not_the_work` — no evidence of the task's work — is its own field and
                            # stays one: shown as the task's own, it read as a false claim. Every
                            # judgement of independence reads both: accept_runner.not_independent.)
                            if why:
                                r["self_authored"] = why

                    def _record_verdict_inputs(node, results, touched, known=True):
                        """Stamp every check this task wrote itself, and store the results and what
                        it touched on a FRESH read of the task — never on the object the executor
                        read before the run, which would write back over the baseline recorded since.
                        The stamp is stored with the result, so `_has_passing_verdict` reads it on
                        resume and a task interrupted while the verifier judged its own checks does
                        not come back as done."""
                        _stamp_own(results, touched, known)
                        fresh = bp.get_node(slug, node.id) or node
                        fresh.check_results = results
                        if touched is not None:
                            fresh.touched = list(touched)
                        bp.write_node(slug, fresh)
                        node.check_results = results
                        node.touched = list(fresh.touched or [])
                        node.baseline = dict(fresh.baseline or {})

                    async def _settle_ownership(node_id):
                        """A finished task: what it changed, worked out while its baseline still
                        exists, and the baseline let go. For EVERY finished task, not only the ones
                        whose checks ran — a task the verifier alone accepted, or one a person marked
                        done, kept `touched == []`, and the gate it wrote then counted as independent
                        evidence for its milestone."""
                        fresh = bp.get_node(slug, node_id)
                        if fresh is None or not fresh.baseline:
                            return fresh
                        try:
                            touched, _known = await _touched_by(fresh)
                        except Exception:
                            touched = None
                        fresh = bp.get_node(slug, node_id)
                        if fresh is None or not fresh.baseline:
                            return fresh
                        if touched is not None:
                            fresh.touched = list(touched)
                            fresh.settled_at = _a_second_before(None)
                        old = fresh.baseline
                        fresh.baseline = {}
                        bp.write_node(slug, fresh)
                        bp.release_baseline(slug, old)
                        return fresh

                    def _judged_with(node) -> str:
                        """The milestone a task in an engine fix loop is judged with — "" for any
                        other task. Read off the task itself, never an ancestor: a split copies it
                        onto the pieces, and a task a planner writes under a fix task is an ordinary
                        task with a promise of its own to be judged."""
                        return (getattr(node, "fix_for", "") or "") if node is not None else ""

                    def _read_tool_name():
                        # Name the tool only if this project has not disabled it — the brief must
                        # never point at a call the run cannot make.
                        return None if "delegation_read" in set(disabled["tool"]) else "delegation_read"

                    def _leaf_task(node, feedback="", escalate=False, *, orient=None, phase=True):
                        """(task text, start_tools, model override, split ratio) for one run of a
                        leaf — everything `run_leaf` hands its sub-agent, shared with a leaf on a
                        branch (`_LeafBranches.start`). `orient` is the orientation brief when the
                        caller built it (against the tree its worktree was made from); `phase`
                        False when the caller announces the phase itself (a wave's status line)."""
                        task = f"{node.title}\n\n{node.body}\n\nAcceptance criterion: {node.acceptance}"
                        if node.interfaces:
                            task += f"\n\nInterfaces (what this task consumes/produces relative to the other tasks):\n{node.interfaces}"
                        if feedback:
                            # A rejected verdict, carried into the retry: Glyph talking, so tagged
                            # with its behaviour's name (required — every bundle carries it).
                            task += "\n\n" + tagged_task("leaf_retry_feedback",
                                                          leaf_retry_text(feedback), emit)
                        _note, _failed = take_revision(bp, slug, node)
                        if _note:
                            # The coordinator's instruction, said as what it is — and that an
                            # attempt failed only when one did.
                            task += "\n\n" + tagged_task("coordinator_revision",
                                                          coordinator_revision_text(_note, _failed),
                                                          emit)
                        # Prepend a deterministic orientation brief (blueprint path only). Empty for the
                        # first leaf / nothing-done → task text unchanged.
                        _read_tool = _read_tool_name()
                        _orient = (orient if orient is not None else
                                   bp.orientation_block(slug, node.id, goal=cur_brief,
                                                        read_tool=_read_tool))
                        if _orient:
                            task = _orient + "\n\n" + task
                        # The component frame goes ABOVE the orientation brief, and deliberately is
                        # not folded into orientation_block: that one returns "" until something is
                        # done, but the boundary has to be stated on the FIRST leaf — exactly when
                        # it matters most. "" when the project has no component map (the no-op path).
                        _frame = _component_frame(work_dir, node)
                        if _frame:
                            task = _frame + "\n\n" + task
                        _model = _esc_model if escalate else None
                        _phase = "escalate" if escalate else "execute"
                        _phase_model = _esc_model if escalate else (_exec_model or main_model or "")
                        if phase:
                            emit(ev.ActivityPhase(phase=_phase, title=node.title,
                                                  model=_phase_model, node_id=node.id))
                        # Plan leaves split themselves when they outgrow their context budget
                        # mid-run (gated on the auto-decompose setting).
                        #
                        # NOT gated on the large tier any more. That tier means "this model is
                        # capable, drop the guard rails a small one needs" — right for the guards
                        # that exist to stop a weak model looping, wrong here: a context window is
                        # physics, not judgement, and a capable model with 50k tokens can no more
                        # hold 157k than a weak one. Measured on a real run: one leaf produced 99
                        # tool calls totalling ~157k tokens of output (another, 207 calls and ~261k)
                        # against a 50k window, and because this was None the split never armed —
                        # the run compacted from 45k and then died at 50k with no way out.
                        _split = self._leaf_split_ratio()
                        # The brief handed it the id of an earlier task's cut summary; the tool that
                        # fetches it is why a plan leaf keeps delegation_read.
                        _start = (("delegation_read",)
                                  if _read_tool and f"{_read_tool}(" in _orient else ())
                        return task, _start, _model, _split

                    async def run_leaf(node, feedback="", escalate=False):
                        _machine_rejected.discard(node.id)     # a new run may change the tree
                        await _ensure_baseline(node)
                        task, _start, _model, _split = _leaf_task(node, feedback, escalate)
                        did, result = await runner_with_id(
                            task, playbook="implement", model=_model, context_split_ratio=_split,
                            start_tools=_start,
                            # its own scope, handed to its own registry — never a run-wide slot
                            component_scope=_component_scope(work_dir, node),
                            title=node.title, node_id=node.id)
                        if did in _answered_dids:
                            _leaf_answered.add(node.id)
                        return did, result

                    # Fix 3: build the verifier ONCE (when enabled) rather than recreating it
                    # on every leaf — avoids redundant closure allocation per-leaf.
                    _verifier_fn = (
                        self._make_verifier(
                            item.project_id, item.session_id, store, main_model,
                            disabled_tools, limit, sub_cap, emit, work_dir=work_dir,
                            password_provider=password_provider,
                            disabled_skills=set(disabled["skill"]),
                            cpp_allowed=_cpp, godot_fennara=_godot_fennara,
                            wire=lambda reg: (_wire_sub_shell(reg, scope=None), _wire_sub_interaction(reg)),
                            effort=run_effort, current_delegation=current_delegation,
                            evidence=_verifier_evidence, seq_lock=_flush_lock,
                                models=_models)
                        if (self.verify_enabled and self.verify_enabled()) else None
                    )
                    def _verifier_for(node):
                        """The verifier that judges this leaf: the run's one."""
                        return _verifier_fn

                    # Fix 5: error sentinel detection — runner_with_id returns "" or a string
                    # starting with "delegation failed" when the sub-agent failed. Treat that
                    # as a verification failure even when the gate is disabled.
                    from glyph.agent.loop import ERROR_RESULT_MARKERS as _CANNED
                    _ERROR_PREFIXES = ("delegation failed",) + _CANNED

                    def _is_error_result(result: str) -> bool:
                        """True for results that are not really results: empty, a failed
                        delegation, the canned no-response message, or the canned blank "Done —
                        see the actions above." — an employee who files no report has not
                        reported done. Costs at most one bounded retry when a leaf genuinely
                        finished but went silent, and that retry produces the missing report."""
                        if not result:
                            return True
                        return any(result.startswith(p) for p in _ERROR_PREFIXES)

                    async def run_command(cmd, cwd=None):
                        """Run a shell command in work_dir — or `cwd`, the repository a check read
                        out of prose was placed in (`run_synthesized_checks`); gate risky ones via
                        self.approvals."""
                        from glyph.tools.shell import is_risky
                        if (self.approvals is not None and is_risky(cmd)
                                and not self.is_auto_approved(item.session_id)):
                            if self.is_unattended(item.session_id):
                                if not _unattended_gate("shell", cmd):
                                    return 1, _Refusal("not allowed in an unattended run")
                            else:
                                decision = await self._ask_approval(item.session_id, emit, cmd,
                                                                    delegation=current_delegation)
                                if not decision:
                                    return 1, _Refusal("rejected by user")
                        try:
                            # into a file, not a pipe: a runtime that prints an error and exits
                            # loses everything past the pipe's buffer (8 KB under uvloop)
                            from glyph.tools.captured import run_shell_captured
                            return await run_shell_captured(cmd, cwd=(cwd or work_dir) or None)
                        except Exception as e:
                            return 1, str(e)

                    def _run_in(node):
                        """`run_command` in the folder this leaf is judged in (`_judge_dir`)."""
                        return run_command

                    async def _tree_probe():
                        from glyph.agent.dev_env import git_tree_snapshot

                        async def _raw_run(cmd):
                            try:
                                proc = await asyncio.create_subprocess_shell(
                                    cmd, cwd=work_dir or None,
                                    stdout=asyncio.subprocess.PIPE,
                                    stderr=asyncio.subprocess.STDOUT,
                                    executable=command_shell())
                                out, _ = await proc.communicate()
                                return proc.returncode, out.decode(errors="replace")
                            except Exception as e:
                                return 1, str(e)

                        snap = await git_tree_snapshot(work_dir, run_command=_raw_run)
                        if snap is None or not _branch_run["on"]:
                            return snap
                        # A leaf on a branch lands its work: two clean trees read the same whatever
                        # was committed. A retry that landed a commit made progress; one that landed
                        # nothing did not.
                        code, head = await _raw_run("git rev-parse HEAD")
                        return f"{head.strip()}\n{snap}" if code == 0 else None

                    async def run_baseline(cmd):
                        """Run cmd on the pre-change baseline via git stash. Returns (code, out) or None.
                        Uses a RAW subprocess runner (no approval gate) — git stash/diff are internal
                        verifier ops — and skips the stash entirely when the tree is clean (Bucket 1b)."""
                        from glyph.agent.dev_env import run_on_baseline

                        async def _raw_run(c):
                            try:
                                from glyph.tools.captured import run_shell_captured
                                return await run_shell_captured(c, cwd=work_dir or None)
                            except Exception as e:
                                return 1, str(e)

                        return await run_on_baseline(work_dir, cmd, run_command=_raw_run)

                    def _baseline_for(node):
                        """`run_baseline` for this leaf. One that LANDED is committed, not stashed:
                        its baseline is the run on the clean checkout at its first landing's `pre`,
                        or None (no baseline) when there is none. Any other leaf: `run_baseline`."""
                        recs = _landings.get(getattr(node, "id", ""), ())
                        if not recs:
                            return run_baseline

                        async def _at_pre(cmd):
                            return _regress_at.get((recs[0].pre, cmd))
                        return _at_pre

                    async def _run_after(cmd):
                        """`run_command` for a project check after the work — its result kept under
                        HEAD when the checkout is clean, as the baseline of the next landing on it."""
                        head = await _head_if_clean() if _branch_run["on"] else None
                        out = await run_command(cmd)
                        if head is not None and not isinstance(out[1], _Refusal):
                            # a refusal says nothing about the tree — it is never a baseline
                            _regress_at[(head, cmd)] = out
                        return out

                    def _after_in(node):
                        """`_run_after` in the folder this leaf is judged in (`_judge_dir`)."""
                        return _run_after

                    async def _regress_before_landing(pre: str) -> None:
                        """The project's own checks on the clean checkout at `pre` — the baseline
                        a landed leaf's regressions are judged against. Once per head: a landing's
                        `pre` is usually the head the previous leaf was judged at."""
                        from glyph.agent import accept_runner as _ar_b
                        from glyph.tools.captured import run_shell_captured
                        for c in _ar_b.detect_project_checks(work_dir):
                            cmd = c.get("cmd", "")
                            if not cmd or (pre, cmd) in _regress_at:
                                continue
                            if await _head_if_clean() != pre:
                                return            # not the tree it lands on: no baseline to take
                            try:
                                _regress_at[(pre, cmd)] = await run_shell_captured(cmd, cwd=work_dir or None)
                            except Exception as e:
                                _regress_at[(pre, cmd)] = (1, str(e))

                    async def http_get(url):
                        """HTTP GET returning status code or None on error."""
                        try:
                            import httpx
                            async with httpx.AsyncClient(timeout=5) as cx:
                                r = await cx.get(url)
                                return r.status_code
                        except Exception:
                            return None

                    async def _boundary_verdict(node) -> str:
                        """The component gate: judge what the leaf actually CHANGED, not how it did
                        it. Catches a cross-boundary write made through shell, python or an MCP
                        server exactly as it catches one made through the files tool — none of which
                        can be confined at the call site. "" when the leaf stayed inside its
                        boundary, or when this project has no component map at all."""
                        ids = list(getattr(node, "components", None) or [])
                        _dir = _judge_dir(node)
                        if not ids or not _dir:
                            return ""
                        try:
                            from glyph.agent.dev_env import changed_paths
                            from glyph.knowledge.components import ComponentStore, scope_violations
                            comps = ComponentStore(_dir).load()
                            if not comps:
                                return ""
                            changed = await changed_paths(_dir, run_command=_run_in(node))
                            # …and what it LANDED (intersected with the actual net diff from its
                            # first landing's `pre` to HEAD, so a retry that reverted a bad file
                            # from an earlier attempt is no longer rejected for it).
                            recs = _landings.get(node.id, ())
                            if recs:
                                net_diff = None
                                pre = getattr(recs[0], "pre", "") or ""
                                if pre:
                                    try:
                                        from glyph.tools.captured import run_shell_captured
                                        rc, out = await run_shell_captured(
                                            f"git diff --name-only {pre}..HEAD", cwd=_dir)
                                        if rc == 0:
                                            net_diff = {line.strip() for line in out.splitlines() if line.strip()}
                                    except Exception:
                                        net_diff = None
                                for p in _net_landed_paths(recs, net_diff):
                                    if p not in changed:
                                        changed.append(p)
                            bad = scope_violations(changed, comps, ids)
                        except Exception:
                            return ""            # a boundary check must never take a run down
                        if not bad:
                            return ""
                        listed = "\n".join(f"  {p} — owned by '{owner}'" for p, owner in bad[:10])
                        return ("This task works inside " + ", ".join(f"'{i}'" for i in ids) +
                                ", but it changed files that belong to another component:\n" +
                                listed + "\nRevert those changes and solve it from inside your own "
                                "component, using the neighbour's public interface. If that "
                                "interface does not give you what you need, say so instead — a "
                                "missing contract is not a reason to reach across the boundary.")

                    #: Leaves whose run came back stopped: never rescued as done.
                    _stopped_leaves: set[str] = set()

                    async def _judge_leaf(node, result, acceptance):
                        """The verifier's judgement of a task's own promise — except for a task the
                        engine added to make a milestone hold. That one asked the very question the
                        milestone judge had just said no to, so a promise that really was false
                        blocked the fix task three times and the milestone was never judged again:
                        no second round, no escalation. Every machine gate before this still runs;
                        what it is spared is the opinion, which the milestone's judge gives straight
                        after it, over the whole project."""
                        fresh = bp.get_node(slug, node.id) or node
                        milestone = _judged_with(fresh)
                        m = bp.get_node(slug, milestone) if milestone else None
                        own = " ".join((fresh.acceptance or "").split())
                        if m is not None and own in ("", " ".join((m.acceptance or "").split())):
                            # Only the milestone's own promise, or none: a piece with a promise of its
                            # own — split or planned under a fix task — is judged on that promise.
                            return True, (f"Judged with its milestone: '{m.title}' is judged again as "
                                          "soon as this task is done, and that judgement decides "
                                          "whether it holds.")
                        # A leaf that landed on a branch is judged over a clean tree: told where its
                        # work is — in each repository a landing of it was observed to MOVE, from
                        # the head the first such landing started at. Never the session folder's
                        # range when no landing moved it: that diff is empty, and reads as "nothing
                        # was changed" for work that landed in a sibling repository.
                        _recs = _landings.get(node.id) or ()
                        _kw = {}
                        # An unread head (`""`) is no evidence the landing moved anything: no
                        # pointer at all, on purpose, rather than one to a range nobody saw.
                        _own = next((r.pre for r in _recs if r.pre and r.post and r.pre != r.post), "")
                        if _own:
                            _kw["committed_base"] = _own
                        # Every other repository: each landing's OWN observed range, never one
                        # spanning several — what moved that repository between two landings of
                        # this task is not this task's change.
                        _ranges: dict = {}
                        for r in _recs:
                            for top, rng in (r.elsewhere or {}).items():
                                _ranges.setdefault(top, []).append(rng)
                        if _ranges:
                            _kw["committed_elsewhere"] = tuple(
                                (_repo_label(top), top, tuple(rs)) for top, rs in _ranges.items())
                        # …and, in a project of several repositories, which ones its work is in.
                        _where = await _where_note(node)
                        if _where:
                            _kw["where"] = _where
                        # …and the files its own runs wrote, by absolute path, with the kind of
                        # deliverable they make — as the top-level gate does. Git cannot point at a
                        # document outside every repository; the run saw itself write it.
                        _mine = _leaf_writes.get(node.id) or {}
                        if _mine.get("paths"):
                            from glyph.agent.loop import _is_doc_file
                            from glyph.agent.verification import deliverable_kind
                            try:
                                _git_saw, _ = await _touched_by(node)
                            except Exception:
                                _git_saw = None
                            # What else changed in a repository — through a shell, say — is not prose:
                            # a leaf is a document only if git saw no other kind of file change.
                            _code = bool(_mine.get("code")) or any(
                                not _is_doc_file(p) for p in (_git_saw or ()) if p)
                            _kw["changed"] = tuple(_mine["paths"])
                            _kw["kind"] = deliverable_kind(_kw["changed"], code_changed=_code)
                        from glyph.agent.report import claim_for_verifier
                        return await _verifier_for(node)(
                            # The report first: the verifier reads the head of the claim, and the
                            # block sits at the end of a long message (agent/report.py).
                            [{"role": "assistant", "content": claim_for_verifier(result)}],
                            task=f"{node.title}\n\n{node.body}".strip(),
                            acceptance=acceptance, node_id=node.id, reference=getattr(node, "reference", "") or "",
                            **_kw)

                    async def verify_leaf(node, result):
                        from glyph.agent.verification import joined_verdict
                        _verif_phase_model = _models.verification or main_model or ""
                        emit(ev.ActivityPhase(phase="verify", title=node.title,
                                              model=_verif_phase_model, node_id=node.id))
                        if _is_error_result(result):
                            return False, result or "sub-agent returned empty result"
                        if (result or "").lstrip().startswith("⏹"):
                            # A run that was stopped did not finish, whatever a check that was already
                            # green says about the tree. (The walk puts a stopped task back in line
                            # before it gets here; this is the same rule for any other way in.)
                            _stopped_leaves.add(node.id)
                            return False, result
                        # Boundary first: a leaf that crossed its component fails whether or not the
                        # code it wrote happens to work.
                        _crossed = await _boundary_verdict(node)
                        if _crossed:
                            _machine_rejected.add(node.id)
                            return False, _crossed
                        from glyph.agent import accept_runner as _ar
                        explicit = list(node.checks or [])
                        # Task 6: verification floor — synthesize a file_exists smoke check from
                        # acceptance text when no explicit checks are defined, so a greenfield leaf
                        # with a clearly-named output file gets at least one machine signal.
                        if not explicit:
                            # A command the planner WROTE ("Run `…`; exit code is 0") is a fact and
                            # is not a smoke guess — a failure of it is real signal, so it must not
                            # take the fall-through path a wrong path-guess takes.
                            cmd_check = _ar.extract_command_check(node.acceptance or "")
                            if cmd_check:
                                explicit, synthesized_smoke = [cmd_check], False
                            else:
                                smoke = _ar.extract_path_check(node.acceptance or "")
                                explicit = [smoke] if smoke else []
                                synthesized_smoke = bool(smoke)
                        else:
                            synthesized_smoke = False
                        # Read out of the acceptance prose by Glyph, not written as a check by the
                        # planner: its path is relative to wherever the work is.
                        synthesized = bool(explicit) and not list(node.checks or [])
                        auto = _ar.detect_project_checks(_judge_dir(node))
                        _suites, _not_judged_here = await _work_suites(node)
                        if _suites and _not_judged_here and not _branch_run["on"]:
                            # The task changed nothing in the judged folder's repository, and in a
                            # run without copies its baseline is a stash of that unchanged tree: a
                            # pass could only be stamped "not the work", a failure fails there too.
                            # (In copies its baseline is the head before the landing, and a sibling's
                            # change that broke it is a real regression — so there it still runs.)
                            auto = []
                        # Explicit checks keep the project folder: the planner writes them from there
                        # (`cd web && …`, `web/x.ts`), and the verdict must not depend on the walk.
                        # A check Glyph read out of prose looks where the work is: the session
                        # folder, then each repository the task changed, then every part.
                        if synthesized:
                            ex_out = await _ar.run_synthesized_checks(
                                explicit, work_dir, elsewhere=lambda: _elsewhere(node),
                                run_command=run_command, http_get=http_get)
                        else:
                            ex_out = await _ar.run_checks(explicit, work_dir, run_command=run_command, http_get=http_get)
                        rg_out = await _ar.run_project_regression(auto, run_after=_after_in(node),
                                                                  run_baseline=_baseline_for(node))
                        if _suites:
                            _w_out = await _work_regression(_suites)
                            rg_out = {"ok": rg_out["ok"] and _w_out["ok"],
                                      "ran": rg_out["ran"] + _w_out["ran"],
                                      "results": rg_out["results"] + _w_out["results"]}
                        # If the only check that ran was the synthesized smoke AND it failed →
                        # treat as zero signal (a wrong path-guess must never block without verifier).
                        if _ar.synthesized_smoke_should_fall_through(synthesized_smoke, ex_out, rg_out):
                            # Smoke failed → fall through to verifier (same path as zero-checks).
                            # the large tier only skips the verifier when a machine check gave a
                            # SIGNAL — a failed path-guess is zero signal, so the verifier runs.
                            if _verifier_fn is None:
                                return True, "unverified — verification is disabled"
                            return await _judge_leaf(node, result, node.acceptance or "")
                        ran = ex_out["ran"] + rg_out["ran"]
                        broken, unjudged, broken_report = [], [], ""
                        if ran > 0:
                            all_results = ex_out["results"] + rg_out["results"]
                            # Which of these checks did this leaf write itself? m5-01's commit added
                            # the test AND the manifest entry that runs it, and `npm run verify:all`
                            # then ran that very script — against a stub rig — and closed the task.
                            # Judged on what THIS leaf changed, in every repository of the project,
                            # and stamped on the results BEFORE they are stored.
                            _touched, _known = await _touched_by(node)
                            # The suite runs only where the leaf is judged. A task whose every change
                            # is in another repository of the project did nothing that suite tests:
                            # green there says nothing about its work, so it may not close the task.
                            _not_here = await _changed_only_elsewhere(
                                None if _touched is None else
                                [os.path.normpath(os.path.join(work_dir, p)) for p in _touched if p],
                                _judge_dir(node))
                            if _not_here:
                                for r in rg_out["results"]:
                                    if not r.get("repo"):
                                        r["not_the_work"] = _not_here
                            _record_verdict_inputs(node, all_results, _touched, _known)
                            # A check that could not run (the planner's command is wrong, not the
                            # work) is passed=None: it neither blocks nor vouches. The acceptance it
                            # was written to test is then judged by the verifier, told why.
                            broken = [r for r in all_results if r.get("broken") and not r.get("unjudged")]
                            # A check Glyph read out of prose and could not place: it was not run,
                            # so it neither blocks nor vouches, and the verifier judges its promise.
                            unjudged = [r for r in all_results if r.get("unjudged")]
                            if broken:
                                emit(ev.Notice(message=(
                                    f"⚠ A check for '{node.title}' could not run — "
                                    f"{broken[0]['broken']}. It is not counted against the task.")))
                            if unjudged:
                                emit(ev.Notice(message=(
                                    f"⚠ A check for '{node.title}' could not be judged — "
                                    f"{unjudged[0]['broken']}. It is not counted against the task.")))
                            if broken or unjudged:
                                broken_report = _ar.format_results({"results": broken + unjudged})
                            # a run where EVERYTHING was skipped (no/red baseline) produced zero
                            # actual signal — that is the zero-checks case wearing a disguise, so
                            # it falls to the verifier instead of a trivial accept_verdict pass
                            if any(r.get("passed") is not None for r in all_results):
                                # A check this leaf wrote itself is never a rejection; it just may
                                # not be the thing that closes the task, because closing it here is
                                # what silences the verifier below.
                                passed, warnings, _independent = _ar.accept_verdict(
                                    all_results, is_own=_ar.not_independent)
                                if _touched is None:
                                    warnings = [*warnings, (
                                        "could not read what this task changed in any of the "
                                        "project's repositories, so no check was treated as its own")]
                                elif not _known:
                                    warnings = [*warnings, _HISTORY_UNKNOWN]
                                report = "\n".join(p for p in (_ar.format_results(ex_out), _ar.format_results(rg_out), *warnings) if p)
                                if not passed:
                                    _machine_rejected.add(node.id)
                                    return False, report
                                if broken:
                                    # A check that could not run never approves anything by itself —
                                    # its classification is a judgement about the check, and being
                                    # wrong about it must cost a verification, never a false done.
                                    if _verifier_fn is None:
                                        return False, (report + "\nA check could not run and there is "
                                                       "no verifier to judge what it was for.")
                                    ok, v_report = await _judge_leaf(
                                        node, result,
                                        _ar.acceptance_with_broken_checks(node.acceptance or "",
                                                                          broken + unjudged))
                                    return ok, joined_verdict(v_report, report)
                                if unjudged and _verifier_fn is not None:
                                    # The check meant to speak for the acceptance never ran: what
                                    # passed is not evidence for that promise, so the judge decides.
                                    ok, v_report = await _judge_leaf(
                                        node, result,
                                        _ar.acceptance_with_broken_checks(node.acceptance or "", unjudged))
                                    return ok, joined_verdict(v_report, report)
                                if not _independent and _verifier_fn is not None:
                                    # Nothing that passed was independent of this task. That is not
                                    # a rejection — it is the zero-signal case wearing a green
                                    # jumper, the same shape as a skipped regression or a failed
                                    # path-guess, so it goes to the judge instead of closing here.
                                    ok, v_report = await _judge_leaf(node, result, node.acceptance or "")
                                    return ok, joined_verdict(v_report, report)
                                return passed, report
                        # Zero machine checks — the LLM verifier is the ONLY remaining signal, so
                        # it runs whenever enabled (the large tier no longer skips it here: with
                        # zero signal there is nothing "redundant" about it). Disabled → pass
                        # through, on the record.
                        if _verifier_fn is None:
                            if broken:
                                return False, (broken_report + "\nNo check could run and there is no "
                                               "verifier to judge the work.")
                            # the user's explicit choice — pass through, but say so on the record
                            # instead of a silent blank
                            return True, "unverified — verification is disabled"
                        ok, report = await _judge_leaf(
                            node, result,
                            _ar.acceptance_with_broken_checks(node.acceptance or "", broken + unjudged))
                        return ok, joined_verdict(report, broken_report)

                    #: Why each task that blocked in THIS run blocked — a fix task's reason is what its
                    #: next round is told.
                    _block_reasons: dict[str, str] = {}

                    #: The last verdict on each leaf — (the answer it judged, passed, why) — what its
                    #: completion report is built from (`_record_report`). The executor hands `on_done`
                    #: the answer but never the verdict, and `on_blocked` neither. A verdict is only
                    #: ever about the answer it judged: a run that stops before judging (STUCK, SPLIT, a
                    #: refused landing) leaves an EARLIER attempt's verdict here, and that is not its.
                    _verdicts: dict[str, tuple[str, bool, str]] = {}

                    async def _judged(n, r):
                        ok, text = await _observed(verify_leaf, n, r)
                        _verdicts[n.id] = (r or "", bool(ok), text or "")
                        if (r or "").lstrip().startswith("⏹") or _is_error_result(r):
                            # A stopped run, or one that never reached its model (or its worktree,
                            # or returned nothing): no verdict on work that heard the coordinator's
                            # instruction. It stays, and the retry hears it again.
                            _kept = bp.get_node(slug, n.id)
                            if _kept is not None and _kept.retry_note:
                                n.retry_note, n.retry_failed = _kept.retry_note, _kept.retry_failed
                        else:
                            # A verdict on an attempt that heard the instruction (a revise only
                            # reaches a task that is not running): said, and judged — so no retry
                            # and no later run hears it again.
                            settle_revision(bp, slug, n)
                        return ok, text

                    def _stopped_unjudged(feedback: str) -> str:
                        return ("stopped before it could be judged"
                                + (f": {feedback}" if feedback else ""))

                    async def _changes_of(node) -> dict | None:
                        """Per repository, the paths this task changed — read off git, never the
                        model's word. None when nothing could be read."""
                        try:
                            if await _nowhere_else(node):
                                # The ordinary one-repository run: nowhere else to look, so the tree
                                # is not fingerprinted for other repositories (`_nowhere_else`).
                                touched, _known = await _touched_by(node)
                                paths = (None if touched is None else
                                         [os.path.normpath(os.path.join(work_dir, p)) for p in touched if p])
                                top = await _top_of(work_dir)
                                tops = [top] if top else []
                            else:
                                paths, tops = await _work_of(node)
                        except Exception:
                            return None
                        if paths is None:
                            return None
                        real_tops = [(t, os.path.realpath(t)) for t in tops]
                        out: dict[str, list[str]] = {}
                        for p in paths:
                            rp = os.path.realpath(p)
                            top = next((t for t, rt in real_tops
                                        if rp == rt or rp.startswith(rt + os.sep)), None)
                            label = _repo_label(top) if top else "outside the project's repositories"
                            rel = os.path.relpath(rp, os.path.realpath(top)) if top else p
                            out.setdefault(label, []).append(rel)
                        return {k: sorted(v)[:200] for k, v in out.items()}

                    async def _record_report(node, verdict: str, reason: str,
                                             answer: str | None = None) -> None:
                        """The task's completion report on its node: its own lines (agent/report.py)
                        plus what code knows — what changed, the checks, the verdict and why. `answer`
                        is the final answer when the caller knows it; None reads the last run's answer
                        off its delegation row. Never raises: it runs ahead of the ownership settle and
                        the block card, which a failure here must not skip."""
                        try:
                            from glyph.agent.report import parse_report, with_facts
                            fresh = bp.get_node(slug, node.id)
                            if fresh is None:
                                return
                            if answer is None:
                                answer = ""
                                if fresh.delegation_id:
                                    try:
                                        row = await self.db.get_delegation(fresh.delegation_id)
                                        answer = (row or {}).get("result") or ""
                                    except Exception:
                                        answer = ""
                            report = with_facts(parse_report(answer), changes=await _changes_of(fresh),
                                                checks=fresh.check_results, verdict=verdict,
                                                reason=reason)
                            fresh = bp.get_node(slug, node.id) or fresh      # read again after the awaits
                            fresh.report = report
                            bp.write_node(slug, fresh)
                        except Exception:
                            traceback.print_exc()

                    #: Tasks left blocked in this walk, with their PER_TASK_ACTIONS count then: one that
                    #: blocks again was put back in line since — by the coordinator (counted by its
                    #: tool) or by its card's Retry (counted in `on_blocked`).
                    _left_blocked: dict[str, int] = {}

                    async def _raise_card(node, feedback) -> bool:
                        """The decision card for a blocked task — Retry / Break down / Skip / Mark
                        done — and one inbox notification. False when nobody can be asked (no
                        approvals, or a run nobody watches): the Notice already on record is then the
                        whole account of why it stopped."""
                        if self.approvals is None or self.is_unattended(item.session_id):
                            return False
                        # The same task blocking again — the engine's own next round of a milestone
                        # revives every blocked task — is the same decision, not a new one: its card
                        # is shown again under the id it already has, and the inbox is not told twice.
                        bid = next((b for b, key in self._blocked_cards.items()
                                    if key == (item.session_id, node.id)), None)
                        asked_before = bid is not None
                        bid = bid or uuid.uuid4().hex
                        # Remember which task this card belongs to, so answering it later acts on
                        # the NODE. Nothing awaits the answer any more (see below), so a decision
                        # that arrives after the run has moved on still lands somewhere.
                        self._blocked_cards[bid] = (item.session_id, node.id)
                        emit(ev.BlockedTask(id=bid, task_id=node.id, title=node.title,
                                            feedback=feedback or ""))
                        await flush_persist()   # progress-so-far + the block reason, before moving on
                        # Stuck is as loud as done: one inbox notification per block, immediately —
                        # the decision card is session-gated in the UI, so without this a blocked
                        # task was invisible from any other session.
                        if not asked_before:
                            try:
                                await notifier(f"Blocked: {node.title}",
                                               (feedback or "This task needs a decision from you. The "
                                                "rest of the plan is continuing.")[:400])
                            except Exception:
                                pass
                        # DO NOT WAIT. This used to `await approvals.request(bid, timeout=24h)`, so a
                        # single task that could not be rescued froze a plan with 25 others behind
                        # it — and the queue worker runs one item at a time, so it froze every other
                        # session too. Measured: task 03a blocked at 02:28 and the plan sat there for
                        # six hours because the person it was waiting for was asleep.
                        #
                        # The card stays answerable and the task stays `blocked`; the run carries on
                        # to the next leaf and reports what it could not finish. Answering the card,
                        # or pressing Reset on the task, puts it back to `todo` for the next run.
                        return True

                    async def on_blocked(node, feedback):
                        from glyph.agent.verification import NoVerdict as _NoVerdict
                        _v = _verdicts.get(node.id)
                        _unverified = isinstance(feedback, _NoVerdict)
                        if _unverified:
                            # Its verifier gave no verdict: not judged, and said as that — the line
                            # says why. Never "rejected", which is a finding nobody made.
                            await _record_report(node, "unjudged", str(feedback),
                                                 answer=_v[0] if _v is not None else None)
                        elif _v is not None and not _v[1] and _v[2] == (feedback or ""):
                            # The judgement that blocked it: the answer it judged, rejected as said.
                            await _record_report(node, "rejected", feedback or "", answer=_v[0])
                        else:
                            # It ended without being judged (STUCK, SPLIT, a refused landing…): the
                            # feedback is what happened, and an earlier attempt's verdict is not its.
                            # The sentinel is read HERE, to class it — and shown nowhere.
                            from glyph import config as _cfg_sent
                            from glyph.agent.plan_executor import without_sentinel
                            _stuck = (feedback or "").startswith(
                                (_cfg_sent.STUCK_SENTINEL, _cfg_sent.SPLIT_SENTINEL))
                            feedback = without_sentinel(feedback or "")
                            await _record_report(node, "unjudged", _stopped_unjudged(feedback),
                                                 answer=(feedback if _stuck else None))
                        # Everything below is said — to the person, the coordinator, the card.
                        _block_reasons[node.id] = feedback or ""
                        _m = _judged_with(bp.get_node(slug, node.id) or node)
                        _mnode = bp.get_node(slug, _m) if _m else None
                        if _mnode is not None:
                            # A round of the engine's own fix loop is never a decision card: with
                            # rounds left it gets its next round when this pass of the plan ends, and
                            # at the cap its milestone is handed over once, by the milestone's own
                            # escalation — a card and a "Blocked:" on top said the same thing twice more.
                            if item.session_id in self._stop_sessions:
                                emit(ev.Notice(message=(
                                    f"⏹ Stopped before '{_mnode.title}' was made to hold — run the "
                                    "plan again to carry on.")))
                            elif int(_mnode.fix_rounds or 0) < MILESTONE_FIX_ROUNDS:
                                emit(ev.Notice(message=(
                                    f"🚧 This attempt to make '{_mnode.title}' hold did not get there: "
                                    f"{feedback or 'it was blocked'} — it gets another round when the "
                                    "rest of the plan has run.")))
                            else:
                                emit(ev.Notice(message=(
                                    f"🚧 '{_mnode.title}' still could not be made to hold: "
                                    f"{feedback or 'it was blocked'} — it is handed to you.")))
                            await flush_persist()
                            # The coordinator hears it and may stop the plan; the task itself is the
                            # milestone fix loop's, and no coordinator tool changes it.
                            if not _coord.halted:
                                await _coord.turn(_coordmod.Event(kind="blocked", node_id=node.id,
                                                                  title=node.title, detail=feedback or ""))
                                await flush_persist()
                            return "skip"
                        if item.session_id in self._stop_sessions:
                            # You stopped the run: nothing is put to you on the way out. The task is
                            # back in line for the next run like every other blocked one.
                            emit(ev.Notice(message=f"🚧 Task '{node.title}' did not get there before the Stop: {feedback or 'it was blocked'}"))
                            await flush_persist()
                            return "skip"
                        # Always record WHY a task blocked (persisted note) so a refresh shows the reason —
                        # whatever happens to it next.
                        emit(ev.Notice(message=(
                            f"⚠️ Task '{node.title}' could not be verified and waits for you: {feedback}"
                            if _unverified else
                            f"🚧 Task '{node.title}' is blocked: {feedback or 'needs your decision to continue'}")))
                        await flush_persist()
                        # A new block: any card it had was withdrawn when it went back in line.
                        _coord_state.carded.discard(node.id)
                        _left = _left_blocked.pop(node.id, None)
                        if _left is not None and _coord_state.per_task.get(node.id, 0) == _left:
                            # It was left blocked earlier in this walk and nothing of the
                            # coordinator's put it back: its card's Retry (or Reset) did. That is a
                            # retry of a blocked task too, and counts against PER_TASK_ACTIONS.
                            _coord_state.per_task[node.id] = _left + 1
                        # The coordinator decides first (spec 2026-10-02 §2): it may revise the task,
                        # split it, cancel it or ask the person. Left blocked, the person gets the
                        # card exactly as before — also when its turn failed or timed out.
                        _acted = _coord_state.per_task.get(node.id, 0)
                        if not _coord.halted:
                            # A coordinator that stopped the plan is asked nothing more: the task
                            # goes straight to its card, as before the coordinator existed.
                            await _coord.turn(_coordmod.Event(kind="blocked", node_id=node.id,
                                                              title=node.title, detail=feedback or ""))
                            await flush_persist()
                        fresh = bp.get_node(slug, node.id)
                        if fresh is None:
                            return "skip"
                        if fresh.status == "cancelled":
                            return "cancelled"
                        if fresh.children or fresh.status == "todo":
                            # Back in line — split, revised, or given a task under it. Each retry of
                            # a blocked task counts against its PER_TASK_ACTIONS (spec §2), whatever
                            # put it back: the tool that did counted it; anything else counts here.
                            if _coord_state.per_task.get(node.id, 0) == _acted:
                                _coord_state.per_task[node.id] = _acted + 1
                            return "decompose" if fresh.children else "retry"
                        if fresh.status != "blocked":
                            # Settled while it was looked at — a person's Mark done, say: nothing
                            # left to decide, so no card.
                            return "skip"
                        _left_blocked[node.id] = _coord_state.per_task.get(node.id, 0)
                        if item.session_id in self._stop_sessions:
                            return "skip"           # stopped while it was looked at: no card on the way out
                        if node.id not in _coord_state.carded and await _raise_card(fresh, feedback):
                            _coord_state.carded.add(node.id)
                        return "skip"

                    from glyph.agent.dev_env import (commit_files, commit_task, ensure_git_baseline,
                                                     parts_hold_the_history)
                    if parts_hold_the_history(work_dir, _part_roots):
                        # The parent folder of a multi-repository project (2026-09-26): baselined, it
                        # was `git init`ed with every part inside it added, and Glyph committed there
                        # after each task. The parts are the repositories; this folder is none.
                        _baseline = {"owned": False}
                    else:
                        _baseline = await ensure_git_baseline(work_dir, run_command=run_command)

                    def _mark_owed(force=()):
                        from glyph.agent.milestones import mark_owed
                        try:
                            mark_owed(lambda: bp.list_nodes(slug), lambda i: bp.get_node(slug, i),
                                      lambda n: bp.write_node(slug, n), force=force)
                        except Exception:
                            traceback.print_exc()

                    def _status_changed(nid, st):
                        if st == "done":
                            # Owed a judgement from the moment it rolls up: the sweep that judges it
                            # runs only when the walk ends, and a process that died in between — in
                            # a commit, the coordinator's turn, the ownership settle — left a Done
                            # nobody gave.
                            if _verifier_fn is not None:
                                _mark_owed(force=[nid])
                            self.withdraw_cards(item.session_id, nid)
                        elif st == "cancelled":
                            # Settled without being done: not a question for anyone any more.
                            self.withdraw_cards(item.session_id, nid)
                        elif st in ("todo", "in_progress"):
                            # Back in line, running again or split: not a question for anyone now.
                            self.withdraw_cards(item.session_id, nid, forget=False)
                            if st == "in_progress":
                                # A new attempt starts with no verdict. An older attempt's passing
                                # checks, left on the task, are what reset_for_rerun reads on the
                                # next run: a task interrupted here came back done without running,
                                # on evidence about work that had since been redone.
                                _fresh = bp.get_node(slug, nid)
                                if _fresh is not None and _fresh.check_results and not _fresh.children:
                                    _fresh.check_results = []
                                    bp.write_node(slug, _fresh)
                        emit(ev.BlueprintUpdated())

                    async def _on_done(node, result):
                        await flush_persist()  # persist this leaf's activity now (visible on refresh)
                        self.withdraw_cards(item.session_id, node.id)
                        # Its report, BEFORE the ownership settle: what it changed is read against
                        # the baseline, which the settle lets go.
                        _v = _verdicts.get(node.id)
                        if _v is not None and _v[0] == (result or ""):
                            from glyph.agent.verification import NoVerdict as _NoVerdict
                            _ok, _why = _v[1], _v[2]
                            _verdict = "approved" if _ok else "rescued"
                            _reason = (_why if _ok else
                                       f"its acceptance check passed; {_why}"
                                       if isinstance(_why, _NoVerdict) else
                                       "its acceptance check passed after the run was rejected"
                                       + (f": {_why}" if _why else ""))
                        else:
                            # Judged on an earlier attempt only, or not at all: the final run was
                            # not rejected by anyone, and the verdict on the old one is not its.
                            _verdict = "rescued"
                            _reason = ("its acceptance check passed; the run "
                                       + _stopped_unjudged(result or ""))
                        await _record_report(node, _verdict, _reason, answer=result or "")
                        # Accepted work is no longer "this task's own, unvouched for": a person who
                        # later reopens it starts a new attempt against the tree as it is then.
                        # `touched` stays, recorded here whatever closed the task — a milestone is
                        # judged against what its tasks changed.
                        _settled = await _settle_ownership(node.id)
                        if _settled is not None:
                            node.touched = list(_settled.touched or [])
                            node.baseline = {}
                        # BEFORE the ownership guard: the next task's brief needs this whether or not
                        # Glyph owns the repository. Only committing is gated below.
                        record_leaf_result(bp, slug, node, result)
                        if _verifier_fn is not None:
                            # What it did and changed is on record now: a milestone judged about the
                            # work before this is owed a judgement again from here, not only at the
                            # sweep a process may never reach.
                            _mark_owed()
                        _recs = _landings.get(node.id)
                        if _recs:
                            # A leaf on a branch: its work is committed already, by its landings —
                            # in the person's repository as in one Glyph owns. What they changed is
                            # its files; committing now would find nothing and record `[]`.
                            _files = list(dict.fromkeys(p for r in _recs for p in r.paths))
                            _fresh = bp.get_node(slug, node.id) or node
                            node.result_files = _files
                            _fresh.result_files = _files
                            bp.write_node(slug, _fresh)
                            return
                        if not _baseline.get("owned") or not work_dir:
                            return

                        async def _raw(cmd):
                            try:
                                proc = await asyncio.create_subprocess_shell(
                                    cmd, cwd=work_dir or None,
                                    stdout=asyncio.subprocess.PIPE,
                                    stderr=asyncio.subprocess.STDOUT,
                                    executable=command_shell())
                                out, _ = await proc.communicate()
                                return proc.returncode, out.decode(errors="replace")
                            except Exception as e:
                                return 1, str(e)

                        _, _before = await _raw("git rev-parse HEAD")
                        _before = (_before or "").strip() or None
                        await commit_task(work_dir, node.id, node.title, run_command=run_command)
                        # The answer itself was recorded above; what ownership adds is the file
                        # list, which only exists because Glyph made the commit. Fresh read for the
                        # same reason record_leaf_result uses one.
                        _files = await commit_files(work_dir, run_command=_raw, since=_before)
                        _fresh = bp.get_node(slug, node.id) or node
                        node.result_files = _files
                        _fresh.result_files = _files
                        bp.write_node(slug, _fresh)

                    # Fix 4: outer _run already set "running" at line ~638; don't double-set.
                    # Fix 1: use the plan summary's complete flag to set the honest status.
                    _was = {n.id: n.status for n in bp.list_nodes(slug)}
                    bp.reconcile_done(slug)   # roll up parents from already-done children (legacy trees)
                    bp.reset_for_rerun(slug)
                    for _n in bp.list_nodes(slug):
                        # What these two moved is a status change like any other: a milestone rolled
                        # up to done is owed its judgement, and a task taken back into line is not
                        # waiting for anyone's decision.
                        if _was.get(_n.id) != _n.status and _n.status in ("done", "todo", "cancelled"):
                            _status_changed(_n.id, _n.status)

                    # Context-based decomposition (no preemptive char-count sweep): a leaf that outgrows
                    # its context budget mid-execution stops early and is decomposed HERE into smaller
                    # subtasks — measured from actual usage, not guessed from the task's description length.
                    _auto_decompose_on = self._context_decompose_on()

                    async def _machine_check(node) -> bool:
                        """Did this task's work actually get done, whatever its run did?

                        Asked only on the path to `blocked`, and it may only ever RESCUE — False
                        changes nothing, so a wrong guess cannot mark unfinished work done. The
                        acceptance is a command with an exit code; everything that leads to a block
                        is opinion. Observed: a task blocked because its split found no children,
                        while its acceptance (seven greps over one scene file) passed."""
                        if not work_dir or node is None:
                            return False
                        if node.id not in _leaf_answered:
                            return False          # no model call on this leaf came back: nothing ran
                        if node.id in _machine_rejected:
                            return False          # a check, regression or boundary already said no
                        if node.id in _stopped_leaves:
                            return False          # it was stopped, not finished
                        # Imported HERE: `_ar` in verify_leaf is that function's local, and reading it
                        # from this sibling raised NameError — which the executor treats as "not
                        # proved", so this rescue silently never ran. Turning it on showed what it
                        # had never been asked to respect: it may only overrule OPINION, never a
                        # machine verdict verify_leaf would have reached.
                        from glyph.agent import accept_runner as _ar
                        if await _boundary_verdict(node):
                            return False          # still crosses its component: a machine fact
                        explicit = list(getattr(node, "checks", None) or [])
                        read_from_prose = False
                        if not explicit:
                            # a command only: a guessed path passes on a file that was already
                            # there before the task began, and nothing here would know
                            found = _ar.extract_command_check(getattr(node, "acceptance", "") or "")
                            explicit = [found] if found else []
                            read_from_prose = bool(found)
                        if not explicit:
                            return False          # nothing machine-checkable — the human decides
                        try:
                            # Explicit checks keep the project folder, where the planner wrote them;
                            # one read out of the acceptance runs where the file it names is.
                            if read_from_prose:
                                out = await _ar.run_synthesized_checks(
                                    explicit, work_dir, elsewhere=lambda: _elsewhere(node),
                                    run_command=run_command, http_get=http_get)
                            else:
                                out = await _ar.run_checks(explicit, work_dir,
                                                           run_command=run_command, http_get=http_get)
                        except Exception:
                            return False
                        results = out.get("results") or []
                        if not out.get("ran") or any(r.get("broken") for r in results):
                            return False          # ran nothing / a check that could not run proves nothing
                        # The run itself failed and no model is in the loop: every check must agree,
                        # and at least one must have EXERCISED the work — a file that exists or holds
                        # a string may have been there before the task.
                        if any(r.get("passed") is False for r in results):
                            return False
                        if not any(r.get("type") in _ar._FUNCTIONAL and r.get("passed") is True
                                   for r in results):
                            return False
                        # …and at least one of those must be evidence this task did not write
                        # itself. Without this, the rescue re-runs the very check verify_leaf
                        # refused to close on, passes it again, and marks the leaf done — undoing
                        # the gate one branch above at the cost of two more sub-agent runs.
                        _rescue_touched, _rescue_known = await _touched_by(node)
                        _stamp_own(results, _rescue_touched, _rescue_known)
                        if not any(r.get("type") in _ar._FUNCTIONAL and r.get("passed") is True
                                   and not _ar.not_independent(r) for r in results):
                            return False
                        try:
                            rg_out = await _ar.run_project_regression(
                                _ar.detect_project_checks(_judge_dir(node)),
                                run_after=_after_in(node), run_baseline=_baseline_for(node))
                            # …and where the work is: a rescue must not close a task that broke the
                            # suite of the repository it changed.
                            _suites, _ = await _work_suites(node)
                            if _suites:
                                rg_out = {**rg_out, "results": (rg_out.get("results") or [])
                                          + (await _work_regression(_suites))["results"]}
                        except Exception:
                            return False
                        rg_results = rg_out.get("results") or []
                        if any(r.get("passed") is False for r in rg_results):
                            return False          # it broke something that passed before it
                        # the whole record, never a subset — stamped as one, and written on a
                        # fresh read so the baseline recorded since this node was read survives
                        _record_verdict_inputs(node, results + rg_results, _rescue_touched, _rescue_known)
                        emit(ev.Notice(message=(
                            f"✅ '{node.title}' was about to be blocked, but its acceptance "
                            f"check passes — the work is there. Marking it done.")))
                        return True

                    async def _on_over_context(node):
                        # Write this leaf down FIRST. A boundary is a boundary: there are flushes
                        # for a leaf that finished and for one that blocked, and there was none for
                        # one that split — so its whole record stayed in memory until the run ended.
                        # On a real run, "Main-menu shell" worked 70 minutes, split, and persisted
                        # zero steps, zero messages and zero of the screenshots its user watched it
                        # take. The run later died and took all of it. They were never missing; they
                        # had never been written.
                        await flush_persist()
                        # A task that could not fit in one focused context is the strongest evidence
                        # its component is too big. Idempotent per (session, node) so the retry loop
                        # can't manufacture its own split evidence.
                        try:
                            _cids = list(getattr(node, "components", None) or [])
                            if _cids and hasattr(store, "project_dir"):
                                from glyph.knowledge.component_metrics import MetricsStore
                                MetricsStore(str(store.project_dir)).record_split(
                                    _cids, item.session_id, node.id)
                        except Exception:
                            pass                 # measurement must never break the run it measures
                        # A chain of splits has a bottom: each split only moves the same too-big
                        # work one level down, and nothing else ever ends the chain. Past the limit
                        # the task blocks — with the reason, which the coordinator and its card read.
                        from glyph.knowledge.blueprint import CONTEXT_SPLIT, context_split_depth
                        _depth = context_split_depth(bp, slug, node)
                        if _depth >= MAX_CONTEXT_SPLIT_DEPTH:
                            return (f"too large for one context, and already split {_depth} levels "
                                    "deep — it is not split again")
                        _before = list(node.children or [])
                        await self._architect_decompose(bp, slug, node, emit=emit,
                                                        main_model=main_model or "",
                                                        effort=run_effort, models=_models)
                        _after = bp.get_node(slug, node.id)
                        _new = [c for c in (_after.children if _after else []) if c not in _before]
                        for _cid in _new:
                            _piece = bp.get_node(slug, _cid)
                            if _piece is not None and not _piece.added_by:
                                _piece.added_by = CONTEXT_SPLIT
                                bp.write_node(slug, _piece)
                        return bool(_new)

                    # The coordinator (spec 2026-10-02 §2): one voice that holds the walk — asked at
                    # every settle, before a blocked task's card, when the person speaks and once at
                    # the end. The main model on a client of its own at reasoning effort "low", so
                    # the run's own effort is untouched; one per walk. Code keeps every guarantee
                    # (agent/coordinator_tools.py).
                    from glyph.agent import coordinator as _coordmod
                    from glyph.agent.coordinator_tools import (CoordinatorHooks, CoordinatorState,
                                                               plan_tools as _plan_tools)
                    from glyph.builtin.tools import TaskDecomposeTool as _TDT, TaskWriteTool as _TWT
                    _coord_llm = self._llm_for(main_model or None, _models)
                    _set_effort(_coord_llm, "low")

                    def _coord_writer(cls):
                        t = cls()
                        t.db, t.session_id = self.db, item.session_id
                        t.fallback_dir = str(store.project_dir) if hasattr(store, "project_dir") else None
                        t.engine, t.emit = _engine, emit
                        return t

                    # Wired like the run's own task_write / task_decompose; never changed (each
                    # guarded write runs on a copy), so one pair serves every turn.
                    _coord_writers = (_coord_writer(_TWT), _coord_writer(_TDT))
                    _coord_state = CoordinatorState(
                        # The walk's action cap is 3 × the tasks as they are when it starts.
                        bp, slug, tasks=sum(1 for n in bp.list_nodes(slug) if not n.children),
                        hooks=CoordinatorHooks(
                            # The executor's own status hook: a cancel that rolls a milestone up to
                            # done is announced as any completion is, so it is owed its judgement.
                            emit=emit, status_changed=_status_changed, raise_card=_raise_card,
                            notify=notifier,
                            unattended=lambda: self.approvals is None or self.is_unattended(item.session_id)))

                    def _coord_tools(_state):
                        # Built anew for every turn: a turn's own bounds (ask_person's
                        # ASKS_PER_TURN) live on its tools.
                        return [*_coordmod.read_only_tools(work_dir=work_dir or "",
                                                           part_roots=list(_part_roots or []),
                                                           db=self.db, session_id=item.session_id),
                                *_plan_tools(_state, *_coord_writers)]

                    async def _coord_history():
                        return await self._build_history(item.session_id, utility_llm, limit,
                                                         model=main_model or "", large=_large, budget=_budget, summary_llm=llm)

                    def _take_said() -> str:
                        from glyph.agent.interject import pending_question
                        return pending_question(getattr(self, "_interject", {}).get(item.session_id)) or ""

                    def _put_back_said(text: str) -> None:
                        # Nothing was said back, so nothing was answered: the message goes back in
                        # the mailbox for the next boundary rather than disappearing.
                        _box = getattr(self, "_interject", {}).get(item.session_id)
                        if _box is not None:
                            _box.put_back(text)

                    _AT_THE_END = ("the plan run has ended, so your message is answered as a request "
                                   "of its own, next in this session's queue")

                    async def _answer_after_the_walk(text: str) -> str:
                        """A message no boundary of this walk answered: there is no next boundary,
                        and the mailbox is dropped when the run ends. It becomes what a message to an
                        idle session is — an ordinary request, queued — without writing it into the
                        conversation a second time. "" when it could not be queued — or when the
                        person pressed Stop: Stop means stop, and nothing new is started for it."""
                        if item.session_id in self._stop_sessions:
                            return ""
                        ok = await self.enqueue(item.session_id, item.project_id, text,
                                                recorded=True)
                        return _AT_THE_END if ok else ""

                    _coord = _coordmod.Coordinator(
                        state=_coord_state, goal=cur_brief or "", emit=emit,
                        after_the_end=_answer_after_the_walk,
                        run_turn=_coordmod.agent_turn(
                            llm=_coord_llm, model=self._client_window_key(_coord_llm, main_model),
                            context_limit=self._limit_for(main_model, limit),
                            record_turn=self._turn_recorder(item.session_id),
                            should_stop=lambda: item.session_id in self._stop_sessions),
                        tools=_coord_tools, history=_coord_history,
                        take_said=_take_said, put_back_said=_put_back_said,
                        settle_said=lambda: self._mailbox(item.session_id).settle(),
                        should_stop=lambda: item.session_id in self._stop_sessions)

                    async def _coordinate(node, outcome, detail) -> bool:
                        """Every settle but a block: a blocked task's turn already ran in
                        `on_blocked`, before its card (and a cancel there is that turn's own) — here
                        that only says whether it stopped."""
                        if outcome not in ("blocked", "cancelled"):
                            await _coord.turn(_coordmod.Event(
                                kind=outcome, node_id=getattr(node, "id", "") or "",
                                title=getattr(node, "title", "") or "", detail=detail or ""))
                            await flush_persist()
                        return _coord.halted

                    def _reply_ready() -> int:
                        """What was said (the mailbox's version) when a message waits and the
                        coordinator's server has a slot free beside this run's own work; else 0."""
                        _box = getattr(self, "_interject", {}).get(item.session_id)
                        if not _box:
                            return 0
                        _srv = getattr(_coord_llm, "server", None)
                        _cm = getattr(_coord_llm, "model", "") or ""
                        return _box.version if _model_servers.reply_slots(_srv, model=_cm) > 0 else 0

                    async def _coord_message() -> bool:
                        """The person said something: the next boundary is now."""
                        if getattr(self, "_interject", {}).get(item.session_id):
                            await _coord.turn(_coordmod.Event(kind="message"))
                            await flush_persist()
                        return _coord.halted

                    # This session is now running a PLAN — the only run with a boundary that reads
                    # the mailbox, and therefore the only one a message may be diverted into.
                    # The mark lives exactly as long as the walk does. It cannot outlive it: the run
                    # tail is an ordinary statement, not a finally, and the queue worker catches a
                    # raise and moves on — so a plan that died at hour 40 would leave the session
                    # marked for the life of the process, and every later ordinary run would pocket
                    # what the user typed. It must not outlive it either: once the walk has returned,
                    # its last boundary has already run, and the tail that follows (the census, two
                    # notification round trips, a walk of every node file) has no reader left.
                    from glyph.knowledge.project_spec import SpecStore as _SS
                    from glyph.knowledge.requirements import LedgerStore as _LS
                    _ss_phase = _SS(str(store.project_dir))
                    _spec_phase = _ss_phase.load(slug) if _ss_phase.exists(slug) else None
                    _ls_phase = _LS(str(store.project_dir))
                    _led_phase = _ls_phase.load(slug) if (_spec_phase is None and _ls_phase.exists(slug)) else None
                    from glyph.agent.phase_stops import make_should_pause, phase_report
                    _should_pause, _phase_stop = make_should_pause(
                        bp, slug, _spec_phase or _led_phase, lambda: self.is_pause_armed(item.session_id))

                    class _LeafBranches:
                        """Plan leaves in copies of their own (parallel C3) — `LeafBranches` for this
                        run. Copies are decided ONCE, here, in code: every repository of the project
                        clean, on a branch, and nothing in the layout that a copy would miss
                        (`worktrees.copy_blocker`); not a Godot run on the Fennara backend (its
                        editor writes the project on disk, outside any copy); an execution server
                        that takes two at once; and a tree with two todo tasks that say neither
                        waits for the other (`plan_ready.has_parallel`). Once in, EVERY leaf of the
                        walk works in a copy — a worktree of every repository, landed all or nothing
                        (a leaf in the checkout would leave uncommitted work in a repository Glyph
                        may not commit, and every later start would fail the clean check) — until
                        a checkout changes under the run, which ends copies for the rest of it."""

                        def __init__(self) -> None:
                            _ep = (self_engine._llm_for(_models.execution, _models)
                                   if _models.execution else llm)
                            self._exec_server = getattr(_ep, "server", None)
                            self._exec_model = getattr(_ep, "model", "") or ""
                            self._on = False
                            #: Attempts started and not yet landed or dropped: delegation id → node id.
                            self._out: dict[str, str] = {}
                            #: Attempts whose work never reached the checkout (refused, dropped, cut).
                            self._not_landed: set[str] = set()
                            #: The repositories a copy holds: the project's parts, else the folder's own.
                            self._repos = [r for r in _part_roots if r] or [work_dir]
                            try:
                                room = bool(work_dir and _plan_ready.has_parallel(bp.list_nodes(slug))
                                            and self.width(2) >= 2)
                                why = None
                                if room:
                                    why = ("Godot's editor writes the project itself" if _godot_fennara
                                           else _worktrees.copy_blocker(work_dir, self._repos))
                                self._on = room and why is None
                            except Exception:            # noqa: BLE001 — unsure → one at a time
                                room, why, self._on = False, None, False
                            if room and why:
                                # Said once, and only to a run that could have gone side by side:
                                # an old plan, every wait unstated, never hears of copies.
                                emit(ev.Notice(message=(
                                    f"Tasks run one at a time: {why}, so a task cannot work in a "
                                    "copy of the project.")))
                            if self._on:
                                # A run in copies COMMITS into the person's repositories, where a
                                # run one at a time never did: said once, before the first task,
                                # naming each repository and the branch git says it is on.
                                emit(ev.Notice(message=self._where_it_lands()))

                        def _where_it_lands(self) -> str:
                            by_branch: dict[str, list[str]] = {}
                            for repo in dict.fromkeys(self._repos):
                                try:
                                    got = subprocess.run(
                                        ["git", "-C", repo, "symbolic-ref", "--short", "-q", "HEAD"],
                                        capture_output=True, text=True, timeout=10)
                                    branch = got.stdout.strip() if got.returncode == 0 else ""
                                    top = subprocess.run(
                                        ["git", "-C", repo, "rev-parse", "--show-toplevel"],
                                        capture_output=True, text=True, timeout=10).stdout.strip()
                                except Exception:        # noqa: BLE001 — said as unknown, not guessed
                                    branch, top = "", ""
                                name = os.path.basename(os.path.normpath(top or repo)) or repo
                                by_branch.setdefault(branch, []).append(name)
                            where = "; ".join(
                                (f"on {b} in " if b else "on the branch checked out in ") + ", ".join(names)
                                for b, names in by_branch.items())
                            return ("Tasks run side by side, each in its own copy of the project; "
                                    f"each finished task lands as a commit {where}.")

                        def _end(self, why: str) -> None:
                            """Copies end for the rest of this walk: the leaves from here on run one
                            at a time, in the checkout — said once, with why."""
                            if self._on:
                                self._on = False
                                emit(ev.Notice(message=f"{why} — the remaining tasks run one at a time."))

                        def active(self) -> bool:
                            if not self._on:
                                return False
                            blocker = _worktrees.copy_blocker(work_dir, self._repos)
                            if blocker is not None:
                                self._end(self._what_changed(blocker))
                            return self._on

                        def _what_changed(self, blocker: str) -> str:
                            """What was OBSERVED about the checkouts — never who is to blame. Glyph's
                            own checks run in the working folder's repository, and can leave files
                            too. A project of several repositories names each one."""
                            home = os.path.realpath(work_dir) if work_dir else ""

                            def _few(paths):
                                return ", ".join(paths[:5]) + (f" and {len(paths) - 5} more"
                                                               if len(paths) > 5 else "")
                            said = []
                            for repo in dict.fromkeys(self._repos):
                                try:
                                    out = subprocess.run(["git", "-C", repo, "status", "--porcelain", "-z"],
                                                         capture_output=True, text=True).stdout
                                    dirty = sorted({e[3:] for e in out.split("\0") if len(e) > 3})
                                    top = subprocess.run(["git", "-C", repo, "rev-parse", "--show-toplevel"],
                                                         capture_output=True, text=True).stdout.strip()
                                    top = os.path.realpath(top) if top else os.path.realpath(repo)
                                except Exception:        # noqa: BLE001
                                    continue
                                if not dirty:
                                    continue
                                mine = bool(home) and (home == top or home.startswith(top + os.sep))
                                if mine:
                                    ours = [p for p in dirty if p in _glyph_dirt]
                                    other = [p for p in dirty if p not in ours]
                                    parts = ([f"left by Glyph's own checks: {_few(ours)}"] if ours else []) + \
                                            ([f"not from Glyph's own checks: {_few(other)}"] if other else [])
                                else:
                                    # Another repository: Glyph's own checks are known there only
                                    # if they ran there (`_work_regression`).
                                    seen = _glyph_dirt_in.get(top, set())
                                    ours = [p for p in dirty if p in seen]
                                    other = [p for p in dirty if p not in seen]
                                    parts = ([f"left by Glyph's own checks: {_few(ours)}"] if ours else []) + \
                                            ([_few(other)] if other else [])
                                who = ("The checkout" if len(self._repos) <= 1
                                       else os.path.basename(top))
                                said.append(f"{who} has uncommitted changes (" + "; ".join(parts) + ")")
                            if not said:
                                return f"Copies of the project can no longer be made ({blocker})"
                            return "; ".join(said)

                        def width(self, n: int) -> int:
                            # The EXECUTION model's server/model — where a leaf's calls go — not the
                            # orchestrator's; C4's load counts the other runs and this run's own.
                            return _model_servers.concurrent_budget(
                                self._exec_server, n, limit, model=self._exec_model)[0]

                        async def start(self, node, feedback: str = "", *, escalate: bool = False,
                                        width: int = 1) -> LeafRun:
                            from glyph.agent.prior_work import block_budget, prior_work_block
                            _machine_rejected.discard(node.id)     # a new run may change the tree
                            did = uuid.uuid4().hex
                            # The brief and the copy are made as ONE step, under the landing lock
                            # of every repository: nothing lands between what the brief says is in
                            # the checkouts and the commits the copy is made from. Every file of
                            # every task it calls done, or landed and not yet checked, is in the
                            # copy; no file of a task it calls running is.
                            async with _copy_landing_lock(self._repos):
                                running = [nid for nid in self._out.values() if nid != node.id]
                                unchecked = [nid for nid in _landings if nid != node.id
                                             and getattr(bp.get_node(slug, nid), "status", "") == "in_progress"]
                                orient = bp.orientation_block(slug, node.id, goal=cur_brief,
                                                              read_tool=_read_tool_name(),
                                                              running=running, unchecked=unchecked)
                                task, _start, _model, _split = _leaf_task(
                                    node, feedback, escalate, orient=orient,
                                    phase=bool(feedback) or escalate)   # a first start: the wave says it
                                prior = prior_work_block(
                                    await self_engine.db.list_delegations(item.session_id),
                                    current_id=did, exclude_ids=set(self._out) | self._not_landed,
                                    max_chars=block_budget(limit))
                                try:
                                    copy = await _worktrees.prepare_copy(
                                        work_dir, self._repos, did, Path(_cfg.GLYPH_HOME))
                                    self._out[did] = node.id
                                except Exception as exc:          # noqa: BLE001 — its result, not a crash
                                    copy = exc
                            if isinstance(copy, Exception):
                                self._not_landed.add(did)
                                # Not one leaf's bad luck: whatever stops a copy (a full disk, a
                                # broken repository) stops the next one too. One at a time from here.
                                self._end(f"Glyph could not make a copy of the project for "
                                          f"'{node.title}' ({copy})")
                                return await _unprepared(node, did, task, copy)
                            try:
                                run = await runner_with_id(
                                    task, playbook="implement", model=_model, context_split_ratio=_split,
                                    start_tools=_start, title=node.title, node_id=node.id,
                                    component_scope=_component_scope(work_dir, node),
                                    branch=(copy, copy.cwd), did=did, width=width, prior=prior)
                            except BaseException:
                                self._out.pop(did, None)          # it ended without a run to land
                                self._not_landed.add(did)
                                raise
                            if did in _answered_dids:
                                _leaf_answered.add(node.id)
                            return run

                        async def land(self, node, run: LeafRun) -> LeafLanding:
                            """The run's work onto the person's checkouts — only ever by
                            `worktrees.land_all` (every repository it changed checked, then each
                            fast-forwarded; one refusal lands nothing anywhere), under the landing
                            lock of every repository, shielded: a landing half-way is worse than
                            either outcome. Its row ends with what became of the work."""
                            h = run.handle
                            if h is None:
                                return LeafLanding("nothing", "No changes")
                            if item.session_id in self_engine._stop_sessions:
                                await self.drop(run)
                                return LeafLanding("stopped", "Stopped before it landed")
                            # The checkout is clean and at the head this lands on, and nothing else
                            # lands meanwhile (the settle chain is the only lander): the task's
                            # baseline, taken at its FIRST landing, counts exactly its own landings
                            # — never a sibling's that landed after it was launched.
                            await _ensure_baseline(node, at_landing=True)
                            pre = await _head_if_clean()
                            if pre is not None:
                                await _observed(_regress_before_landing, pre)
                            if item.session_id in self_engine._stop_sessions:
                                await self.drop(run)
                                return LeafLanding("stopped", "Stopped before it landed")

                            async def _land():
                                h.bstate["landing"] = True
                                copy = h.wt
                                trees = _trees(copy)
                                from glyph.agent.dev_env import _git as _dev_git, landed_paths
                                home = os.path.realpath(work_dir)

                                async def _head(path: str) -> str:
                                    code, out = await _dev_git(path, "rev-parse", "HEAD")
                                    return out.strip() if code == 0 else ""
                                before = await _head(work_dir)
                                befores = {t.repo: await _head(t.repo) for t in trees}
                                recorded = {"done": False}

                                async def _record(out) -> None:
                                    """On record BEFORE the landing lock is released: a sibling's
                                    brief, made under the same lock, must never find the checkout
                                    ahead of the record — calling landed work 'running'. The paths
                                    are the working folder's (as `landed_paths` reads them there),
                                    and every other repository's, named from the working folder.
                                    Marked recorded only once the record is IN: a Stop inside one
                                    of its awaits reaches the handler below, which records it then."""
                                    after = await _head(work_dir)
                                    paths = await landed_paths(work_dir, before, after)
                                    moved: dict = {}
                                    for t in trees:
                                        t_after = await _head(t.repo)
                                        got = await landed_paths(t.repo, befores[t.repo], t_after)
                                        if got:
                                            h.landed_in[t.repo] = got
                                        if not (home == t.repo or home.startswith(t.repo + os.sep)):
                                            # Another repository than the session folder's: where
                                            # its HEAD went is the only honest pointer to its work.
                                            # An unread head records nothing, on purpose: no
                                            # pointer beats one to a range nobody observed.
                                            if befores[t.repo] and t_after and befores[t.repo] != t_after:
                                                moved[t.repo] = (befores[t.repo], t_after)
                                            if got:
                                                rel = Path(os.path.relpath(t.repo, home)).as_posix()
                                                paths += [f"{rel}/{p_}" for p_ in got if f"{rel}/{p_}" not in paths]
                                    _landings.setdefault(node.id, []).append(LandingRecord(
                                        did=run.did, pre=before, post=after, paths=paths,
                                        elsewhere=moved))
                                    recorded["done"] = True
                                    self._out.pop(run.did, None)

                                stop = None
                                # `base` is one repository's: a copy of several has one per
                                # repository, so its landings carry none (a card's retry then reads
                                # the commits the branch holds beyond the checkout's HEAD).
                                meta = {"session_id": item.session_id, "delegation_id": run.did,
                                        "task": _branch_subject(h.title)}
                                if len(trees) == 1:
                                    meta["base"] = trees[0].base
                                try:
                                    out = await _worktrees.land_all(
                                        copy, _copy_landing_lock(self._repos), Path(_cfg.GLYPH_HOME),
                                        meta=meta, on_landed=_record)
                                except asyncio.CancelledError as exc:
                                    # A Stop that reached the landing itself. Once the fast-forwards
                                    # had started it carries what they did (`.landing`); before
                                    # them, nothing was changed. The row says which, then the cancel
                                    # goes on.
                                    stop = exc
                                    out = getattr(exc, "landing", None)
                                    if isinstance(out, _worktrees.Landed) and not recorded["done"]:
                                        await _record(out)
                                except Exception as exc:          # noqa: BLE001 — its result, not a crash
                                    out = _worktrees.Blocked("git", [], _branch_of(copy), str(exc))
                                keep_trees: list = []
                                if isinstance(out, _worktrees.Landed):
                                    kind, keep, line = "landed", False, _worktrees.describe_landed(out)
                                    self_engine._note_landed(item.session_id, out)
                                elif isinstance(out, (_worktrees.Conflict, _worktrees.Blocked)):
                                    kind, keep = "refused", True
                                    for t in trees:
                                        try:
                                            if await _worktrees.has_work(t):
                                                keep_trees.append(t)
                                        except Exception:  # noqa: BLE001 — unsure: say it may be
                                            keep_trees.append(t)
                                    line = (f"Did not land — {_worktrees.describe_not_landed(out)}; "
                                            f"the work is on {_kept_where(copy, keep_trees)}")
                                elif stop is not None:
                                    kind, keep = "stopped", True
                                    line = "Stopped before it landed"
                                    for t in trees:
                                        try:
                                            if await _worktrees.has_work(t):
                                                keep_trees.append(t)
                                        except Exception:  # noqa: BLE001 — unsure: say it may be
                                            keep_trees.append(t)
                                else:
                                    kind, keep, line = "nothing", False, "No changes"
                                h.bstate.update(keep=keep, line=line, resolved=True)
                                try:
                                    await _worktrees.discard_copy(copy, keep_branches=keep)
                                finally:
                                    status = h.status if kind != "refused" else "error"
                                    text = line
                                    stopped = (stop is not None
                                               or item.session_id in self_engine._stop_sessions)
                                    if kind == "landed" and stopped:
                                        status, text = "stopped", f"{_worktrees.STOPPED_WHILE_LANDING} {line}"
                                    elif kind == "refused" and stopped and getattr(out, "landed_before", ""):
                                        # Part of it landed before the refusal: never "the landing
                                        # finished" — what landed, and what did not, as observed.
                                        status = "stopped"
                                        text = f"Stopped while its work was landing. {line}"
                                    elif kind == "stopped":
                                        status = "stopped"
                                        where = (f"the work is on {_kept_where(copy, keep_trees)}"
                                                 if keep_trees else "it had made no changes")
                                        text = f"{STOPPED_BEFORE_LANDING} {where[0].upper()}{where[1:]}."
                                    result = f"{run.result}\n\n{text}" if run.result else text
                                    h.ended = True
                                    await self_engine.db.set_delegation_result(run.did, status, result)
                                    emit(ev.DelegationComplete(id=run.did, ok=status == "done",
                                                               result=result, status=status))
                                if stop is not None:
                                    raise stop
                                return kind, line

                            kind, line = await _shielded(_land())
                            self._out.pop(run.did, None)
                            if kind == "refused":
                                self._not_landed.add(run.did)
                            if kind == "landed":
                                await self._dependencies(node, h)
                            return LeafLanding(kind, line)

                        async def _dependencies(self, node, h) -> None:
                            """Before any verdict on landed work: each checkout gets what the leaf
                            INSTALLED in that repository's worktree — each observed install run
                            again, as it was run, in that repository, where a sequential run would
                            have run it. A manifest landed in a repository with no install seen
                            there means that checkout may lack what the work needs: copies end
                            rather than judge work against a checkout without it."""
                            from glyph.tools.captured import run_shell_captured
                            for t in _trees(h.wt):
                                ran = [i for i in h.installs if i[3] == t.repo]
                                for cmd, rel, made, repo in ran:
                                    emit(ev.Notice(message=(
                                        f"Installing in your checkout what '{node.title}' installed in "
                                        f"its worktree ({', '.join(made)}): {cmd}")))
                                    try:
                                        code, out = await run_shell_captured(
                                            cmd, cwd=os.path.join(repo, rel))
                                    except Exception as exc:      # noqa: BLE001
                                        code, out = 1, str(exc)
                                    if code != 0:
                                        self._end(f"Running '{cmd}' in your checkout, as '{node.title}' "
                                                  f"did in its worktree, failed (exit {code})")
                                        return
                                paths = h.landed_in.get(t.repo) or []
                                if not ran and any(_worktrees.is_dependency_manifest(p) for p in paths):
                                    changed = ", ".join(p for p in paths
                                                        if _worktrees.is_dependency_manifest(p))
                                    self._end(f"'{node.title}' changed {changed} but ran no install Glyph "
                                              "could see in its worktree, so your checkout may lack what its "
                                              "work needs")
                                    return

                        async def drop(self, run: LeafRun) -> None:
                            """A finished run that will never land (Stop, or the walk ending on a
                            crash): its copy removed, each repository's branch kept iff it holds
                            commits and named on its row. Idempotent."""
                            h = run.handle
                            self._out.pop(run.did, None)
                            self._not_landed.add(run.did)
                            if h is None or h.ended:
                                return
                            h.ended = True

                            async def _drop() -> None:
                                holding = []
                                for t in _trees(h.wt):
                                    try:
                                        if await _worktrees.has_work(t):
                                            holding.append(t)
                                    except Exception:     # noqa: BLE001 — unsure: keep it
                                        holding.append(t)
                                keep = bool(holding)
                                h.bstate.update(keep=keep, resolved=True)
                                try:
                                    await _worktrees.discard_copy(h.wt, keep_branches=keep)
                                finally:
                                    stopped = item.session_id in self_engine._stop_sessions
                                    where = (f"the work is on {_kept_where(h.wt, holding)}" if keep
                                             else "it had made no changes")
                                    text = (f"{STOPPED_BEFORE_LANDING} {where[0].upper()}{where[1:]}."
                                            if stopped else f"Did not land; {where}.")
                                    status = "stopped" if stopped else "error"
                                    await self_engine.db.set_delegation_result(run.did, status, text)
                                    emit(ev.DelegationComplete(id=run.did, ok=False, result=text,
                                                               status=status))
                            await _through_cancel(_drop())

                    async def _unprepared(node, did, task, exc) -> LeafRun:
                        """A leaf whose worktree could not be made: a failed run on record (row and
                        line), which the walk judges like any other failed run."""
                        text = f"delegation failed: could not prepare a worktree for it: {exc}"
                        async with _flush_lock:
                            await self.db.add_delegation(did, item.session_id, None, task,
                                                         title=node.title,
                                                         seq=await self.db.next_seq(item.session_id),
                                                         node_id=node.id, playbook="implement")
                        emit(ev.DelegationStarted(id=did, employee="", task=node.title,
                                                  node_id=node.id, playbook="implement"))
                        await self.db.set_delegation_result(did, "error", text)
                        emit(ev.DelegationComplete(id=did, ok=False, result=text, status="error"))
                        return LeafRun(did=did, result=text)

                    def _wave_phase(started, running) -> None:
                        """The status line of a wave: the leaf that just started (or, after a
                        settle, the first still running) and every other leaf running beside it."""
                        lead = started or (running[0] if running else None)
                        if lead is None:
                            return
                        emit(ev.ActivityPhase(
                            phase="execute", title=lead.title, model=_exec_model or main_model or "",
                            node_id=lead.id, running=[n.title for n in running if n.id != lead.id]))

                    self_engine = self
                    _leaf_branches = _LeafBranches()
                    _branch_run["on"] = _leaf_branches._on

                    _leftover = ""                   # what the mailbox held when the plan mark went
                    self._plan_sessions.add(item.session_id)
                    try:
                        summary = await execute_plan(bp, slug, run_leaf,
                                                     _judged, on_blocked,
                                                     _status_changed,
                                                     on_done=_on_done,
                                                     # the task's link to its sub-agent reaches the Plan
                                                     # tab when it is written, not at the next status change
                                                     on_delegation_recorded=lambda nid: emit(ev.BlueprintUpdated()),
                                                     maybe_decompose=None,
                                                     on_over_context=(_on_over_context if _auto_decompose_on else None),
                                                     escalate=escalate_enabled,
                                                     tree_probe=_tree_probe,
                                                     machine_check=lambda n: _observed(_machine_check, n),
                                                     coordinate=_coordinate,
                                                     on_message=_coord_message,
                                                     # A message waits, and the coordinator's server
                                                     # has a slot free: answered now, beside the work.
                                                     message_ready=lambda: _reply_ready(),
                                                     should_pause=_should_pause,
                                                     should_stop=lambda: item.session_id in self._stop_sessions,
                                                     branches=_leaf_branches,
                                                     on_running=_wave_phase,
                                                     # the SAME ledger the stops are asked of: armed,
                                                     # a later phase never starts beside an earlier one
                                                     hold_phases=lambda: bool(
                                                         _led_phase is not None
                                                         and _led_phase.phase_stops))
                        if not summary.get("stopped"):
                            # Once at the end of the walk: what happened, and what is still open.
                            # Inside the plan mark, so a message typed meanwhile still reaches it.
                            await _coord.turn(_coordmod.Event(kind="end",
                                                              detail=_coordmod.walk_line(summary)))
                            await flush_persist()
                    finally:
                        self._plan_sessions.discard(item.session_id)
                        # The plan mark goes, and the mailbox is emptied in the SAME step, with no
                        # await between. `user_said` checks the mark again after its own awaits and
                        # puts with no await after that check, so a message lands either in the box
                        # before this (and is taken here) or, after it, in the queue as an ordinary
                        # request — never in a mailbox nobody reads any more.
                        _leftover = _take_said()
                    try:
                        if summary.get("waiting"):
                            _w = summary["waiting"]
                            emit(ev.Notice(message=(
                                "These tasks can never start, because what they wait for did not finish: "
                                + "; ".join(f"{k} waits for {', '.join(v)}" for k, v in list(_w.items())[:8])
                                + (f" and {len(_w) - 8} more" if len(_w) > 8 else ""))))
                    except Exception:            # noqa: BLE001 — a notice never fails the run
                        traceback.print_exc()
                    if _leftover:
                        # No boundary answered it: it came in while the end turn ran (which never
                        # takes a message that arrives after it started), or the walk was stopped.
                        if item.session_id in self._stop_sessions or summary.get("stopped"):
                            # Stop means stop: nothing new is started for it, and the person is told
                            # plainly — whether it arrived late or the end turn gave it back.
                            emit(ev.Notice(message=(
                                "💬 The run was stopped before your message was answered — send it "
                                "again to have it answered.")))
                        else:
                            try:
                                _fate = await _answer_after_the_walk(_leftover)
                            except Exception:
                                traceback.print_exc()
                                _fate = ""
                            if _fate:
                                # Queued: a request of its own now, so the run's end does not
                                # queue it a second time (settle_interjections).
                                self._mailbox(item.session_id).settle()
                            emit(ev.Notice(message=(
                                "💬 Your message reached the plan after its last boundary — "
                                + (_fate if _fate else "the plan run has ended and it was not "
                                   "answered; please send it again") + ".")))
                        await flush_persist()
                    # The tasks have run; what follows judges and records them.
                    # The tasks have run; what follows judges and records them. Each step fails on its own
                    # (`_tail_failed`): one that raises neither stops the next nor fails the run. Until the
                    # wrap-up decides otherwise the plan is not `done`.
                    ep_status = "blocked"
                    _gave_up: list[dict] = []        # milestones handed to the person this run
                    _owed_any = False                # a milestone is still owed a judgement
                    _judging_failed = False          # a step that decides the status did not finish
                    try:
                        if summary.get("paused"):
                            # Disarm here, not where it was asked for: the request is spent the moment
                            # it is honoured, and a stale one would stop the next run before its first
                            # task. `paused` is its own status because the alternatives lie — `blocked`
                            # says it got stuck, `queued` says it is about to run, and it is neither.
                            self._pause_after_task.discard(item.session_id)
                            if _phase_stop.get("finished"):
                                # A phase boundary, not the person's own pause-after-task: the report
                                # replaces the generic notice because it is the thing worth stopping
                                # for — what the phase just finished actually produced, read off the
                                # record rather than asked of a model.
                                emit(ev.AssistantMessageComplete(content=phase_report(
                                    bp.list_nodes(slug), _phase_stop["finished"],
                                    _phase_stop.get("next"), _led_phase)))
                            else:
                                emit(ev.Notice(message="⏸ Paused after the current task — run the plan "
                                                       "again to continue where it stopped."))
                    except Exception as _e:
                        await self._tail_failed(item, "the plan's pause report", _e, emit)
                    try:
                        ep_status = _plan_end_status(summary)
                        if summary.get("stopped"):
                            emit(ev.Notice(message=(
                                "⏹ Stopped — the task that was running goes back in line. Run the plan "
                                "again to continue where it stopped.")))
                        if summary.get("halted"):
                            emit(ev.Notice(message=(
                                f"⏹ Glyph stopped the plan: {_coord_state.halt_reason.rstrip('.') or 'see its note above'}. "
                                "Run the plan again to continue where it stopped.")))
                    except Exception as _e:
                        await self._tail_failed(item, "the plan's end status", _e, emit)
                        _judging_failed = True
                    try:
                        # The milestones: is what each finished CONTAINER promised actually true? A parent
                        # is rolled up the moment its children are, and nothing asked — m5-00's "the
                        # terrain rises" was never judged by anyone, and the plan read complete over an
                        # app that rendered nothing. Judged over the whole tree whenever the walk ended
                        # on its own — complete or not, so a finished milestone inside a plan with one
                        # blocked task elsewhere is judged too — by its own checks and, for a promise in
                        # prose, by the verifier, which can now look.
                        #
                        # A milestone that does not hold gets a task under it to make it hold, and the
                        # plan carries on by itself — MILESTONE_FIX_ROUNDS rounds per milestone, counted
                        # on the milestone whatever failed (its check, its verdict, or the fix task
                        # itself). After that it is the person's: the plan stops, blocked, and says once
                        # which promises failed. A Stop or a Pause starts nothing new.
                        # Stopped is not skipped: a Stop pressed during the last task left every task
                        # done and nothing judged, and the plan read done. The sweep sees the stop before
                        # its first milestone, judges nothing, and marks what was owed a judgement.
                        if not summary.get("paused") and not summary.get("halted"):
                            from glyph.agent import accept_runner as _ar_m
                            from glyph.agent.milestones import milestone_sweep
                            from glyph.knowledge.blueprint import TaskNode as _TaskNode

                            async def _container_checks(declared):
                                if not work_dir:
                                    return {"ran": 0, "results": []}
                                try:
                                    async with asyncio.timeout(600):
                                        return await _ar_m.run_checks(declared, work_dir,
                                                                      run_command=run_command,
                                                                      http_get=http_get)
                                except asyncio.TimeoutError:
                                    return {"ran": 0, "results": []}

                            _judge_milestone = self._milestone_verifier(_verifier_fn, bp, slug)

                            def _interrupted() -> str:
                                if item.session_id in self._stop_sessions:
                                    return "stopped"
                                if self.is_pause_armed(item.session_id):
                                    return "paused"
                                return ""

                            # A task a person marked done never went through `_on_done`: what it changed
                            # is worked out now, while its baseline is still there.
                            for _leaf in bp.list_nodes(slug):
                                if not _leaf.children and _leaf.status == "done" and _leaf.baseline:
                                    await _settle_ownership(_leaf.id)

                            _unjudged: list[str] = []
                            try:
                                _sweep = await milestone_sweep(
                                    lambda: bp.list_nodes(slug), lambda nid: bp.get_node(slug, nid),
                                    lambda n: bp.write_node(slug, n),
                                    run_checks=_container_checks,
                                    verifier=_judge_milestone if _verifier_fn is not None else None,
                                    should_stop=_interrupted,
                                    on_unjudged=lambda n, why: _unjudged.append(n.title))
                            except Exception:
                                traceback.print_exc()
                                _sweep = {"failures": [], "unheard": [], "stopped": False}
                            emit(ev.BlueprintUpdated())
                            if _unjudged:
                                emit(ev.Notice(message=(
                                    "⚠ Verification is off, so nobody judged whether these milestones "
                                    "hold: " + ", ".join(_unjudged[:6]))))

                            _failures = list(_sweep.get("failures") or [])
                            # A fix task that blocked is a round that failed, not a decision to wait for:
                            # left blocked, its milestone was never done again, so never judged again —
                            # no second round, and no word to the person about the milestone.
                            for _n in bp.list_nodes(slug):
                                if _n.children or _n.status != "blocked" or _n.id not in _block_reasons:
                                    continue
                                _mid = _judged_with(_n)
                                _mn = bp.get_node(slug, _mid) if _mid else None
                                if _mn is None or any(f["id"] == _mid for f in _failures):
                                    continue
                                _failures.append({"id": _mid, "title": _mn.title,
                                                  "reason": _block_reasons[_n.id] or "it was blocked",
                                                  "fix_rounds": int(_mn.fix_rounds or 0),
                                                  "stalled": _n.id})
                            _unheard = list(_sweep.get("unheard") or [])
                            _unsettled = bool(_failures or _unheard or _sweep.get("stopped"))
                            async def _hand_over(gave_up):
                                """Hand each milestone that used its rounds to the person — once per budget:
                                `handed_over` is cleared whenever its rounds change, it holds, or its promise
                                is rewritten. Straight away, not when the plan stops: a Stop or Pause at any
                                other moment used to leave the promised hand-over undelivered."""
                                due = []
                                for _f in gave_up:
                                    _c = bp.get_node(slug, _f["id"])
                                    if _c is None or _c.handed_over:
                                        continue
                                    _c.handed_over = _a_second_before(None)
                                    bp.write_node(slug, _c)
                                    due.append(_f)
                                if not due:
                                    return
                                emit(ev.Notice(message=(
                                    "⚠ " + ", ".join(f"'{f['title']}'" for f in due)
                                    + f" still does not hold after {MILESTONE_FIX_ROUNDS} rounds to fix it — "
                                    "it needs you. Run the plan to give it more rounds.")))
                                _body = "\n\n".join(
                                    f"{f['title']}: still does not hold after {MILESTONE_FIX_ROUNDS} "
                                    "rounds to fix it. " + truncate_result(f['reason'] or '', 900)
                                    for f in due[:6])
                                nid = uuid.uuid4().hex
                                src = await self._notif_source(item)
                                await self.db.add_notification(
                                    nid, item.project_id, "escalation", "A milestone does not hold",
                                    _body, item.session_id, item.area_id, source=src)
                                self.broadcast({"type": "notification", "id": nid, "kind": "escalation",
                                                "title": "A milestone does not hold", "body": _body,
                                                "session_id": item.session_id,
                                                "project_id": item.project_id, "source": src})

                            _why = _interrupted()
                            _owed_any = bool(_unsettled)
                            if _why:
                                # Nothing new after a Stop or a Pause: no fix round. What was not judged is
                                # marked so and judged when the plan runs again.
                                if _why == "paused":
                                    self._pause_after_task.discard(item.session_id)
                                if _unsettled and not summary.get("stopped"):   # the walk already said so
                                    emit(ev.Notice(message=(
                                        ("⏸ Paused" if _why == "paused" else "⏹ Stopped")
                                        + " before every milestone was settled — nothing new was started. "
                                        "Run the plan again to judge and fix what is left.")))
                                if _why == "stopped" and (ep_status == "blocked"
                                                          or (ep_status == "done" and _unsettled)):
                                    ep_status = "stopped"       # you stopped it, with work still unsettled
                                elif _unsettled and ep_status == "done":
                                    ep_status = "paused"
                                for _f in _failures:
                                    _cont = bp.get_node(slug, _f["id"])
                                    if _cont is not None and int(_cont.fix_rounds or 0) >= MILESTONE_FIX_ROUNDS:
                                        _gave_up.append(_f)
                                await _hand_over(_gave_up)
                            else:
                                _continuing = []
                                for _f in _failures:
                                    _cont = bp.get_node(slug, _f["id"])
                                    if _cont is None:
                                        continue
                                    _round = int(_cont.fix_rounds or 0)
                                    if _round >= MILESTONE_FIX_ROUNDS:
                                        _gave_up.append(_f)
                                        continue
                                    if _f.get("stalled"):
                                        _leaf = bp.get_node(slug, _f["stalled"])
                                        if _leaf is None:
                                            continue
                                        _leaf.body = ((_leaf.body or "").rstrip()
                                                      + "\n\nWhat stopped the last round:\n"
                                                      + truncate_result(_f.get("reason") or "", 900))
                                        _leaf.status = "todo"
                                        _leaf.report = {}      # a new attempt; the old report is not its
                                        bp.write_node(slug, _leaf)
                                    else:
                                        _all = bp.list_nodes(slug)
                                        _by = {n.id: n for n in _all}
                                        _stack, _under, _seen = list(_cont.children or []), [], set()
                                        while _stack:
                                            _d = _by.get(_stack.pop())
                                            if _d is not None and _d.id not in _seen:
                                                _seen.add(_d.id)
                                                _under.append(_d)
                                                _stack.extend(_d.children or [])
                                        # The scope every task under it worked in, not only the
                                        # milestone's own — often empty, which would leave the fix
                                        # task the only unconfined task in the milestone.
                                        _comps = list(dict.fromkeys(
                                            list(_cont.components or [])
                                            + [c for d in _under if not d.children for c in (d.components or [])]))
                                        from glyph.agent.milestones import finished_words
                                        _how_under = finished_words(_under)
                                        _taken = set(_by)
                                        _k = 1 + sum(1 for n in _all if n.fix_for == _cont.id
                                                     and n.parent == _cont.id)
                                        while f"{_cont.id}-fix-{_k}" in _taken:
                                            _k += 1
                                        bp.decompose(slug, _cont.id, [_TaskNode(
                                            id=f"{_cont.id}-fix-{_k}",
                                            title=f"Make '{_cont.title}' hold",
                                            body=(("Every task under this milestone reported done"
                                                   if _how_under == "done" else
                                                   f"Every task under this milestone is {_how_under}")
                                                  + ", but its own promise does not hold.\n\nWhat was found:\n"
                                                  + (_f.get("reason") or "").strip()
                                                  + "\n\nFind out why and fix it. Look at the running app "
                                                  "when the promise is something a person would see."),
                                            acceptance=_cont.acceptance or "",
                                            checks=list(_cont.checks or []),
                                            components=_comps,
                                            # A fix for this milestone happens where the milestone is.
                                            part=_cont.part,
                                            fix_for=_cont.id)])
                                        bp.set_status(slug, _cont.id, "todo")
                                    _cont = bp.get_node(slug, _f["id"])
                                    if _cont is None:
                                        continue
                                    _cont.fix_rounds = _round + 1
                                    _cont.handed_over = ""
                                    bp.write_node(slug, _cont)
                                    _continuing.append(_f)
                                await _hand_over(_gave_up)
                                if _continuing:
                                    emit(ev.BlueprintUpdated())
                                    _what = ", ".join(f"'{f['title']}'" for f in _continuing)
                                    from glyph.agent.milestones import finished_words
                                    _msg = ((f"⚠ Every task is {finished_words(bp.list_nodes(slug))}, but "
                                             if summary["complete"] else "⚠ ")
                                            + _what + " does not hold yet — another round to make it hold "
                                            "is under way, and the plan carries on.")
                                    if _gave_up:
                                        _msg += (" " + ", ".join(f"'{f['title']}'" for f in _gave_up)
                                                 + f" still does not hold after {MILESTONE_FIX_ROUNDS} rounds"
                                                 " — that one is with you.")
                                    if _unheard:
                                        _msg += (" Nobody could judge "
                                                 + ", ".join(f"'{u['title']}'" for u in _unheard)
                                                 + " — it is judged again in the next round.")
                                    emit(ev.Notice(message=_msg))
                                    # the notice before the request it explains, in the transcript too
                                    await flush_persist()
                                    _late = _interrupted()   # asked again: the flush was an await
                                    if _late:
                                        if _late == "paused":
                                            self._pause_after_task.discard(item.session_id)
                                        emit(ev.Notice(message=(
                                            ("⏸ Paused" if _late == "paused" else "⏹ Stopped")
                                            + " before that round started — run the plan again to carry on.")))
                                        ep_status = "paused" if _late == "paused" else "stopped"
                                    else:
                                        await self.enqueue(item.session_id, item.project_id,
                                                           "Execute the plan.", run_mode="execute_plan",
                                                           continuation=True)
                                        ep_status = "queued"   # _finish_run must not say done or blocked
                                else:
                                    _hand_over_notes = []
                                    if _unheard:
                                        _hand_over_notes.append(("A milestone could not be judged", "\n\n".join(
                                            f"{u['title']}: {u['reason']}" for u in _unheard[:6])))
                                        emit(ev.Notice(message=(
                                            "⚠ Nobody could judge whether "
                                            + ", ".join(f"'{u['title']}'" for u in _unheard)
                                            + " holds — its judge gave no verdict. Run the plan to judge "
                                            "it again.")))
                                    if (_hand_over_notes or _gave_up) and ep_status == "done":
                                        ep_status = "blocked"   # not judged, or not holding, is not done
                                    for _title, _body in _hand_over_notes:
                                        nid = uuid.uuid4().hex
                                        src = await self._notif_source(item)
                                        await self.db.add_notification(
                                            nid, item.project_id, "escalation", _title, _body,
                                            item.session_id, item.area_id, source=src)
                                        self.broadcast({"type": "notification", "id": nid,
                                                        "kind": "escalation", "title": _title,
                                                        "body": _body, "session_id": item.session_id,
                                                        "project_id": item.project_id, "source": src})
                    except Exception as _e:
                        await self._tail_failed(item, "judging the plan's milestones", _e, emit)
                        _judging_failed = True
                    try:
                        if summary.get("paused") or summary.get("halted"):
                            # The walk ended at a boundary, so no sweep ran — but a fix task that blocked in
                            # its milestone's last round was handed over at that moment, and a Pause or a
                            # halt must not swallow that.
                            _due = []
                            for _n in bp.list_nodes(slug):
                                if _n.children or _n.status != "blocked" or _n.id not in _block_reasons:
                                    continue
                                _mn = bp.get_node(slug, _n.fix_for) if _n.fix_for else None
                                if (_mn is not None and int(_mn.fix_rounds or 0) >= MILESTONE_FIX_ROUNDS
                                        and not _mn.handed_over and all(d["id"] != _mn.id for d in _due)):
                                    _mn.handed_over = _a_second_before(None)
                                    bp.write_node(slug, _mn)
                                    _due.append({"id": _mn.id, "title": _mn.title,
                                                 "reason": _block_reasons[_n.id] or "it was blocked"})
                            if _due:
                                _gave_up.extend(_due)
                                _body = "\n\n".join(
                                    f"{f['title']}: still does not hold after {MILESTONE_FIX_ROUNDS} "
                                    "rounds to fix it. " + truncate_result(f['reason'] or '', 900)
                                    for f in _due[:6])
                                nid = uuid.uuid4().hex
                                src = await self._notif_source(item)
                                await self.db.add_notification(
                                    nid, item.project_id, "escalation", "A milestone does not hold",
                                    _body, item.session_id, item.area_id, source=src)
                                self.broadcast({"type": "notification", "id": nid, "kind": "escalation",
                                                "title": "A milestone does not hold", "body": _body,
                                                "session_id": item.session_id,
                                                "project_id": item.project_id, "source": src})
                        # The deliverable census: is_complete says every task reached "done" — this
                        # asks whether what the tasks PROMISED actually exists and is more than prose.
                        # A failing census turns "done" into "blocked" with an explanation; a session
                        # must never get a green tick for describing the project instead of building it.
                        # Not while a milestone fix is queued: the tree has open work again, and a
                        # census now would call it a plan that finished without its deliverable.
                        # After a Stop or Pause too, when nothing is left unsettled: a Stop that landed as
                        # the last task was being written down skipped it, and the tab read Done ✓ over a
                        # missing file.
                    except Exception as _e:
                        await self._tail_failed(item, "handing over after a pause", _e, emit)
                    try:
                        if (summary["complete"] and work_dir and ep_status != "queued"
                                and not (ep_status in ("stopped", "paused") and _owed_any)):
                            try:
                                from glyph.agent.accept_runner import extract_path_check
                                from glyph.agent.deliverable import deliverable_census
                                from glyph.agent.dev_env import changed_since
                                from glyph.agent.loop import DOC_EXTS
                                _nodes = bp.list_nodes(slug)
                                try:
                                    # unknown, never nothing: a history that cannot be read must not
                                    # take the promised-files rule down with it
                                    _started = await _plan_started_at(_nodes)
                                    _history = (await changed_since(_roots, work_dir, _started)
                                                if _started else None)
                                except Exception:
                                    traceback.print_exc()
                                    _history = None
                                # Where each task's promised path may also be: the repositories
                                # that task changed (read off what it recorded it touched), then
                                # every part — a promise is about the work, wherever it is.
                                _census_places: dict[str, list[str]] = {}
                                _elsewhere_fn = None
                                # One repository (every root in the one that holds the session
                                # folder): nowhere else to look, and the census reads as before.
                                if not await _only_this_folder(work_dir, _roots):
                                    try:
                                        from glyph.agent.dev_env import (project_repositories,
                                                                         repositories_holding)
                                        _tops = await project_repositories(_roots)
                                        for _n in _nodes:
                                            _mine = [*(_n.touched or []), *(_n.result_files or [])]
                                            _census_places[_n.id] = [
                                                *repositories_holding(_mine, _tops, work_dir),
                                                *_part_roots]
                                        _elsewhere_fn = (lambda n: _census_places.get(
                                            getattr(n, "id", ""), list(_part_roots)))
                                    except Exception:
                                        traceback.print_exc()
                                _census = deliverable_census(
                                    _nodes, work_dir,
                                    baseline_owned=bool(_baseline.get("owned")),
                                    changed_since_start=_history,
                                    extract_path_check=extract_path_check, doc_exts=DOC_EXTS,
                                    elsewhere=_elsewhere_fn)
                            except Exception:
                                traceback.print_exc()
                                _census = None
                            _census_news = True
                            if _census is not None:
                                # On the plan, where the Plan tab reads it: kept only in a notification,
                                # a plan without its deliverable showed "Done ✓" next to the escalation.
                                # With the tasks that promised each missing path — what to reset, since
                                # running the plan again changes nothing a finished tree has done.
                                try:
                                    _prev = bp.get_plan_record(slug).get("census")
                                    _missing = list(_census.missing or [])[:20]
                                    _leaves = [n for n in bp.list_nodes(slug) if not n.children]
                                    _record = None if _census.ok else {
                                        "ok": False, "reason": _census.reason, "missing": _missing,
                                        "promised_by": {m: [n.title for n in _leaves
                                                            if m in (n.acceptance or "") or m in (n.body or "")][:3]
                                                        for m in _missing}}
                                    bp.set_plan_record(slug, "census", _record)
                                    _census_news = _record != _prev      # the same finding is not filed twice
                                except Exception:
                                    traceback.print_exc()
                            if _census is not None and not _census.ok:
                                ep_status = "blocked"
                            if _census is not None and not _census.ok and _census_news:
                                nid = uuid.uuid4().hex
                                src = await self._notif_source(item)
                                _parts = [_census.reason]
                                if _census.missing:
                                    _parts.append("Missing: " + ", ".join(_census.missing[:8]))
                                if _census.produced:
                                    _parts.append("Produced: " + ", ".join(_census.produced[:8]))
                                _body = "\n".join(_parts)
                                await self.db.add_notification(
                                    nid, item.project_id, "escalation",
                                    "Plan finished without its deliverable", _body,
                                    item.session_id, item.area_id, source=src)
                                self.broadcast({"type": "notification", "id": nid,
                                                "kind": "escalation",
                                                "title": "Plan finished without its deliverable",
                                                "body": _body, "session_id": item.session_id,
                                                "project_id": item.project_id, "source": src})
                    except Exception as _e:
                        await self._tail_failed(item, "the delivery census", _e, emit)
                        _judging_failed = True
                    try:
                        if (not summary["complete"] and not summary.get("paused")
                                and not summary.get("halted") and not summary.get("stopped")
                                and ep_status not in ("queued", "stopped", "paused")
                                and not (summary["blocked"] and _gave_up and all(
                                    _judged_with(bp.get_node(slug, b)) in {f["id"] for f in _gave_up}
                                    for b in summary["blocked"]))):
                            # A deliberate pause is not a failure. `execute_plan` breaks at the top of
                            # `while not store.is_complete(slug)`, so a pause ALWAYS returns
                            # complete=False and would land here — filing a red, chime-playing "Plan
                            # partially completed" whose body reads "Blocked tasks: unknown tasks",
                            # because a clean boundary pause has an empty blocked list. That contradicts
                            # the "⏸ Paused" notice and the `paused` status set twelve lines above.
                            # Gated on `summary["paused"]`, not on `ep_status`: the deliverable census
                            # sets ep_status="blocked" while complete is True and files its own. Not
                            # while a milestone round is queued either: the plan carries on, and the
                            # blocked tasks it would list are put back in line by that run.
                            # Notify the user that work remains with the list of blocked task ids.
                            # A fix round blocked at its cap is already its milestone's escalation.
                            _escalated = {f["id"] for f in _gave_up}
                            _others = [b for b in summary["blocked"]
                                       if _judged_with(bp.get_node(slug, b)) not in _escalated]
                            nid = uuid.uuid4().hex
                            src = await self._notif_source(item)
                            blocked_ids = ", ".join(_others) or "unknown tasks"
                            body = f"Blocked tasks: {blocked_ids}"
                            await self.db.add_notification(nid, item.project_id, "error",
                                                           "Plan partially completed", body,
                                                           item.session_id, item.area_id, source=src)
                            self.broadcast({"type": "notification", "id": nid, "kind": "error",
                                            "title": "Plan partially completed", "body": body,
                                            "session_id": item.session_id, "project_id": item.project_id,
                                            "source": src})
                    except Exception as _e:
                        await self._tail_failed(item, "the plan's end notification", _e, emit)
                    _synth = None
                    try:
                        if ep_status == "queued" and not any(
                                w.session_id == item.session_id and w.run_mode == "execute_plan"
                                for w in self._pending):
                            ep_status = "stopped"      # its next round was taken out of the queue by a Stop
                        # The plan path gets the same tail as every other run — diff card, outcomes,
                        # reflection. A synthetic transcript stands in for the missing conversation (the
                        # leaves ran in their own sub-agents).
                        _done_nodes = [n for n in bp.list_nodes(slug) if n.status == "done"
                                       and not n.children]
                        _synth = [{"role": "user", "content": item.text},
                                  {"role": "assistant", "content": "\n".join(
                                      f"✓ {n.title} — {truncate_result(n.result or '', 200)}"
                                      for n in _done_nodes) or "no tasks completed"}]
                    except Exception as _e:
                        await self._tail_failed(item, "settling the plan's status", _e, emit)
                    if _judging_failed and ep_status == "done":
                        # The wrap-up is what decides a plan is done, and part of it did not finish:
                        # nobody judged that it holds. Running the plan again judges it.
                        ep_status = "blocked"
                    if ep_status == "done" and summary.get("complete"):
                        # A plan made from an Improve finding (improve/dispatch.py dispatch_plan_run)
                        # is that finding's work: its tree done means the finding is done, or its
                        # card reads "Planned" forever. Only here — `done` after the wrap-up, with
                        # every task done — never on a stop, a pause or a blocked census.
                        try:
                            from glyph.improve.dispatch import (project_dir as _pdir,
                                                                settle_planned_findings)
                            if settle_planned_findings(_pdir(item.project_id), item.session_id):
                                self.broadcast({"type": "improve", "project_id": item.project_id})
                        except Exception as _e:
                            await self._tail_failed(item, "settling the finding this plan was for",
                                                    _e, emit)
                    await self._finish_run(item, final_status=ep_status, work_dir=work_dir,
                                           emit=emit, collected=collected, transcript=_synth,
                                           store=store, utility_llm=utility_llm, llm=llm,
                                           base_role=base_role, force_reflect=True,
                                           # Defense in depth: a diagnose run can no longer reach
                                           # execute_plan at all (the promotion above is blocked),
                                           # but this shuts the whole background reflection tail
                                           # here too, for any future route that lands on this branch.
                                           reflect=not _diagnose_is)
                    return

                verifier = self._make_verifier(item.project_id, item.session_id, store, main_model,
                                               disabled_tools, limit, sub_cap, emit, work_dir=work_dir,
                                               password_provider=password_provider,
                                               disabled_skills=set(disabled["skill"]),
                                               cpp_allowed=_cpp, godot_fennara=_godot_fennara,
                                               wire=lambda reg: (_wire_sub_shell(reg, scope=None), _wire_sub_interaction(reg)),
                                               effort=run_effort, current_delegation=current_delegation,
                                               evidence=_verifier_evidence, seq_lock=_flush_lock,
                                models=_models)

                # How a final reply ends, read in any language (ending.py). Its own client with
                # thinking off: it answers one short question per finished reply, and a reasoning
                # model left on would spend minutes of CoT deciding whether a reply claims work.
                # Never the run's own client — `set_effort` on a shared object would switch the
                # run's thinking off too. Built on first use: most runs end once.
                _ending_client: list = []

                async def _classify_ending(reply: str):
                    from glyph.agent.ending import classify_ending
                    if not _ending_client:
                        c = self.llm_factory(util_model or main_model)
                        if c is llm:
                            _ending_client.append(None)
                        else:
                            _set_effort(c, self._role_effort("utility", "off"))
                            _ending_client.append(c)
                    if _ending_client[0] is None:
                        return None
                    return await classify_ending(_ending_client[0], reply)

                async def on_verify_escalate(feedback, *, incomplete: bool = False):
                    # Verifier couldn't approve after the fix-loop cap — or could not reach a verdict
                    # at all (`incomplete`) → ask the user to verify again, overrule, or stop.
                    if self.approvals is None:
                        return "stop"
                    if self.is_unattended(item.session_id):
                        # "Stop", not "override": overruling a verifier that refused, with nobody
                        # reading the reason, is how an unverified fix reaches a branch. The gate
                        # marks it failed and the shift moves to the next item.
                        emit(ev.Notice(message=(
                            "⛔ Verification could not complete and no one is watching to decide — "
                            "stopping this fix" if incomplete else
                            "⛔ Verification was not satisfied and no one is "
                            "watching to overrule it — stopping this fix")))
                        return "stop"
                    eid = uuid.uuid4().hex
                    emit(ev.VerifyEscalation(id=eid, feedback=feedback, incomplete=incomplete))
                    try:
                        await notifier("Verification could not complete" if incomplete
                                       else "Verification needs your call", (feedback or "")[:400])
                    except Exception:
                        pass
                    decision = await self.approvals.request(eid)
                    if isinstance(decision, str) and decision in ("override", "retry", "stop"):
                        return decision
                    return "override" if decision is True else "stop"  # legacy bool fallback

                # Dropped PDFs/images ride along only on the top-level first turn: docs are
                # inlined as text, images shown to a vision model. Resolved from the scratch dir.
                _attachments = None
                if item.attachments:
                    from glyph.documents.attachments import resolve_attachments
                    _attachments = resolve_attachments(item.session_id, item.attachments)
                _plan_continue = None
                if (not plan_mode and _living_plan is not None and _living_plan.approved
                        and _living_plan_base):
                    def _plan_continue():
                        from glyph.knowledge.living_plan import LivingPlanStore, plan_stats as _lp_stats
                        cur = LivingPlanStore(_living_plan_base).load(item.session_id)
                        if cur is None or not cur.approved or cur.pause_between_milestones:
                            return None
                        if _lp_stats(cur)["all_done"]:
                            return None
                        nxt = next((m for m in cur.milestones if m.status != "done"), None)
                        return (nxt.id, nxt.title) if nxt is not None else None
                _mark = len(collected)
                transcript = await run_task(item.text, llm, registry, store, emit, manifest=manifest,
                               disabled_skills=disabled["skill"],
                               max_steps=step_cap, history=history,
                               brief=(session or {}).get("brief") or "",
                               context_limit=self._limit_for(main_model, limit),
                               model=self._client_window_key(llm, main_model), context_budget=_budget,
                               should_stop=lambda: item.session_id in self._stop_sessions,
                               think=run_think,
                               verify_before_done=item.verify,  # per-task (UI default seeded from the global setting)
                               verifier=verifier, on_verify_escalate=on_verify_escalate, classify_ending=_classify_ending,
                               persist_calib=self.db.set_ctx_calib,
                               record_turn=self._turn_recorder(item.session_id),
                               on_context_overflow=self._learn_context_window,
                        on_model_answered=_main_answered,
                               large_model=_large,
                               # In PLAN MODE the run is told to write the plan "and stop — you will
                               # be asked whether to start". Stopping to be asked IS the design
                               # there, so nothing should push it to act; acting is code-disabled
                               # anyway, so the push could only make it ask again in a loop.
                               push_when_asking=_push_when_asking, read_only_intent=_read_only_intent,
                               inbox=self._open_inbox(item.session_id),
                               attachments=_attachments,
                               plan_continue=_plan_continue)
                _carried_saved = await self._save_carried(item.session_id, transcript, len(history or []), collected[_mark:],
                                         _budget, _answered_uid)

            # The run has answered. Everything below is its tail: nudges that may ask for more, the
            # plan offer, and the bookkeeping in the `finally` and after it. Each step fails on its
            # own (`_tail_failed`): one that raises neither stops the next nor fails the run.
            try:
                # Scoping-completeness guard: if scope has been started but is not complete,
                # nudge the model (up to SCOPE_NUDGE_MAX times) to finish the missing dimensions.
                # Runs inside the try so nudge events are persisted by the existing finally/_persist.
                # Skip entirely if the store has no project_dir (delegate/null stores, execute_plan branch).
                if hasattr(store, "project_dir"):
                    from glyph.agent.plan_guard import (
                        needs_scope_nudge, SCOPE_NUDGE, needs_engine_language_nudge, ENGINE_LANGUAGE_NUDGE,
                    )
                    from glyph.knowledge.blueprint import BlueprintStore as _BP
                    from glyph import config as _cfg
                    slug = item.session_id
                    _scope_bp = _BP(str(store.project_dir))
                    _scope_nudge_attempts = 0
                    while _scope_nudge_attempts < _cfg.SCOPE_NUDGE_MAX:
                        if item.session_id in self._stop_sessions:
                            break
                        if _run_failed(collected) is not None:
                            # The run's own last end was a run_error — its model call failed, it
                            # reached max steps, or it outgrew its window. A nudge is one more run
                            # of the same kind, not a fix for any of them.
                            break
                        _status = _scope_bp.scope_status(slug)
                        _started = bool(_status["covered"])
                        _complete = not _status["missing"]
                        _tech = next((c.get("value", "") for c in _status["covered"]
                                      if c.get("key") == "technology"), "")
                        _scope_incomplete = needs_scope_nudge(_started, _complete)
                        _lang_missing = _started and needs_engine_language_nudge(_engine, _tech)
                        if not (_scope_incomplete or _lang_missing):
                            break
                        _scope_nudge_attempts += 1
                        hist = await self._build_history(slug, utility_llm, limit, main_model, role=base_role, large=_large, budget=_budget, summary_llm=llm)
                        # The next run's task is Glyph talking, so it is said as a named behaviour.
                        _mark = len(collected)
                        transcript = await run_task(
                                                    tagged_task("scope_incomplete", SCOPE_NUDGE, emit)
                                                    if _scope_incomplete else
                                                    tagged_task("engine_language", ENGINE_LANGUAGE_NUDGE, emit),
                                                    llm, registry, store, emit, manifest=manifest,
                                                    disabled_skills=disabled["skill"],
                                                    max_steps=step_cap, history=hist,
                                                    brief=(session or {}).get("brief") or "",
                                                    context_limit=self._limit_for(main_model, limit),
                                                    model=self._client_window_key(llm, main_model), context_budget=_budget,
                                                    should_stop=lambda: item.session_id in self._stop_sessions,
                                                    think=run_think,
                                                    verify_before_done=item.verify,
                                                    push_when_asking=_push_when_asking, read_only_intent=_read_only_intent,
                                                    inbox=self._open_inbox(item.session_id),
                                                    verifier=verifier, on_verify_escalate=on_verify_escalate, classify_ending=_classify_ending,
                                                    persist_calib=self.db.set_ctx_calib,
                                                    record_turn=self._turn_recorder(item.session_id),
                                    on_context_overflow=self._learn_context_window,
                                    on_model_answered=_main_answered,
                                                    large_model=_large)
                        _carried_saved = await self._save_carried(item.session_id, transcript, len(hist or []), collected[_mark:],
                                                 _budget, _answered_uid)
            except Exception as _e:
                await self._tail_failed(item, "the scope nudge", _e, emit)

            try:
                # Coverage guard for user tests: a run that opened more pages than it interacted with
                # walked the site rather than testing it. The instruction already says to DRIVE the site
                # and a real run still navigated 14 times while clicking twice — an instruction is not a
                # mechanism, so this counts what the browser actually did and sends the run back.
                if (session or {}).get("kind") == "usertest":
                    from glyph import config as _cfg          # own import: the scope guard above it
                    from glyph.improve.usertest import (         # imports this inside a narrower `if`
                        browser_coverage, needs_coverage_nudge, COVERAGE_NUDGE,
                    )
                    _ut_attempts = 0
                    while _ut_attempts < _cfg.USERTEST_NUDGE_MAX:
                        if item.session_id in self._stop_sessions:
                            break
                        if _run_failed(collected) is not None:
                            # The run's own last end was a run_error — its model call failed, it
                            # reached max steps, or it outgrew its window. A nudge is one more run
                            # of the same kind, not a fix for any of them.
                            break
                        _cov = browser_coverage(await self.db.get_tool_events(item.session_id))
                        if not needs_coverage_nudge(_cov):
                            break
                        _ut_attempts += 1
                        emit(ev.Notice(message=(
                            f"🧪 Only {_cov['interactions']} interaction(s) across {_cov['pages']} pages "
                            f"— sending the test back to actually drive them")))
                        hist = await self._build_history(item.session_id, utility_llm, limit,
                                                         main_model, role=base_role, large=_large, budget=_budget, summary_llm=llm)
                        _mark = len(collected)
                        transcript = await run_task(
                            tagged_task("usertest_coverage", COVERAGE_NUDGE, emit),
                            llm, registry, store, emit, manifest=manifest,
                            disabled_skills=disabled["skill"], max_steps=step_cap, history=hist,
                            brief=(session or {}).get("brief") or "", context_limit=self._limit_for(main_model, limit),
                            model=self._client_window_key(llm, main_model), context_budget=_budget,
                            should_stop=lambda: item.session_id in self._stop_sessions,
                            think=run_think, verify_before_done=item.verify,
                            push_when_asking=_push_when_asking, read_only_intent=_read_only_intent,
                            inbox=self._open_inbox(item.session_id),
                            verifier=verifier, on_verify_escalate=on_verify_escalate, classify_ending=_classify_ending,
                            persist_calib=self.db.set_ctx_calib,
                            record_turn=self._turn_recorder(item.session_id),
                            on_context_overflow=self._learn_context_window,
                            on_model_answered=_main_answered,
                            large_model=_large)
                        _carried_saved = await self._save_carried(item.session_id, transcript, len(hist or []), collected[_mark:],
                                                 _budget, _answered_uid)
            except Exception as _e:
                await self._tail_failed(item, "the user-test coverage nudge", _e, emit)

            try:
                # Planning-completeness guard: if scope is complete but no task tree was written,
                # nudge the model (up to PLAN_NUDGE_MAX times) to call task_write.
                # Runs inside the try so the nudge run's events accumulate in the same `collected`
                # list and are persisted by the existing finally/_persist in one go.
                # Skip entirely if the store has no project_dir (delegate/null stores, execute_plan branch).
                if hasattr(store, "project_dir"):
                    from glyph.agent.plan_guard import needs_plan_nudge, PLAN_NUDGE, COMPONENTS_NUDGE
                    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
                    from glyph import config as _cfg
                    slug = item.session_id
                    scope_bp = BlueprintStore(str(store.project_dir))
                    _nudge_attempts = 0
                    while _nudge_attempts < _cfg.PLAN_NUDGE_MAX:
                        if item.session_id in self._stop_sessions:
                            break
                        if _run_failed(collected) is not None:
                            # The run's own last end was a run_error — its model call failed, it
                            # reached max steps, or it outgrew its window. A nudge is one more run
                            # of the same kind, not a fix for any of them.
                            break
                        if _pb_phase is not None:
                            if _pb_spec_active:
                                from glyph.agent.planner import PLANNER_INTERVIEW_NUDGE, PLANNER_PLAN_NUDGE
                                _cur_phase, _cur_problems, _ = await self._project_build_phase(item, store)
                                if _cur_phase != _pb_phase:
                                    break
                                if _pb_phase == "interview":
                                    if _nudge_attempts >= 1:
                                        break
                                    _nudge = "interview"
                                else:
                                    _nudge = "problems" if _cur_problems else "spec_plan"
                            else:
                                # Phase-aware (legacy project-build): nudge ONLY while this run's
                                # own phase deliverable is missing.
                                if _pb_phase == "scope":
                                    break                    # the scope nudge loop above owns that phase
                                _cur_phase, _cur_problems, _ = await self._project_build_phase(item, store)
                                if _cur_phase != _pb_phase:
                                    break                    # deliverable landed — next run gets next phase
                                _nudge = ("components" if _cur_phase == "components"
                                          else "problems" if _cur_problems else "plan")
                        else:
                            sess_g = await self.db.get_session(slug)
                            wd_g = (sess_g or {}).get("working_dir") or ""
                            bp = BlueprintStore(resolve_blueprint_base(wd_g, str(store.project_dir), slug))
                            _node_count = len(bp.list_nodes(slug))
                            # nudge to write the tree when: a scoped run wrote nothing, OR a
                            # 'plan-task' run produced no tree (it must plan — it can't do the work).
                            _need = needs_plan_nudge(scope_bp.scope_complete(slug), _node_count) or \
                                (_is_plan_task and _node_count == 0)
                            if not _need:
                                break
                            _nudge = "plan"
                        _nudge_attempts += 1
                        hist = await self._build_history(slug, utility_llm, limit, main_model, role=base_role, large=_large, budget=_budget, summary_llm=llm)
                        # Which phase deliverable is missing decides what is said — each a named
                        # behaviour, since the next run's task is Glyph talking, not the person.
                        _mark = len(collected)
                        transcript = await run_task(
                                                    tagged_task("scope_incomplete", PLANNER_INTERVIEW_NUDGE, emit)
                                                    if _nudge == "interview" else
                                                    tagged_task("plan_missing", PLANNER_PLAN_NUDGE, emit)
                                                    if _nudge == "spec_plan" else
                                                    tagged_task("components_missing", COMPONENTS_NUDGE, emit)
                                                    if _nudge == "components" else
                                                    tagged_task("plan_review_rejected", _cur_problems, emit)
                                                    if _nudge == "problems" else
                                                    tagged_task("plan_missing", PLAN_NUDGE, emit),
                                                    llm, registry, store, emit, manifest=manifest,
                                                    disabled_skills=disabled["skill"],
                                                    max_steps=step_cap, history=hist,
                                                    brief=(session or {}).get("brief") or "",
                                                    context_limit=self._limit_for(main_model, limit),
                                                    model=self._client_window_key(llm, main_model), context_budget=_budget,
                                                    should_stop=lambda: item.session_id in self._stop_sessions,
                                                    think=run_think,
                                                    verify_before_done=item.verify,
                                                    push_when_asking=_push_when_asking, read_only_intent=_read_only_intent,
                                                    inbox=self._open_inbox(item.session_id),
                                                    verifier=verifier, on_verify_escalate=on_verify_escalate, classify_ending=_classify_ending,
                                                    persist_calib=self.db.set_ctx_calib,
                                                    record_turn=self._turn_recorder(item.session_id),
                                    on_context_overflow=self._learn_context_window,
                                    on_model_answered=_main_answered,
                                                    large_model=_large)
                        _carried_saved = await self._save_carried(item.session_id, transcript, len(hist or []), collected[_mark:],
                                                 _budget, _answered_uid)
            except Exception as _e:
                await self._tail_failed(item, "the planning nudge", _e, emit)

            # The meter, now the work is over: what the next run starts with, and this run's peak.
            await self._emit_resting(item.session_id, emit, collected, _budget, limit, main_model or "",
                                     saved=_carried_saved)
            # The answer the person reads: the run's last own reply, after every nudge. The
            # citation check and the second opinion below both read it.
            _said = next((getattr(e, "content", "") or "" for e in reversed(collected)
                          if getattr(e, "type", None) == "assistant_message_complete"
                          and not getattr(e, "delegation_id", None)
                          and not getattr(e, "internal", False)), "")
            _answer_checked: list = []
            try:
                # A claim needs evidence (docs/harness.md, law 5). An answer that argues from the
                # code cites file:line, and a citation is settled by a read: the file is there or not,
                # the line exists or is past the end. A benchmark answer made a plausible false claim
                # and nothing looked. Checked here, after every nudge, so it is the answer the person
                # reads; deterministic and bounded; it adds a note and never changes the run's status.
                if not item.deep_research and _citation_roots:
                    from glyph.agent import citations as _cit
                    _cites = _cit.find_citations(_said)
                    if len(_cites) >= _cit.MIN_CITATIONS:
                        async with asyncio.timeout(CITATION_CHECK_TIMEOUT_S):
                            _checked = await asyncio.to_thread(_cit.check_citations, _cites,
                                                               _citation_roots)
                        _answer_checked = _checked
                        _cit_note = _cit.citation_note(_checked)
                        if _cit_note:
                            emit(ev.Notice(message=_cit_note))
            except Exception as _e:
                await self._tail_failed(item, "checking the answer's citations", _e, emit)

            try:
                # What matters gets a second opinion (docs/harness.md, law 10). Two models planned
                # the same change: each found what the other missed, and one made a plausible false
                # claim. A plan offered to a person, or an answer that argues from the code at length
                # without having changed any, is reviewed with read-only tools and a fresh context —
                # before the plan is offered below, so the person reads the review first. It holds
                # the one shared queue for up to SECOND_OPINION_TIMEOUT_S, so only where somebody
                # reads it. Its failure is one note; the run's own status is untouched.
                from glyph.agent import second_opinion as _so
                # Where `_second_opinion` names the row it opened: the note below is then ITS note,
                # and the conversation shows it on the report the review checked, by that id.
                _so_row: dict = {}
                if (_so.eligible_run(kind=(session or {}).get("kind") or "normal",
                                     force_skill=item.force_skill or "", run_mode=item.run_mode,
                                     deep_research=item.deep_research,
                                     proposal=bool((session or {}).get("proposal_id")),
                                     unattended=self.is_unattended(item.session_id))
                        and item.session_id not in self._stop_sessions):
                    # The engine's signal for a tree written by THIS run (the plan promotion below
                    # reads the same), narrowed to a task_write that succeeded and is the run's own.
                    _so_wrote = any(getattr(e, "tool", None) in ("task_write", "submit_plan")
                                    and getattr(e, "ok", False)
                                    and not getattr(e, "delegation_id", None)
                                    for e in collected
                                    if getattr(e, "type", None) == "tool_call_result")
                    _so_wd = ((await self.db.get_session(item.session_id)) or {}).get(
                        "working_dir") or ""
                    _so_nodes = (self._session_nodes(item.session_id, store, _so_wd)
                                 if _so_wrote else [])
                    _so_offered = False
                    if _so_wrote and _pb_phase is not None:
                        # A project build writes its tree in attempts the deterministic plan review
                        # may reject; only the tree it ACCEPTED (the phase resolves to "ready") is
                        # the plan, and the person starts it with Run plan.
                        _so_phase, _, _ = await self._project_build_phase(item, store)
                        _so_offered = _so_phase == "ready"
                    elif _so_wrote:
                        # Offered, not started: the promotion below asks a person. A plan that
                        # starts on its own — approved, or nobody can be asked — would be reviewed
                        # for nobody before building starts.
                        _so_ask = registry.get("clarify")
                        _so_offered = (
                            not _diagnose_is
                            and any(n.status == "todo" and not n.children for n in _so_nodes)
                            and plan_start_needs_asking(
                                run_mode=item.run_mode,
                                approved=self.plan_is_approved(item.session_id),
                                force_skill=item.force_skill or "")
                            and getattr(_so_ask, "asker", None) is not None)
                    _so_changed = await self._run_changed_files(collected, _git_before)
                    # A tree written but not offered (rejected, or starting on its own) gets none,
                    # whatever its answer cites: the answer is about that tree.
                    if (not (_so_wrote and not _so_offered)
                            and _so.wants_second_opinion(_said, _so_offered,
                                                         changed_files=_so_changed)):
                        _so_tree = (self._second_opinion_tree(item.session_id, store, _so_nodes)
                                    if _so_offered else "")
                        _so_key = _so.answer_key(item.session_id, _said, _so_tree)
                        # Keys in insertion order, the oldest dropped past the bound.
                        _so_seen = getattr(self, "_second_opinions", None)
                        if _so_seen is None:
                            _so_seen = self._second_opinions = {}
                        if _so_key not in _so_seen:
                            _so_seen[_so_key] = None          # never twice for the same answer
                            while len(_so_seen) > _so.REMEMBERED_ANSWERS:
                                _so_seen.pop(next(iter(_so_seen)))
                            await self._second_opinion(
                                row=_so_row,
                                item=item, store=store, answer=_said, tree=_so_tree, models=_models,
                                checked=_answer_checked, roots=_citation_roots, run_llm=llm,
                                # The run's own denials — plan mode's included (no `preview` for a
                                # planning run) — not just the project's tool toggles.
                                main_model=main_model, disabled_tools=frozenset(disabled_tools) | _run_kind_blocked_tools(
                                    session, plan_mode=plan_mode, is_plan_task=_is_plan_task),
                                limit=limit,
                                sub_cap=sub_cap, emit=emit, current_delegation=current_delegation,
                                work_dir=work_dir,
                                wire=lambda reg: (_wire_sub_shell(reg, scope=None), _wire_sub_interaction(reg)),
                                effort=run_effort, cpp_allowed=_cpp, godot_fennara=_godot_fennara)
            except Exception as _e:
                # Same contract as `_tail_failed` — print it, say so once, let the tail go on — in
                # the words the person needs: this is not the run failing.
                traceback.print_exception(type(_e), _e, _e.__traceback__)
                # Stamped with its row when it had one (closed as `error`, the same reason on it);
                # None when it failed before it opened one, and the note is the only record.
                emit(ev.Notice(message=_so.failed_notice(_second_opinion_failure(_e)),
                               delegation_id=_so_row.get("id")))

            try:
                if hasattr(store, "project_dir"):
                    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
                    slug = item.session_id
                    scope_bp = BlueprintStore(str(store.project_dir))
                    # After nudges: if the phase's deliverable is STILL missing, tell the user —
                    # keyed off the phase resolver for project-build, raw node count otherwise.
                    _stuck_body = None
                    if _pb_phase is not None and _pb_phase not in ("scope", "interview"):
                        # THE one call that represents a completed planning attempt: the model's turn
                        # and every nudge it was given are over, and this is what the run produced.
                        _cur_phase, _, _ = await self._project_build_phase(item, store, advance=True)
                        item.end_reason = {"ready": "plan_review", "stuck": "stuck"}.get(_cur_phase, "")
                        if _cur_phase == _pb_phase:
                            _stuck_body = (f"The '{_pb_phase}' phase of the project build did not "
                                           f"finish despite nudges. Open the Plan tab and continue "
                                           f"the project build.")
                    elif _pb_phase is None:
                        sess_g = await self.db.get_session(slug)
                        wd_g = (sess_g or {}).get("working_dir") or ""
                        bp = BlueprintStore(resolve_blueprint_base(wd_g, str(store.project_dir), slug))
                        if scope_bp.scope_complete(slug) and not bp.list_nodes(slug):
                            _stuck_body = ("The scope is complete, but no tasks were written. Ask for "
                                           "a task tree to be laid out.")
                    if _stuck_body:
                        nid = uuid.uuid4().hex
                        src = await self._notif_source(item)
                        await self.db.add_notification(nid, item.project_id, "escalation",
                                                       "Plan phase incomplete", _stuck_body,
                                                       item.session_id, item.area_id, source=src)
                        self.broadcast({"type": "notification", "id": nid, "kind": "escalation",
                                        "title": "Plan phase incomplete", "body": _stuck_body,
                                        "session_id": item.session_id, "project_id": item.project_id,
                                        "source": src})
            except Exception as _e:
                await self._tail_failed(item, "the plan-incomplete check", _e, emit)

            try:
                await self._continue_to_next_phase(item, store, emit, collected, phase=_pb_phase,
                                                   ledger_active=_pb_ledger_active,
                                                   confirmed_at_start=_pb_confirmed_at_start)
            except Exception as _e:
                await self._tail_failed(item, "starting the next phase of the project build", _e, emit)

            try:
                if hasattr(store, "project_dir"):
                    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
                    slug = item.session_id
                    # Auto-run a freshly planned tree: if THIS run wrote a task tree (task_write) with
                    # actionable leaves — and it isn't a project-build run (the user drives those via
                    # "Run plan") or deep research — transition straight to execution, so a large task
                    # doesn't stall after only planning. execute_plan is resumable if interrupted.
                    # Never for a diagnose run (§4): task_write is an ordinary builtin, unblocked here
                    # like the rest of the tool set, and promoting would turn a run that only records
                    # what a repository IS into one that executes a task tree — with the full tool set —
                    # inside the user's own checkout. It must not become an implementation run at all,
                    # independent of what the reflection tail then does with that work_dir.
                    if (item.force_skill != "project-build" and item.run_mode != "execute_plan"
                            and not item.deep_research and not _diagnose_is):
                        _wrote_tree = any(getattr(e, "tool", None) == "task_write"
                                          for e in collected if getattr(e, "type", None) == "tool_call_result")
                        # Or it started a task of the plan, which the plan runner does instead.
                        _wrote_tree = _wrote_tree or _plan_handover[0]
                        if _wrote_tree and item.session_id in self._stop_sessions:
                            # A run you stopped does not go on to start what it planned — neither by
                            # asking (a card after a Stop, holding the queue) nor by a yes given earlier.
                            emit(ev.Notice(message=(
                                "🧭 The plan is written. It was not started, because you stopped the "
                                "run — press Run plan when you want it to go.")))
                            _wrote_tree = False
                        if _wrote_tree:
                            wd_g = ((await self.db.get_session(slug)) or {}).get("working_dir") or ""
                            _bp_ae = BlueprintStore(resolve_blueprint_base(wd_g, str(store.project_dir), slug))
                            _nodes = _bp_ae.list_nodes(slug)
                            if _nodes and any(n.status == "todo" and not n.children for n in _nodes):
                                _leaves = [n for n in _nodes if not n.children]
                                if plan_start_needs_asking(
                                        run_mode=item.run_mode,
                                        approved=self.plan_is_approved(item.session_id),
                                        force_skill=item.force_skill or ""):
                                    # Nobody said go. Offer it instead of starting a multi-day build on
                                    # a plan the human has not seen the shape of.
                                    _ask = registry.get("clarify")
                                    _asker = getattr(_ask, "asker", None) if _ask is not None else None
                                    # If it CANNOT ask, it starts. A gate that cannot reach anybody is
                                    # not a gate, it is a stall — and this promotion exists precisely so
                                    # a large task does not stop after only planning. Same reasoning as
                                    # UNATTENDED_ANSWERS in approval.py: with nobody there, waiting for
                                    # the user means stopping the shift until somebody happens to look.
                                    _answer: str | None = None
                                    if _asker is not None:
                                        try:
                                            _answer = await _asker(
                                                f"I have written a plan — {len(_leaves)} tasks. "
                                                f"Shall I start on it?",
                                                # Options, so answering is a click and not a guess at
                                                # which words this code happens to accept. Typing an
                                                # answer still works — wants_to_start reads the words.
                                                ["Yes, start now", "Not yet"])
                                        except Exception:
                                            _answer = None      # asking broke; do not strand the plan
                                    _go = wants_to_start(_answer)
                                    if not _go:
                                        self.hold_plan_start(item.session_id)
                                        emit(ev.Notice(message=(
                                            "🧭 Plan written. Say when you want me to start, or tell me "
                                            "what to change about it.")))
                                    # NOT a return. `_finish_run` — the tail that hands the session its
                                    # status back — sits after this try/finally, so returning here left
                                    # the session reading `running` for ever, with the Run plan button
                                    # disabled and no way back from inside the app. Fall through.
                                    if _go:
                                        self.approve_plan_start(item.session_id)
                                else:
                                    _go = True
                                if _go:
                                    emit(ev.Notice(message="🧭 Starting on the plan."))
                                    # Started from the conversation is started by the person, like Run plan:
                                    # every milestone gets its fix rounds back.
                                    for _n in _bp_ae.list_nodes(slug):
                                        if _n.fix_rounds or _n.handed_over:
                                            _c = _bp_ae.get_node(slug, _n.id)
                                            if _c is not None:
                                                _c.fix_rounds, _c.handed_over = 0, ""
                                                _bp_ae.write_node(slug, _c)
                                    await self.enqueue(item.session_id, item.project_id,
                                                       "Execute the plan.", run_mode="execute_plan")
            except Exception as _e:
                await self._tail_failed(item, "starting the written plan", _e, emit)
        finally:
            # Every step here is the run's own bookkeeping, and each fails alone (`_tail_failed`):
            # one that raises must neither stop the next nor turn a run that answered into an error.
            # It also runs when the run itself raised, and a raise here then hid that one.
            try:
                await _settle_deferred_conflicts()
            except Exception as _e:
                await self._tail_failed(item, "settling sub-agent branches", _e, emit)
            try:
                await self._report_outstanding_work(item, work_dir, store, collected, emit,
                                                    before=_git_before)
            except Exception as _e:
                await self._tail_failed(item, "the git report", _e, emit)
            try:
                await self._report_left_running(
                    _run_mark, emit,
                    project_id=item.project_id, session_id=item.session_id, cwd=work_dir or "",
                )
            except Exception as _e:
                await self._tail_failed(item, "the check for programs left running", _e, emit)
            # Emitted here rather than on the execute_plan path alone: a raise, a stop and a pause
            # end a run too, and a future branch that forgets is covered by the same line. Before
            # the flush, so it is persisted with the run it ends. `delegation_id=""` rather than
            # None because the emit wrapper fills a None in with whatever delegation was last
            # active — which would tag the run's own end as a sub-agent's.
            if not _announced_end[0]:
                try:
                    emit(ev.RunFinished(delegation_id=""))
                except Exception as _e:
                    await self._tail_failed(item, "announcing the run's end", _e, emit)
            if item.session_id in self._stop_sessions:
                item.stop_pressed = True
            self._stop_sessions.discard(item.session_id)
            # Deep research already persisted its report via record(); drop the final report
            # event so _persist doesn't write a second copy, then move the report to the end.
            try:
                if item.deep_research:
                    # The same carried arguments and the same lock as every other write: a step
                    # whose start went out in an earlier flush keeps its command, and a screenshot
                    # flush still running cannot hand this write the same seq.
                    async with _flush_lock, _live_view.lock(item.session_id):
                        start = _persist_idx[0]
                        remaining = [e for e in collected[start:]
                                     if getattr(e, "type", None) != "assistant_message_complete"]
                        _persist_idx[0] = len(collected)
                        await self._persist(item.session_id, remaining, start_args=_start_args,
                                            streams=_streams)
                        _live_view.persisted(item.session_id, max(_seqs[start:_persist_idx[0]], default=0))
                else:
                    await flush_persist()  # persist whatever wasn't already flushed mid-run
            except Exception as _e:
                await self._tail_failed(item, "saving the run's events", _e)
            # After the last write is awaited, never before: closed earlier, a join in between
            # finds no tail and a database that does not yet hold the run's end.
            try:
                _live_view.end(item.session_id)
            except Exception as _e:
                await self._tail_failed(item, "closing the live view", _e)
            if item.deep_research and report_state["id"] is not None:
                try:
                    await self.db.update_message(report_state["id"],
                                                 seq=await self.db.next_seq(item.session_id))
                except Exception as _e:
                    await self._tail_failed(item, "placing the research report last", _e)
            try:
                await self._end_of_run(item.session_id)
            except Exception as _e:
                await self._tail_failed(item, "closing the run's browsers", _e)
            # The queue worker runs the next item in this same task: this run's session is no
            # longer the one a browser should tell.
            _browser_container.announcer.set(None)
            # Capture a PR opened during a github issue run so the issue-board shows the outcome.
            if _github_is:
                try:
                    await self._capture_github_pr(item.session_id, collected)
                except Exception as _e:
                    await self._tail_failed(item, "recording the pull request", _e)


        # Improvement-loop: if this run was fixing a proposal, run the deterministic gate + record it.
        if work_dir:
            try:
                # The review's own nested try: the person who pressed Review is not watching this
                # run — the inbox notification IS the delivery mechanism. Letting a review failure
                # fall into the outer except (print + swallow) would mean it finished, found
                # something (or nothing), and the user never hears about it. A partial write is
                # possible too (store.update succeeds, add_notification fails) — same fix covers it.
                try:
                    from glyph.improve.finalize import finalize_review

                    # work_dir + a runner, because a review must also put the checkout back: the
                    # branch prepare_fix moved it onto is restored by finalize_fix, which skips
                    # review runs entirely.
                    rev = await finalize_review(self.db, item.session_id, work_dir,
                                                run_command=_improve_rc)
                    if rev is not None:
                        n = len(rev["findings"])
                        if rev["status"] == "clean":
                            msg = "👀 Review: nothing to report"
                        elif rev["status"] == "unparseable":
                            msg = "👀 Review could not be read — nothing recorded, run it again"
                        else:
                            msg = f"👀 Review found {n} issue{'s' if n != 1 else ''}"
                        emit(ev.Notice(message=msg))
                except Exception as _re:
                    await self.db.add_notification(
                        uuid.uuid4().hex, item.project_id, "error",
                        "Review could not be recorded",
                        f"The review run finished but its findings could not be saved: {_re}",
                        session_id=item.session_id, source="improve")

                try:
                    # Same reasoning as the review's own nested try just above: whoever pressed
                    # Explore is watching a different tab (or nothing at all) by the time this run
                    # finishes, so the notification IS the delivery mechanism, and a failure here
                    # must not be swallowed by the outer except along with everything else.
                    from glyph.improve.finalize import finalize_explore

                    # `run_command` so it can check the tree: an investigation may now run things,
                    # and "it has no reason to write" is an instruction, not a mechanism.
                    exp = await finalize_explore(self.db, item.session_id, work_dir,
                                                 run_command=_improve_rc)
                    if exp is not None:
                        if exp["status"] == "unparseable":
                            msg = "🔎 Investigation could not be read — nothing recorded, run it again"
                        elif not exp["premise_holds"]:
                            msg = "🔎 Investigation: the premise doesn't hold"
                        else:
                            msg = "🔎 Investigation complete"
                        emit(ev.Notice(message=msg))
                except Exception as _ee:
                    await self.db.add_notification(
                        uuid.uuid4().hex, item.project_id, "error",
                        "Investigation could not be recorded",
                        f"The explore run finished but its report could not be saved: {_ee}",
                        session_id=item.session_id, source="improve")

                from glyph.improve.finalize import finalize_fix

                fin = await finalize_fix(self.db, item.session_id, work_dir,
                                         run_command=_improve_rc, engine=self)
                if fin is not None:
                    if fin.get("self_repair"):
                        msg = f"🔁 Fix rejected — self-repairing (attempt {fin.get('attempt')}): {fin['reason']}"
                    elif fin["passed"]:
                        msg = "🛠️ Fix accepted — branch ready to review"
                    else:
                        msg = f"🛠️ Fix rejected by gate ({fin['reason']})"
                    emit(ev.Notice(message=msg))
            except Exception as _e:
                await self._tail_failed(item, "the improve finalize", _e)

        # (An ideas run posts no notification of its own: what it filed is told once, in the
        # morning digest — improve/digest.py — with the rhythm it came from. Phase 6.)

        await self._finish_run(item, final_status="done", work_dir=work_dir, emit=emit,
                               collected=collected, transcript=transcript, store=store,
                               utility_llm=utility_llm, llm=llm, base_role=base_role,
                               # The reflection tail is Glyph's own background work, not this run's
                               # (it never writes into a diagnose run's work_dir — see
                               # `_schedule_reflection` — but it is still not this run's to trigger).
                               # Its ordinary gate (a transcript, self_improve on, and a tool having
                               # been used) is satisfied by a run that greps and measures, so it has
                               # to be switched off rather than merely not tripped.
                               reflect=not _diagnose_is)

    def _run_ended(self, session_id: str, project_id: str, status: str, stopped: bool = False,
                   reason: str = "") -> None:
        """Tell `on_run_end` a top-level run is over. A push must not delay or fail the run, so it is
        scheduled here and its failure is printed there. `reason` names a `done` that still needs
        the person: "stuck" or "plan_review". A `blocked` end is stuck by definition; `paused` and
        `stopped` are the person's own doing."""
        if self.on_run_end is None or status not in ("done", "error", "blocked"):
            return
        # A Stop on an ordinary run still ends through `_finish_run` as "done"; the person who pressed
        # it is looking at the screen and must not be told "Done".
        if stopped:
            return
        # Nobody is behind an unattended run (autopilot): its "Done" is noise on a phone. A failure
        # or a run that needs the person is still news.
        if status == "done" and not reason and self.is_unattended(session_id):
            return
        try:
            task = asyncio.get_running_loop().create_task(
                self._safe_run_end(session_id, project_id, status, reason))
        except RuntimeError:
            return
        self._run_end_tasks.add(task)             # a task nobody holds can be collected mid-send
        task.add_done_callback(self._run_end_tasks.discard)

    async def _safe_run_end(self, session_id: str, project_id: str, status: str,
                            reason: str = "") -> None:
        try:
            if reason:
                await self.on_run_end(session_id, project_id, status, reason)
            else:
                await self.on_run_end(session_id, project_id, status)
        except Exception:
            traceback.print_exc()

    async def _finish_run(self, item, *, final_status, work_dir, emit, collected, transcript,
                          store, utility_llm, llm, base_role, force_reflect=False, reflect=True):
        """The run tail, shared by every path INCLUDING execute_plan. It used to live inline after
        an early `return` on the plan branch — so project builds, the runs that most need a diff
        card and a learning pass, were the only runs that got none of it.
        `final_status` is carried through so a blocked plan is never overwritten with "done"."""
        item.finished = True
        # A run whose own last end was a failure did not finish its work, whatever its caller
        # assumed: it is `error`, never `done`. Only "done" is corrected — a plan's blocked/stopped
        # already says the run did not finish, and says more than `error` would.
        if final_status == "done" and _run_failed(collected) is not None:
            final_status = "error"
        # Whatever the human said that no turn answered becomes a request of its own now, rather
        # than being answered by whatever that session runs next, days later, out of nowhere. The
        # worker's own `finally` (`_work`) does the same for a run that raised past this tail.
        await self.settle_interjections(
            item.session_id, stopped=item.session_id in getattr(self, "_stop_sessions", set()),
            failed=final_status == "error")
        # And no sub-agent is left claiming to still be working. Without this a killed run leaves a
        # line reading "working…" for ever, and an open row polls this session 721 times an hour.
        try:
            await self.db.settle_running_delegations(item.session_id)
        except Exception:
            pass
        # Everything here runs after the run's answer, so none of it may raise out of `_run`: the
        # worker would write `error` over a run that answered. That includes this write — the run
        # decided its status, and one that could not be written is not corrected by writing
        # `error` in its place.
        try:
            await self.db.set_session_status(item.session_id, final_status)
            self.broadcast({"type": "session_status", "session_id": item.session_id,
                            "status": final_status})
            if not (item.moved_on and final_status == "done"):
                self._run_ended(item.session_id, item.project_id, final_status,
                                stopped=item.stop_pressed or item.session_id in self._stop_sessions,
                                reason=item.end_reason)
        except Exception as _e:
            await self._tail_failed(item, "recording the session's status", _e)

        if work_dir:  # surface what changed (diff card) with a one-click undo when safe
            await self._emit_change_summary(item.session_id, work_dir, emit)

        # Persist + broadcast the all-time token totals (one DB write per task, not per turn).
        try:
            await self.db.set_setting("global_tokens_in", str(self._global_in))
            await self.db.set_setting("global_tokens_out", str(self._global_out))
            self.broadcast({"type": "global_saved", "tokens_in": self._global_in,
                            "tokens_out": self._global_out})
        except Exception:
            pass

        # A failed run surfaces as a run_error event (run_agent doesn't re-raise) → inbox. The same
        # judgement as the status above (`_run_failed`): the RUN's own last end. It took the first
        # run_error of any kind — a sub-agent's included — and filed "Run failed" for a run whose
        # session read `done`. A sub-agent's failure is on its own row in the session.
        msg = _run_failed(collected)
        if msg is not None:
            try:
                nid = uuid.uuid4().hex
                src = await self._notif_source(item)
                await self.db.add_notification(nid, item.project_id, "error", "Run failed",
                                               str(msg)[:500], item.session_id, item.area_id, source=src)
                self.broadcast({"type": "notification", "id": nid, "kind": "error",
                                "title": "Run failed", "body": str(msg)[:500],
                                "session_id": item.session_id, "project_id": item.project_id,
                                "source": src})
            except Exception:
                traceback.print_exc()

        # Session-kind OUTCOMES (a finished charter, user-test findings). Deliberately NOT part of the
        # reflection tail, and awaited rather than fire-and-forget: these depend only on the run's FINAL
        # MESSAGE, so gating them on "did this run use a tool" fails exactly the synthesis turn that
        # produces them (writing a charter calls nothing), and gating them on the self-improvement
        # setting is unrelated to whether the user's charter gets saved. Both helpers are kind-gated
        # internally, so this is a cheap no-op for ordinary runs.
        if transcript:
            try:
                await self._persist_session_outcomes(item.session_id, transcript, emit)
            except Exception as _e:
                await self._tail_failed(item, "saving the session's outcomes", _e)

        # Self-improvement reflection: fire-and-forget AFTER the task is marked done so
        # it never blocks the UI or the single-worker queue. Selective: only reflect on
        # runs that actually used a tool (skip trivial Q&A). `force_reflect` is the plan path:
        # its synthetic transcript has no tool markers, but a plan run definitionally worked.
        try:
            if (reflect and transcript and self.reflect_enabled and self.reflect_enabled()
                    and (force_reflect or _used_tools(transcript))):
                self._schedule_reflection(transcript, store, utility_llm, llm, item.session_id,
                                          item.project_id, default_tier="project", role=base_role,
                                          work_dir=work_dir)
        except Exception as _e:
            await self._tail_failed(item, "scheduling the reflection", _e)

    async def _run_changed_files(self, collected, before: dict | None) -> bool:
        """Did this run change any file? A `files` write/append/edit it (or a sub-agent) made, or —
        when the run's start was snapshotted — anything git sees moved since. Without a snapshot
        (no repository) a shell-made change is not seen; the explicit writes still are."""
        for e in collected:
            if (getattr(e, "type", None) == "tool_call_start" and getattr(e, "tool", "") == "files"
                    and _safe_args(getattr(e, "args_raw", "") or "").get("action")
                    in ("write", "append", "edit")):
                return True
        if before is None:
            return False
        from glyph.agent.repo_state import difference, snapshot
        try:
            after = await asyncio.to_thread(snapshot, before["roots"])
            rows, _ = difference(before["state"], after)
        except Exception:
            traceback.print_exc()
            return False          # unknown, as with no snapshot: the explicit writes decided
        return bool(rows)

    def _second_opinion_registry(self, store, disabled_tools, project_id):
        """The second opinion's tools: what reads, and nothing else — `files` read-only."""
        from glyph.agent import second_opinion as _so
        reg = self._registry_for(store, set(disabled_tools or ()) | SECOND_OPINION_DISABLED,
                                 project_id)
        for name in list(reg.names()):     # fail closed: a registry that cannot remove raises
            if name not in _so.READS:
                reg.remove(name)
        expose_core(reg, _so.CORE)
        fl = reg.get("files")
        if fl is not None:
            fl.read_only = True
        return reg

    def _session_nodes(self, session_id: str, store, work_dir: str) -> list:
        """The task tree this session holds (its nodes); [] without a project store."""
        if not hasattr(store, "project_dir"):
            return []
        from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
        return BlueprintStore(resolve_blueprint_base(work_dir, str(store.project_dir),
                                                     session_id)).list_nodes(session_id)

    @staticmethod
    def _is_empty_repo(work_dir: str) -> bool:
        """True when `work_dir` exists and holds no non-hidden files or directories (greenfield)."""
        try:
            if not work_dir or not os.path.isdir(work_dir):
                return False
            for entry in os.scandir(work_dir):
                if entry.name.startswith("."):
                    continue
                return False
            return True
        except OSError:
            return False

    def _second_opinion_tree(self, session_id: str, store, nodes: list) -> str:
        """The task tree as the reviewer reads it; "" when there is none."""
        if not nodes:
            return ""
        from glyph.agent import second_opinion as _so
        header = ""
        try:
            from glyph.knowledge.plan_review import plan_summary
            from glyph.knowledge.project_spec import SpecStore, spec_plan_summary
            from glyph.knowledge.requirements import LedgerStore
            ss = SpecStore(str(store.project_dir))
            if ss.exists(session_id):
                spec = ss.load(session_id)
                if spec.goal or spec.items:
                    header = spec_plan_summary(nodes, spec)
            else:
                ledger = LedgerStore(str(store.project_dir)).load(session_id)
                if any(r.status == "active" for r in ledger.requirements):
                    header = plan_summary(nodes, ledger)
        except Exception:
            header = ""          # the outline is the review; the count line is a courtesy
        return _so.render_tree(nodes, header)

    def _settings_run_models(self, session: dict | None = None) -> RunModels:
        """The models for work outside a run (no listing is asked, so a chosen model is taken as
        available): the standalone decompose, the autopilot's second check."""
        return run_models(session or {}, getattr(self, "_llm_settings", None) or {},
                          resolve=getattr(self, "model_resolver", None))

    async def _resolve_run_models(self, session: dict | None) -> RunModels:
        """A run's models, decided once at its start. A chosen model (and/or worker model) is
        checked against the chat listing — one bounded read (cached 30 s), so a run is never held
        longer than CHOSEN_MODEL_CHECK_S; a listing that does not answer reads as unreachable and
        the run falls back to Settings, which it says."""
        from glyph.agent.run_models import WORKER_SAME
        settings = getattr(self, "_llm_settings", None) or {}
        check = lambda ref: ""                                   # noqa: E731
        chosen = str((session or {}).get("model") or "")
        worker_raw = str((session or {}).get("worker_model") or "")
        worker_ref = worker_raw if worker_raw and worker_raw != WORKER_SAME else ""
        window = 0
        refs_to_check = [r for r in (chosen, worker_ref) if r]
        if refs_to_check:
            # Only the chosen model(s)' own servers are asked: a sleeping server the choices do not
            # live on must not fail (or slow) the check.
            all_servers = _model_servers.servers_from_settings(settings)
            need_sids = {_model_servers.split_ref(r)[0] for r in refs_to_check}
            servers = (all_servers if None in need_sids
                       else [s for s in all_servers if s.id in need_sids])
            listing = None
            try:
                async with asyncio.timeout(CHOSEN_MODEL_CHECK_OUTER_S):
                    listing = await _model_servers.list_chat_models(
                        servers, timeout=CHOSEN_MODEL_CHECK_S)
            except Exception:                                    # noqa: BLE001 — never fail a run over it
                listing = None
            check = _availability(listing)
            # The listing already names the window (max_model_len): the run's tier is known from
            # its first line, before the context probe, at no extra I/O.
            if chosen:
                sid, _ = _model_servers.split_ref(chosen)
                window = next((int(m.context or 0) for s in (listing or [])
                               if sid is None or s.id == sid
                               for m in s.models if m.id == _model_servers.plain(chosen)), 0)
        models = run_models(session or {}, settings, available=check,
                            resolve=getattr(self, "model_resolver", None), window=window)
        if not models.chosen:
            # Following Settings, the main model is judged by its own listed window too: one read
            # of its server's listing, bounded like the chosen model's check and cached with it.
            models = replace(models, window=await self._listed_window(models.main, settings))
        return models

    @staticmethod
    def _apply_cold_start_node_hint(sub_llm, parent_llm) -> None:
        """If `sub_llm` is a different model on the same Slipstream server as `parent_llm` and has
        no explicit node hint yet, suggest a disjoint node so a cold-start avoids evicting the
        planner."""
        if sub_llm is None or sub_llm is parent_llm:
            return
        if getattr(sub_llm, "node_hint", ""):
            return
        sub_srv = getattr(sub_llm, "server", None)
        sub_model = getattr(sub_llm, "model", "") or ""
        parent_model = getattr(parent_llm, "model", "") or ""
        if sub_srv is None or not sub_model:
            return
        try:
            from glyph import router_control
            hint = router_control.suggested_cold_start_node(sub_srv, sub_model, avoid_model=parent_model)
            if hint and hasattr(sub_llm, "node_hint"):
                sub_llm.node_hint = hint
        except Exception:                                        # noqa: BLE001
            pass

    async def _listed_window(self, ref: str, settings: dict) -> int:
        """The window `ref`'s server lists for it (`max_model_len`), or 0 when it lists none or does
        not answer in time."""
        if not ref:
            return 0
        try:
            servers = _model_servers.servers_from_settings(settings)
            server, _, _ = _model_servers.resolve_now(ref, servers)
            async with asyncio.timeout(CHOSEN_MODEL_CHECK_OUTER_S):
                listing = await _model_servers.list_chat_models([server], timeout=CHOSEN_MODEL_CHECK_S)
            return _model_servers.window_in(listing, _model_servers.plain(ref))
        except Exception:                                        # noqa: BLE001 — never fail a run over it
            return 0

    def _role_effort(self, role: str, fallback: str = "", *, session_override: str = "") -> str:
        """Resolve thinking depth for a sub-role (`decomposition`, `verification`, `execution`,
        `utility`, `escalation`): session override > Settings `role_reasoning_effort[role]`
        (> legacy `worker_reasoning_effort` for execution) > `fallback`."""
        settings = getattr(self, "_llm_settings", None) or {}
        role_map = settings.get("role_reasoning_effort") or {}
        configured = role_map.get(role, "") if isinstance(role_map, dict) else ""
        legacy = settings.get("worker_reasoning_effort", "") if role == "execution" else ""
        return resolve_effort(session_override, configured, legacy, fallback) or ""

    def _llm_for(self, model, models: RunModels | None = None):
        """A client for `model`; built as the conversation's explicit choice when it is one, and with
        the run's tier when it is the run's main model (any other model's tier is its own listed
        window, which build_llm reads)."""
        main = bool(models is not None and model and model == models.main)
        worker = bool(models is not None and model and model == models.execution and models.worker_chosen)
        explicit = (main and models.chosen) or worker
        large = large_tier(models.window) if main else None
        return _build_client(self.llm_factory, model, explicit, large)

    def _second_opinion_client(self, run_model, main_model, models: RunModels | None = None):
        """The reviewer's client and its honest label — shared by the plan's second opinion and the
        second check of findings. A configured `verification_model` other than the run's own is
        asked for; the label is read off the client that was BUILT, because single-model mode
        builds the one model whatever the setting says, and the label must not name a model that
        did not answer."""
        from glyph.agent import second_opinion as _so
        run_model = run_model or main_model or ""
        configured = (models or self._settings_run_models()).verification
        # By plain id: "router::glm" and "glm" are the same model, and a "second" opinion from it
        # would be the run judging itself. The same id on two servers therefore also counts as one
        # model — accepted: the cost is a skipped second opinion in a rare setup, never a self-review.
        differs = bool(configured) and (_model_servers.plain(configured)
                                        != _model_servers.plain(run_model))
        reviewer_llm = self.llm_factory(configured if differs else (run_model or main_model))
        return reviewer_llm, _so.review_label(getattr(reviewer_llm, "model", None), run_model)

    async def _check_roots(self, project_id: str) -> list[tuple[str, str]]:
        """[(part name, root)] a finding's citations are checked against: the project's parts, or
        its one folder."""
        try:
            roots = [(str(p.get("name") or ""), str(p.get("root_dir") or ""))
                     for p in await self.db.list_parts(project_id)]
        except Exception:                                   # noqa: BLE001
            roots = []
        roots = [(n, r) for n, r in roots if r]
        if not roots:
            try:
                root = ((await self.db.get_project(project_id)) or {}).get("root_dir") or ""
            except Exception:                               # noqa: BLE001
                root = ""
            if root:
                roots = [("", root)]
        return roots

    async def check_findings(self, project_id: str, proposals: list, *,
                             session_id: str | None = None, emit=None,
                             run_model: str | None = None, current_delegation=None,
                             disabled_tools=frozenset(), limit: int | None = None,
                             sub_cap: int | None = None, effort: str = "",
                             models: RunModels | None = None):
        """The second check of model findings before they reach the person's list.

        Built from the plan second opinion's parts: its reviewer client and label, its read-only
        judge registry, `_open_judge_row` + `_run_judge` under SECOND_OPINION_TIMEOUT_S, and a
        recheck of the judge's own citations — a `confirmed` whose file:line does not check out
        reads as unverified. At most `second_opinion.MAX_FINDINGS` go to one judge.

        With no `session_id` (the autopilot's server-side paths) it opens one session of kind
        `check`, unattended, titled "Second check of N findings", so the judge's work can be opened
        like every other action. Never raises for a check that could not run: the result's `failed`
        says why, and the caller files nothing (it fails closed)."""
        from glyph.agent import second_opinion as _so
        proposals = list(proposals or [])
        settings = getattr(self, "_llm_settings", None) or {}
        main_model = run_model or settings.get("model") or None
        try:
            reviewer_llm, label = self._second_opinion_client(run_model, main_model, models)
        except Exception as exc:                            # noqa: BLE001
            return _so.CheckResult({}, "", failed=f"no reviewer model: {_describe_exc(exc)}")
        _set_effort(reviewer_llm, self._role_effort("verification", effort))
        if not proposals:
            return _so.CheckResult({}, label)
        roots = await self._check_roots(project_id)
        if session_id is None:
            session_id = await self._check_session(project_id)
            current_delegation = DelegationSlot()
            emit = self._check_emit(session_id, current_delegation)
        elif emit is None:
            emit = lambda _e: None                          # noqa: E731
        if limit is None:
            limit = self.context_limit
            if self.context_resolver:
                try:
                    limit = await self.context_resolver(main_model)
                except Exception:                           # noqa: BLE001
                    limit = self.context_limit
        if sub_cap is None:
            sub_cap = self.step_limit() if self.step_limit else self.max_steps
        # A judge run inside a sub-agent's tool call must hand the sub-agent its stamp back.
        prior = ((current_delegation["id"], current_delegation["actor"])
                 if current_delegation is not None else (None, None))
        verdicts: dict = {}
        try:
            for start in range(0, len(proposals), _so.MAX_FINDINGS):
                batch = proposals[start:start + _so.MAX_FINDINGS]
                verdicts.update(await self._check_batch(
                    project_id, session_id, batch, roots, reviewer_llm, label, emit,
                    current_delegation=current_delegation, disabled_tools=disabled_tools,
                    limit=limit, sub_cap=sub_cap, main_model=main_model))
        except asyncio.CancelledError:
            raise
        except BaseException as exc:                        # noqa: BLE001
            return _so.CheckResult({}, label, failed=_second_opinion_failure(exc))
        finally:
            if current_delegation is not None and prior[0] is not None:
                current_delegation["id"], current_delegation["actor"] = prior
        return _so.CheckResult(verdicts, label)

    async def _check_session(self, project_id: str) -> str:
        """The one `check` session a project's server-side checks share per UTC day — every refill of
        a shift judged in its own row there, not a session each (final review M6). Unattended:
        nothing it meets may wait for a person."""
        from datetime import datetime, timezone
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        cache = getattr(self, "_check_sessions", None)
        if cache is None:
            cache = self._check_sessions = {}
        sid = cache.get((project_id, day))
        if sid and await self.db.get_session(sid):
            return sid
        sid = uuid.uuid4().hex
        await self.db.create_session(sid, project_id, f"Second checks · {day}", kind="check")
        await self.set_unattended(sid, True)
        for key in [k for k in cache if k[0] == project_id]:
            cache.pop(key)                     # yesterday's stays in the database, not in memory
        cache[(project_id, day)] = sid
        return sid

    def _check_emit(self, session_id: str, slot):
        """An emit for a check that has its own session: stamped like a run's, and broadcast."""
        def emit(event):
            if hasattr(event, "at") and getattr(event, "at", "skip") is None:
                object.__setattr__(event, "at", time.time())
            if slot["id"] and hasattr(event, "delegation_id") and \
                    getattr(event, "delegation_id", "skip") is None:
                object.__setattr__(event, "delegation_id", slot["id"])
            data = event.model_dump()
            data["session_id"] = session_id
            self.broadcast(data)
        return emit

    async def _check_batch(self, project_id, session_id, batch, roots, reviewer_llm, label, emit, *,
                           current_delegation, disabled_tools, limit, sub_cap, main_model) -> dict:
        """One judge over at most MAX_FINDINGS findings; its verdicts after the citation recheck.
        Raises when the judge could not answer (after closing its row)."""
        from glyph.agent import citations as _cit
        from glyph.agent import second_opinion as _so
        by_root = dict(roots)
        findings = []
        for p in batch:
            src = p.source or {}
            file = str(src.get("file") or "")
            path = ""
            if file:
                base = by_root.get(p.part or "") or (roots[0][1] if len(roots) == 1 else "")
                if os.path.isabs(file):
                    path = file
                elif base:
                    path = os.path.join(base, file)
            findings.append({"id": p.id, "title": p.title, "part": p.part, "file": file,
                             "path": path, "line": src.get("line"),
                             "evidence": src.get("evidence") or "", "rationale": p.rationale,
                             "planned_change": p.planned_change})
        task = _so.finding_check_task(findings)
        manifest = Manifest()
        manifest.add("finding_check", _so.FINDING_CHECK_INSTRUCTION)
        did = f"second-check-{uuid.uuid4().hex}"
        n = len(batch)
        title = f"Second check ({label}) of {n} finding{'' if n == 1 else 's'}"
        store = None
        try:
            store = self.store_factory(project_id)
        except Exception:                                   # noqa: BLE001
            store = None
        reg = self._second_opinion_registry(store, disabled_tools, project_id)
        captured: list[str] = []
        errors: list[str] = []

        def sub_emit(e):
            if (getattr(e, "type", None) == "assistant_message_complete"
                    and not getattr(e, "internal", False)):
                captured.append(e.content or "")
                return
            if getattr(e, "type", None) == "run_error":
                errors.append(getattr(e, "message", "") or "")
                return
            emit(e)

        await self._open_judge_row(did, session_id, task, title, emit, playbook="second-check")
        try:
            self._wire_judge(reg, project_id=project_id, session_id=session_id,
                             work_dir=roots[0][1] if roots else "")
            fl = reg.get("files")
            if fl is not None:
                fl.read_only = True
                fl.part_roots = [r for _n, r in roots]
            cs = reg.get("code_search")
            if cs is not None:
                cs.part_roots = [r for _n, r in roots]
            # Shortly before the bound it is told to stop and give the verdicts it has (as the
            # second opinion is): what it reached stands, the rest reads as unverified.
            cut: list[bool] = []
            async with _offclock.bounded(_so.SECOND_OPINION_TIMEOUT_S) as clock:
                due = _so.wrap_up_due(clock)

                def wrap_up() -> bool:
                    if due():
                        cut.append(True)
                    return bool(cut)
                judged = await self._run_judge(did, task, reviewer_llm, reg, sub_emit,
                                               manifest=manifest, sub_cap=sub_cap,
                                               main_model=main_model, limit=limit,
                                               session_id=session_id,
                                               current_delegation=current_delegation,
                                               wrap_up=wrap_up)
                if cut and session_id not in getattr(self, "_stop_sessions", ()):
                    reply = await self._judge_last_word(reviewer_llm, judged,
                                                        _so.WRAP_UP_FINDINGS, session_id)
            if session_id in getattr(self, "_stop_sessions", ()):
                raise RuntimeError("the run was stopped")
            if not cut:
                reply = (captured[-1] if captured else "").strip()
            if not reply:
                raise RuntimeError(next((m for m in reversed(errors) if m.strip()),
                                        "the judge gave no answer"))
            verdicts = _so.parse_verdicts(reply, [p.id for p in batch],
                                          missing=_so.NOT_REACHED if cut else "no verdict given")
            reached = sum(1 for v in verdicts.values() if v.why != _so.NOT_REACHED)
            cites = {fid: _cit.find_citations(v.cite)[:1] for fid, v in verdicts.items()
                     if v.verdict == "confirmed"}
            ok: dict[str, bool] = {}
            flat = [(fid, c[0]) for fid, c in cites.items() if c]
            if flat and roots:
                try:
                    async with asyncio.timeout(CITATION_CHECK_TIMEOUT_S):
                        checked = await asyncio.to_thread(_cit.check_citations,
                                                          [c for _f, c in flat], roots)
                except (asyncio.TimeoutError, TimeoutError):
                    checked = []            # not checked is not confirmed
                for (fid, _c), k in zip(flat, checked):
                    ok[fid] = k.status == "ok"
            verdicts = _so.downgrade_unconfirmed(verdicts, ok)
            text = "\n".join(f"- {v.verdict}: {p.title}" + (f" ({v.cite})" if v.cite else "")
                             + (f" — {v.why}" if v.why else "")
                             for p in batch for v in [verdicts[p.id]])
            text = f"Second check ({label}):\n{text}"
            if cut:
                text += "\n\n" + _so.partial_check_note(reached, n)
            try:
                await self.db.set_delegation_result(did, "done", text)
            except Exception:                               # noqa: BLE001
                traceback.print_exc()
            emit(ev.DelegationComplete(id=did, ok=True, result=text, status="done"))
            return verdicts
        except BaseException as exc:
            why = _second_opinion_failure(exc)
            try:
                await self.db.set_delegation_result(did, "error", why)
            except Exception:                               # noqa: BLE001
                traceback.print_exc()
            emit(ev.DelegationComplete(id=did, ok=False, result=why, status="error"))
            raise
        finally:
            await self._close_registry_browser(reg)

    async def _second_opinion(self, *, item, store, answer: str, tree: str, checked: list,
                              roots: list, run_llm, main_model, disabled_tools, limit, sub_cap,
                              emit, current_delegation=None, work_dir: str = "", wire=None,
                              effort: str = "", cpp_allowed=None, godot_fennara=False,
                              row: dict | None = None, models: RunModels | None = None) -> None:
        """Review a plan with read-only tools and a fresh context, check the review's own
        citations, and give the conversation ONE labelled plain-text note (and the row its result
        and its outcome — the verdict the conversation shows on the report it checked).

        Built like the verifier: its own client and delegation row, a judge's registry and step
        cap, stamped so nothing it says re-enters the orchestrator's context. Raises on failure
        (the caller turns that into one note) after closing its row, so the line does not read
        "working…" for ever. `row` gets the row's id once it is open, so the caller's note names
        it. The note is stamped with that id: a note is UI-only (`_build_history` reads user and
        assistant rows), and the stamp is what ties it to its row rather than its wording."""
        from glyph.agent import citations as _cit
        from glyph.agent import second_opinion as _so
        run_model = getattr(run_llm, "model", None) or main_model or ""
        reviewer_llm, label = self._second_opinion_client(run_model, main_model, models)
        _set_effort(reviewer_llm, self._role_effort("verification", effort))
        task = _so.review_task(item.text, answer, tree, checked)
        wd_note = (f"\n\nWorking directory: {work_dir}\nYour file reads already run here."
                   if work_dir else "")
        if work_dir and tree.strip() and self._is_empty_repo(work_dir):
            wd_note += ("\nRepository state: empty/greenfield (no source code exists yet — audit "
                        "the task tree's dependencies, interfaces, acceptance criteria, and "
                        "completeness directly from the outline below; do not search for "
                        "non-existent source files).")
        manifest = Manifest()
        manifest.add("second_opinion", _so.INSTRUCTION + wd_note)
        did = f"second-opinion-{uuid.uuid4().hex}"
        title = f"Second opinion ({label})"
        reg = self._second_opinion_registry(store, disabled_tools, item.project_id)
        captured: list[str] = []
        errors: list[str] = []

        def sub_emit(e):
            # Its replies are held back — no assistant row at all; the conversation gets ONE note,
            # composed below with the label and the citation note. Steps and tokens go out stamped.
            if (getattr(e, "type", None) == "assistant_message_complete"
                    and not getattr(e, "internal", False)):
                captured.append(e.content or "")
                return
            if getattr(e, "type", None) == "run_error":
                # Kept, not forwarded: the run's end reads any run_error in its events as the RUN
                # failing and files "Run failed" in the inbox — for a run that is done. The one
                # note the caller emits carries this reason instead.
                errors.append(getattr(e, "message", "") or "")
                return
            emit(e)

        # Which answer this is about, by its exact text: the conversation puts the review on THAT
        # answer, whatever was said or written around it meanwhile.
        digest = _so.answer_digest(answer)
        await self._open_judge_row(did, item.session_id, task, title, emit,
                                   playbook="second-opinion", answer_digest=digest)
        if row is not None:
            row["id"] = did
        try:
            self._wire_judge(reg, project_id=item.project_id, session_id=item.session_id,
                             work_dir=work_dir, wire=wire, cpp_allowed=cpp_allowed,
                             godot_fennara=godot_fennara)
            fl = reg.get("files")
            if fl is not None:
                fl.read_only = True          # after the wiring, whatever it set
            # Shortly before the bound it is told to stop and write what it has: ten minutes of
            # checking cut off at the bound used to leave nothing but "it took longer than…".
            # Also cap steps (`SECOND_OPINION_MAX_STEPS`): when llm_max_steps is 0 (unlimited), a
            # reviewer without its own step cap can burn dozens of turns opening files one by one.
            so_cap = (min(sub_cap, _so.SECOND_OPINION_MAX_STEPS)
                      if sub_cap and sub_cap > 0 else _so.SECOND_OPINION_MAX_STEPS)
            cut: list[bool] = []
            async with _offclock.bounded(_so.SECOND_OPINION_TIMEOUT_S) as clock:
                due = _so.wrap_up_due(clock)

                def wrap_up() -> bool:
                    if due():
                        cut.append(True)
                    return bool(cut)
                judged = await self._run_judge(did, task, reviewer_llm, reg, sub_emit,
                                               manifest=manifest, sub_cap=so_cap,
                                               main_model=main_model, limit=limit,
                                               session_id=item.session_id,
                                               current_delegation=current_delegation,
                                               wrap_up=wrap_up)
                _hit_step_cap = bool(errors) and all("reached max steps" in e.lower() for e in errors)
                if cut and item.session_id not in self._stop_sessions:
                    reply = await self._judge_last_word(reviewer_llm, judged, _so.WRAP_UP,
                                                        item.session_id)
                elif (not captured and (not errors or _hit_step_cap) and judged
                      and any(m.get("role") == "tool" for m in judged)
                      and item.session_id not in self._stop_sessions):
                    # Hit the step cap while still investigating: ask for one tool-free wrap-up
                    # turn so the review still finishes cleanly instead of failing with no answer.
                    cut.append(True)
                    reply = await self._judge_last_word(reviewer_llm, judged, _so.WRAP_UP,
                                                        item.session_id)
            if not cut:
                reply = (captured[-1] if captured else "").strip()
            if item.session_id in self._stop_sessions:
                # Stopped while it reviewed: whatever it had said is not a finished second
                # opinion, and publishing it as one would be the lie. One note; nothing else.
                try:
                    await self.db.set_delegation_result(did, "stopped", _so.STOPPED_NOTICE)
                except Exception:
                    traceback.print_exc()
                emit(ev.DelegationComplete(id=did, ok=False, result=_so.STOPPED_NOTICE,
                                           status="stopped"))
                emit(ev.Notice(message=_so.STOPPED_NOTICE, delegation_id=did))
                return
            if not reply:
                raise RuntimeError(next((m for m in reversed(errors) if m.strip()),
                                        "the reviewer gave no answer"))
            partial = None
            if cut:
                # Written at the deadline: labelled with how much it rests on, so it never reads as a
                # full review — and, as a note, it keeps a `holds` from reading as a pass.
                checked_n, reply = _so.parse_checked(reply)
                partial = _so.partial_note(checked_n)
            note = None
            # Its own claims only: quoting the answer's unconfirmed citation back is the review
            # doing its job. Every one left that does not check out is listed, however few — a
            # short review with one invented file:line is the plausible false claim this catches.
            cites = _so.not_the_reviewers(_cit.find_citations(reply), checked)
            recheck_roots = list(roots or [])
            if tree.strip() and hasattr(store, "project_dir"):
                try:
                    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
                    bp_dir = BlueprintStore(resolve_blueprint_base(
                        work_dir, str(store.project_dir), item.session_id))._dir(item.session_id)
                    if bp_dir.is_dir():
                        recheck_roots.append(("blueprints", str(bp_dir)))
                except Exception:  # noqa: BLE001
                    pass
            rechecked = None
            if cites and recheck_roots:
                try:
                    async with asyncio.timeout(CITATION_CHECK_TIMEOUT_S):
                        rechecked = await asyncio.to_thread(_cit.check_citations, cites, recheck_roots)
                except (asyncio.TimeoutError, TimeoutError):
                    # The review is finished; a check of it that ran out of time is no reason to
                    # throw it away, nor to call it the review's own timeout.
                    rechecked = None
            if rechecked is not None:
                note = _cit.citation_note(rechecked, min_citations=1, what="review")
            elif cites:
                # Out of time, or no code to check them in: NOT a clean check. Said, and it keeps a
                # `holds` from reading as a pass, exactly as a reference that failed the check does.
                note = _so.unchecked_note(len(cites))
            if partial:
                note = f"{partial}\n\n{note}" if note else partial
            # The text for the row and the note (what the terminal client prints): the review
            # without its verdict line, which is the code's to read — the web view leaves it out
            # too. A line that names no clear verdict stays in, so the reader still sees it.
            text = _so.message(label, _so.parse_review_verdict(reply)[1], note)
            # What the report's line says: the reviewer's own last-line verdict, read in code —
            # none when it gave none, and never a pass resting on a citation that did not check out
            # or was never checked. And which answer it is about, for the conversation to find.
            outcome = _so.review_outcome(label, reply, note, answer=digest)
            try:
                await self.db.set_delegation_result(did, "done", text,
                                                    review_json=json.dumps(outcome))
            except Exception:
                traceback.print_exc()
            emit(ev.DelegationComplete(id=did, ok=True, result=text, status="done",
                                       review=outcome))
            # The note, readable without a click to any client that shows notes (the terminal
            # client), and no assistant row: a stamped assistant row after the run's answer was
            # taken for the answer by readers that pick "the last assistant row" (an initiative's
            # summary). The conversation folds it onto the report by its stamp.
            emit(ev.Notice(message=text, delegation_id=did))
        except BaseException as exc:
            why = _second_opinion_failure(exc)
            try:
                await self.db.set_delegation_result(did, "error", why)
            except Exception:
                traceback.print_exc()
            emit(ev.DelegationComplete(id=did, ok=False, result=why, status="error"))
            raise
        finally:
            await self._close_registry_browser(reg)

    def _wire_judge(self, sub_registry, *, project_id, session_id, work_dir="", wire=None,
                    password_provider=None, godot_fennara=False, cpp_allowed=None) -> None:
        """Wire a judge's registry (the verifier, the second opinion) to the workspace the work
        happened in: recall, the run-scoped sub-agent wiring, and the session's working directory.
        A judge never pushes, whatever `wire` set on `github`."""
        rt = sub_registry.get("recall")
        if rt is not None:
            rt.db = self.db
            rt.session_id = session_id
        from glyph import config as _cfg
        if wire is not None:
            # The run-scoped wiring (_wire_sub_shell + _wire_sub_interaction): python cwd,
            # vision confinement, the approval gate, and a working escalate.
            # The verifier used to hand-wire a subset and MISSED the confinement fixes —
            # its python tool ran with Glyph's own repo as cwd.
            wire(sub_registry)
            gt = sub_registry.get("github")
            if gt is not None:
                # read-only invariant: a judge must never push — strip what wire() set
                gt.manager = None
                gt.approver = None
        sh = sub_registry.get("shell")
        fl_ = sub_registry.get("files")
        for _t in (sh, fl_):
            if _t is not None:
                _t.secrets_closed = True      # a judge never reads a secret file (secret_files.py)
        if sh is not None:
            sh.password_provider = password_provider          # so the verifier can sudo too
            sh.cwd = work_dir or _cfg.DEFAULT_WORKSPACE        # never the Glyph repo
            sh.godot_fennara = godot_fennara
        if work_dir:
            if sh is not None:
                sh.process_manager = self.process_manager
                sh._project_id = project_id
                sh._session_id = session_id
            fl = sub_registry.get("files")
            if fl is not None:
                fl.base_dir = work_dir
                fl.cpp_allowed = cpp_allowed
                fl.godot_fennara = godot_fennara
            cse = sub_registry.get("code_search")
            if cse is not None:
                cse.cwd = work_dir
        # (github wiring above is stripped when wire() ran; with no wire() it was never set)

    async def _open_judge_row(self, did: str, session_id: str, task: str, title: str, emit,
                              node_id: str = "", playbook: str = "", lock=None,
                              answer_digest: str = "") -> None:
        """A judge's own delegation row, and the event that shows it.

        The mark (`current_delegation`) alone was enough while the timeline carried every row
        regardless of it; it stopped being enough the moment a delegated row was shown THROUGH its
        delegation, because a run with no row has nothing to click. On one real database that was
        2,659 verifier tool events and 62 verdicts — the evidence for whether each task actually
        passed — reachable nowhere.

        `answer_digest` (a second opinion): the answer it checks, on the row from the moment it
        opens — a review that later fails or is stopped still says which answer it was about."""
        if getattr(self, "db", None) is not None:
            try:
                # `lock`: the run's `_flush_lock`. `next_seq` reads MAX(seq) + 1, so two rows opened
                # close together could be handed the same timeline position without it.
                async with (lock if lock is not None else contextlib.nullcontext()):
                    await self.db.add_delegation(
                        did, session_id, None, task, title=title,
                        seq=await self.db.next_seq(session_id), node_id=node_id, playbook=playbook,
                        review_json=json.dumps({"answer": answer_digest}) if answer_digest else "")
            except Exception:
                pass          # a judge that cannot record its row still judges
        emit(ev.DelegationStarted(id=did, employee="", task=title, node_id=node_id,
                                  playbook=playbook, answer_digest=answer_digest))

    async def _run_judge(self, did: str, task: str, judge_llm, sub_registry, sub_emit, *,
                         manifest, sub_cap, main_model, limit, session_id,
                         current_delegation=None, wrap_up=None) -> list[dict]:
        """Run a judge under its own delegation id; its conversation when it ends.

        Stamped the same way delegate's runner/runner_with_id are: current_delegation is the ONLY
        thing emit's stamping check reads, and without it a judge's own messages/tool events reach
        _persist unmarked — indistinguishable from the orchestrator's own words on the very next
        turn. `wrap_up`: `() -> bool`, true once the judge must stop investigating — its loop ends
        at the next step, and the caller asks for its last word (`_judge_last_word`)."""
        from glyph.agent.loop import run_agent
        # The judge's OWN window: a verifier on another server is not the main model (item 1 of the
        # servers review) — and `_key` is what its loop files corrections under.
        _window, _key = await self._window_for_client(judge_llm, main_model, limit)
        if current_delegation is not None:
            current_delegation["id"] = did
            current_delegation["actor"] = ""
        try:
            # While it judges it holds a sequence on its server/model: other runs' shares count it (C4).
            with _model_servers.SERVER_LOAD.branch(getattr(judge_llm, "server", None),
                                                   model=getattr(judge_llm, "model", "") or ""):
                return await run_agent(task, judge_llm, sub_registry, sub_emit,
                                manifest=manifest, max_steps=sub_cap,
                                context_limit=_window,
                                verify_before_done=False, verifier=None,
                                # A judge's job is the verdict, not the work. Pushing back on a verdict
                                # that ends in a question would argue a REJECTED into an APPROVED —
                                # the one run that must be read exactly as written.
                                push_when_asking=False,
                                should_stop=lambda: (session_id in self._stop_sessions
                                                     or (wrap_up is not None and wrap_up())),
                                model=_key,
                                # Without these a judge could neither learn a rejected window nor
                                # correct a stale one — quietly running at a fraction of the context
                                # it was promised.
                                on_context_overflow=self._learn_context_window,
                                on_model_answered=self._on_model_answered,
                                # `getattr`: many tests build Engine via __new__ and skip __init__,
                                # and an attribute read on the run path must tolerate that.
                                persist_calib=getattr(getattr(self, "db", None), "set_ctx_calib", None),
                                # `session_id`, not `item`: a verifier also runs outside the queue
                                # item's scope (it is reached from the review path).
                                record_turn=self._turn_recorder(session_id),
                                large_model=large_tier(_window))
        finally:
            if current_delegation is not None:
                current_delegation["id"] = None
                current_delegation["actor"] = None

    async def _judge_last_word(self, judge_llm, messages: list[dict], prompt: str,
                               session_id: str) -> str:
        """A judge's last turn at its deadline: told to stop investigating, with NO tools on offer,
        it writes its verdict from what it has checked. A reply that is empty, still reaches for a
        tool, or cannot be had raises TimeoutError — the judge ran out of time, and saying so is
        all there is (the note it had before this turn existed)."""
        try:
            turn = await judge_llm.complete(
                list(messages) + [{"role": "user", "content": prompt}], [],
                should_stop=lambda: session_id in self._stop_sessions)
        except (asyncio.CancelledError, asyncio.TimeoutError, TimeoutError):
            raise
        except Exception as exc:                            # noqa: BLE001
            raise TimeoutError() from exc
        content = "" if getattr(turn, "tool_calls", None) else (getattr(turn, "content", "") or "").strip()
        if not content or "<tool_call>" in content:
            raise TimeoutError()
        return content

    def _make_verifier(self, project_id, session_id, store, main_model, disabled_tools,
                       limit, sub_cap, emit, work_dir="", password_provider=None,
                       disabled_skills=None, cpp_allowed=None, godot_fennara=False, wire=None,
                       effort="", current_delegation=None, evidence=None, seq_lock=None,
                       models: RunModels | None = None):
        """`evidence` is `(registry) -> [tool names]` the run's facts say a verifier will need
        beyond VERIFIER_CORE (a Godot project's own tools); None exposes the core alone.

        `effort` is the run's resolved task-vs-project reasoning effort. The verifier builds its
        own client, so without it a project set to `high` (or `off`) applied to the work but not to
        the judgement of the work."""
        from glyph.agent.verification import (DOCUMENT_VERIFICATION_PLAYBOOK, NoVerdict,
                                              VERIFICATION_PLAYBOOK, changed_work_note,
                                              committed_work_note, explicit_verdict,
                                              no_verdict_line, parse_verdict)

        async def _verify(sub_registry, messages, *, task: str = "", acceptance: str = "",
                          node_id: str = "", reference: str = "", committed_base: str = "",
                          committed_elsewhere: tuple = (), where: str = "",
                          changed: tuple = (), kind: str = "", recheck=None):
            """`task` and `acceptance` are WHAT WAS PROMISED. For years this closure ignored its
            `messages` parameter entirely, so the verifier judged a diff with no idea what the diff
            was supposed to deliver — it could reject broken work but never missing work. Now the
            promise is part of the prompt, and when `task` is empty (the top-level run path) it
            falls back to the conversation's first user message, which IS the task."""
            self._wire_judge(sub_registry, project_id=project_id, session_id=session_id,
                             work_dir=work_dir, wire=wire, password_provider=password_provider,
                             godot_fennara=godot_fennara, cpp_allowed=cpp_allowed)
            # A judge does not make files: `files` refuses, and what the shell changes is named
            # below (judge_hands) and voids an approval.
            lock_report_only(sub_registry)
            if sub_registry.get("files") is not None:
                sub_registry.get("files").read_only_reason = VERIFIER_REFUSAL
            changed = tuple(p for p in (changed or ()) if p)
            _fl = sub_registry.get("files")
            if _fl is not None and changed:
                # The files this run wrote are the work: the verifier may read them wherever they
                # are, with nobody asked. Only those files — the rest of the machine stays as closed
                # as it was, and writes keep their own confinement.
                _fl.read_roots = list(changed)
            captured = []
            # What the judge run itself said about how it ended, for the one line the person gets
            # when it ends without a verdict (no_verdict_line).
            _ended = {"outgrew": False, "window": None, "error": ""}

            def _window_said(msg: str):
                from glyph.agent.loop import _window_from_error
                m = re.search(r"(\d[\d,]{2,})-token (?:context )?window", msg or "")
                return _window_from_error(msg) or (int(m.group(1).replace(",", "")) if m else None)

            def sub_emit(ev_obj):
                kind_ = getattr(ev_obj, "type", None)
                if kind_ == "assistant_message_complete":
                    captured.append(ev_obj.content)
                elif kind_ == "behaviour_spoke" and getattr(ev_obj, "name", "") == "over_budget":
                    _ended["outgrew"] = True
                elif kind_ in ("notice", "run_error"):
                    msg = getattr(ev_obj, "message", "") or ""
                    w = _window_said(msg)
                    if w:
                        _ended["window"] = w
                        if kind_ == "run_error" or "did not fit" in msg or "outgrew" in msg:
                            _ended["outgrew"] = True
                    elif kind_ == "run_error":
                        _ended["error"] = msg
                emit(ev_obj)

            promised = (task or "").strip()
            if not promised:
                promised = next((m.get("content", "") for m in (messages or [])
                                 if m.get("role") == "user"), "").strip()[:2000]
            claim = next((m.get("content", "") for m in reversed(messages or [])
                          if m.get("role") == "assistant"), "").strip()[:2000]
            parts = []
            if promised:
                parts.append(f"TASK ASSIGNED (what was promised):\n{promised[:2000]}")
            if acceptance.strip():
                # A note about checks that could not run rides on the acceptance, after a fixed
                # header. It gets its own bound: under one 1,000-char cap a long acceptance plus a
                # long command cut off the REASON, and the verifier re-ran the broken check.
                from glyph.agent.accept_runner import BROKEN_CHECKS_HEADER, UNJUDGED_CHECKS_HEADER
                _acc = acceptance.strip()
                _cut = min((i for i in (_acc.find(BROKEN_CHECKS_HEADER), _acc.find(UNJUDGED_CHECKS_HEADER))
                            if i >= 0), default=-1)
                acc_text, note = (_acc[:_cut], _acc[_cut:]) if _cut >= 0 else (_acc, "")
                section = acc_text.strip()[:1000] + (f"\n\n{note[:1500]}" if note else "")
                parts.append(f"ACCEPTANCE CRITERION:\n{section.strip()}")
            if (reference or "").strip():
                parts.append(
                    "REFERENCE (compare against this — it is what the work is judged by):\n"
                    f"{reference.strip()[:1000]}\n"
                    "Open the reference file and the current result (screenshot it if it is visual) "
                    "and judge the work by how close it comes, naming the concrete differences.")
            if claim:
                parts.append(f"WORKER'S REPORT (the claim to check):\n{claim}")
            _roots = [r for r in [work_dir, *list(getattr(_fl, "part_roots", None) or []),
                                  *[os.path.dirname(p) for p in changed]] if r]
            if claim and not (committed_base or committed_elsewhere):
                # Whether a file the report names was changed is a fact git knows. Not said when the
                # work is committed: a clean tree then says nothing about what the run did.
                try:
                    from glyph.agent.verification import named_unchanged_note
                    _named = await asyncio.to_thread(named_unchanged_note, claim, changed, _roots)
                except Exception:                     # noqa: BLE001 — a missing note is the old prompt
                    _named = ""
                if _named:
                    parts.append(_named)
            _work_note = changed_work_note(changed, work_dir)
            if _work_note and not (where or "").strip():
                # The run's own writes, by absolute path — a top-level run used to say only "this
                # workspace", and a plan one folder above it, in no repository, was never opened.
                parts.append(_work_note)
                parts.append(
                    "Verify the work listed under WHAT THIS RUN CHANGED: FIRST confirm the promised "
                    "deliverable actually exists there, THEN confirm it does what was asked. "
                    "Determine whether it is ready to surface to the user.")
            elif (where or "").strip():
                # A project of several repositories: the work is where git says it is, which is
                # not necessarily the session's folder. Called "this workspace", the verifier
                # searched only there and rejected work committed in a sibling (Acme, 08).
                parts.append(where.strip())
                if _work_note:
                    # A plan leaf's own writes too: git names no file outside every repository.
                    parts.append(_work_note)
                parts.append(
                    "Verify the work where it was done — in the "
                    + ("repositories and files" if _work_note else "repositories")
                    + " named above: FIRST "
                    "confirm the promised deliverable actually exists there, THEN confirm it works. "
                    "Determine whether it is ready to surface to the user.")
            else:
                parts.append(
                    "Verify the work in this workspace: FIRST confirm the promised deliverable "
                    "actually exists here, THEN confirm it works. Determine whether it is ready to "
                    "surface to the user.")
            task = "\n\n".join(parts)
            # Tell the verifier WHERE the project is — its shell/files already run there, so it must
            # run git/tests directly and NOT try to navigate or 'find' the folder (which the
            # in-project guard blocks, leaving it unable to verify anything).
            wd_note = (f"\n\nWorking directory: {work_dir}\nYour shell and file paths are ALREADY "
                       "running here — you are in the project. Run `git status`, `git diff`, build/tests, etc. "
                       "DIRECTLY (without cd-ing or searching for the directory). NEVER try to navigate "
                       "outside it or `find` elsewhere; everything you need is here."
                       ) if work_dir and not (where or "").strip() else ""
            _outside = bool(_work_note) and "(outside the working directory)" in _work_note
            if work_dir and not (where or "").strip() and (kind == "document" or _outside):
                wd_note = (f"\n\nWorking directory: {work_dir}\nYour shell and relative paths start "
                           "here. The work is the files listed under WHAT THIS RUN CHANGED: read "
                           "them by their absolute paths, and the sources they name by theirs. Do "
                           "not search the rest of the machine.")
            if work_dir and (where or "").strip():
                wd_note = (f"\n\nWorking directory: {work_dir}\nYour shell and file paths start "
                           "here, and this is one repository of a project of several. The other "
                           "repositories named in the task (WHERE THE WORK IS) are part of the same "
                           "project: read them by their absolute paths — `git -C <path> log`, "
                           "`git -C <path> diff`, the files tool and code_search with the absolute path. "
                           "Do not search the rest of the machine; everything you need is in those "
                           "repositories.")
            from glyph.agent.context import project_context_block
            if hasattr(self, 'db') and self.db is not None:
                _vsess = await self.db.get_session(session_id)
                _vproj = await self.db.get_project(project_id)
                _vblock = project_context_block(
                    ((_vproj or {}).get("role", "") or ""), store,
                    ((_vsess or {}).get("brief") or ""), disabled_skills or set())
            else:
                _vblock = ""
            # When this run is fixing an Improve proposal, the deliverable is a COMMIT on a
            # branch, not a dirty tree — and the playbook's first instruction (`git status`,
            # `git diff`) then shows nothing at all. Say where the change is.
            _committed = ""
            _pid = (_vsess or {}).get("proposal_id") if hasattr(self, "db") and self.db else None
            if _pid:
                try:
                    from glyph.improve.dispatch import project_dir as _pdir
                    from glyph.knowledge.improve import ProposalStore as _PS
                    _p = next((x for x in _PS(_pdir(project_id)).load() if x.id == _pid), None)
                    _src = (_p.source or {}) if _p else {}
                    _committed = committed_work_note(str(_src.get("base_ref") or ""),
                                                     str(_src.get("fix_branch") or ""))
                except Exception:
                    _committed = ""      # a verifier without the note is the old behaviour, not a crash
            if committed_base or committed_elsewhere:
                # A plan leaf that ran on a branch of its own LANDED its work: committed, the tree
                # clean. The same note, for the range it landed (parallel C3) — per repository, in
                # each one its landing moved.
                _committed = committed_work_note(committed_base, elsewhere=committed_elsewhere)
            _tail = wd_note + _committed
            # The check follows the kind of deliverable, which the run decided from what it changed.
            _playbook = DOCUMENT_VERIFICATION_PLAYBOOK if kind == "document" else VERIFICATION_PLAYBOOK
            verifier_extra = (_vblock + "\n\n" + _playbook + _tail).strip() if _vblock else (_playbook + _tail).strip()
            # Named, so its bill reads persona + verifier (the loop adds the persona).
            verifier_manifest = Manifest()
            verifier_manifest.add("verifier", verifier_extra)
            _verif_model = (models or self._settings_run_models()).verification or main_model
            _verif_llm = self.llm_factory(_verif_model)
            _set_effort(_verif_llm, self._role_effort("verification", effort))
            _ledger = _claims_tool = None
            if kind == "document":
                # A document is verified claim by claim into a ledger code reads (agent/claims.py):
                # sized to the verifier's OWN window, told where the project really runs, and
                # re-checking only what the author disputed when this is a later round.
                from glyph.agent.claims import ClaimsTool, Ledger
                from glyph.agent.claims import document_env_note as _document_env_note
                from glyph.agent.loop import _is_doc_file
                _ledger = (recheck.recheck() if recheck is not None else
                           Ledger.from_paths([p for p in changed if _is_doc_file(p)] or list(changed)))
                _claims_tool = ClaimsTool(_ledger)

                async def _save_ledger():
                    # Saved as it grows: a verification stopped or out of time keeps what it checked.
                    if getattr(self, "db", None) is not None:
                        from glyph.agent.claims import LedgerReport as _LR
                        await self.db.set_delegation_partial(_verif_id, _LR.of(_ledger))
                _claims_tool.on_change = _save_ledger
                sub_registry.register(_claims_tool)
                _vwindow, _ = await self._window_for_client(_verif_llm, main_model, limit)
                _roots = [work_dir, *list(getattr(_fl, "part_roots", None) or []),
                          *[os.path.dirname(p) for p in changed]]
                verifier_manifest.add("ledger", await _document_env_note(_roots, _vwindow))
            # Stamp this run the same way delegate's runner/runner_with_id do (engine.py ~1339,
            # ~1421): current_delegation is the ONLY thing emit's stamping check reads, and without
            # it the verifier's own messages/tool events reach _persist unmarked — indistinguishable
            # from the orchestrator's own words on the very next turn. Not a `delegate` delegation
            # (no row in the `delegation` table), so a fresh id marks it "not the orchestrator's"
            # without pretending it is one.
            _verif_id = f"verify-{uuid.uuid4().hex}"
            await self._open_judge_row(_verif_id, session_id, task, "Verification", emit,
                                       node_id=node_id, playbook="verify", lock=seq_lock)
            async def _judge(judge_task, wrap_up=None):
                await self._run_judge(_verif_id, judge_task, _verif_llm, sub_registry, sub_emit,
                                      manifest=verifier_manifest, sub_cap=sub_cap,
                                      main_model=main_model, limit=limit, session_id=session_id,
                                      current_delegation=current_delegation, wrap_up=wrap_up)

            from glyph.agent import judge_hands as _judge_hands
            try:
                _hands_before = await asyncio.to_thread(_judge_hands.picture, _roots, changed)
            except Exception:                         # noqa: BLE001 — unwatched is the old behaviour
                _hands_before = None
            try:
                if _ledger is not None:
                    from glyph.agent.claims import BudgetClock, document_budget_s, run_document_passes
                    # A time budget that grows with the checklist: past it the passes end, and what
                    # is left is listed as not covered instead of running on for ever.
                    _clock = BudgetClock(document_budget_s(len(_ledger.uncovered())
                                                           + len(_ledger.rechecking)))

                    def _wrap_up() -> bool:
                        return _clock.spent() or session_id in getattr(self, "_stop_sessions", ())

                    async def _pass(brief, checklist, _ids):
                        _claims_tool.checklist = list(checklist)
                        await _judge(task + "\n\n" + brief, wrap_up=_wrap_up)
                        return captured[-1] if captured else ""

                    # About a fifth of the window, in characters, for the document text of one pass:
                    # the rest is the checks the pass runs. At 262k the whole plan is one pass.
                    with _offclock.register(_clock):
                        await run_document_passes(_ledger, _pass,
                                                  budget_chars=max(4000, int(_vwindow * 0.8)),
                                                  keep_going=lambda: not _wrap_up(),
                                                  why_stopped=lambda: (
                                                      "the verification was stopped before it was checked"
                                                      if session_id in getattr(self, "_stop_sessions", ())
                                                      else ""))
                else:
                    await _judge(task)
            except Exception as exc:
                # A judge that crashed judged nothing; that is said, never raised into the run whose
                # work it was checking. (Cancellation is not an Exception and still propagates.)
                _ended["error"] = f"{type(exc).__name__}: {exc}"
            if work_dir:  # safety net: never leave the workspace half-stashed
                await self._pop_verify_stash(work_dir)
            _hands: list[str] = []
            if _hands_before is not None:
                try:
                    _hands = await asyncio.to_thread(_judge_hands.since, _hands_before, _roots, changed)
                except Exception:                     # noqa: BLE001
                    _hands = []
            if _ledger is not None:
                # The verdict of a document is computed from its ledger, never read off the model.
                from glyph.agent.claims import LedgerReport
                approved = _ledger.approved()
                report = LedgerReport.of(_ledger) if _ledger.checked() else (captured[-1] if captured else "")
                _no_verdict = not _ledger.checked()
                _vstatus = "stopped" if _no_verdict else "done"
            else:
                approved, report = parse_verdict(captured[-1] if captured else "")
                _vstatus, _ = verification_outcome(captured[-1] if captured else "")
                _no_verdict = not approved and explicit_verdict(report or "") is None
            if _no_verdict:
                # Fail-safe kept (not approved), but said as what it is: no verdict, not a REJECTED.
                _stopped = ((report or "").startswith("⏹")
                            or session_id in getattr(self, "_stop_sessions", ()))
                report = NoVerdict(no_verdict_line(
                    model=_verif_model, stopped=_stopped, outgrew=_ended["outgrew"],
                    window=_ended["window"], error=_ended["error"]), report or "")
            if _hands:
                # The verifier changed the work it was judging. An approval of its own edit is no
                # verdict on the worker's; a rejection still says the work was not ready.
                if approved:
                    approved, _no_verdict, _vstatus = False, True, "stopped"
                    report = NoVerdict(_judge_hands.void_line(_verif_model, _hands), report or "")
                elif isinstance(report, NoVerdict):
                    report = NoVerdict(f"{report} {_judge_hands.note(_hands)}", report.report)
                else:
                    report = f"{report or ''}\n\n{_judge_hands.note(_hands)}".strip()
            _shown = (f"{report}\n\n{report.report}".strip() if _no_verdict else report)
            if getattr(self, "db", None) is not None:
                try:
                    await self.db.set_delegation_result(_verif_id, _vstatus, _shown or "")
                except Exception:
                    pass
            emit(ev.DelegationComplete(id=_verif_id, ok=approved, result=_shown or "",
                                       status=_vstatus))
            emit(ev.VerificationReport(ok=approved, report=_shown or "", incomplete=_no_verdict))
            if approved and _ledger is None:
                # An approval with gaps says so beside the answer, in code: the verifier's own
                # "Could not verify" never reached the person otherwise (verification.unverified).
                # (A document's gaps are said by the run's gate, once, when the work surfaces.)
                from glyph.agent.verification import unverified
                _gaps = unverified(report or "")
                if _gaps:
                    emit(ev.Notice(message="🔍 Approved, but verification could not check:\n" + _gaps))
            return approved, report

        async def verifier(messages, *, task: str = "", acceptance: str = "", node_id: str = "", reference: str = "",
                           committed_base: str = "", committed_elsewhere: tuple = (),
                           where: str = "", changed: tuple = (), kind: str = "", recheck=None):
            """Own the registry for exactly one verification.

            A registry owns a `BrowserTool`, and a verifier that LOOKS at the app (which is the
            whole point of giving it `preview` — see `_make_verifier`'s callers) launches a headful
            Chromium. A plan run is ONE run, so leaving these to `_close_run_browsers` held every
            verification's browser at once: measured on a live session, four `Verification`
            delegations and four Chromiums still alive hours later. The delegate and plan-leaf
            sub-agents already close their own as they end; this is the same contract for the
            third path that builds a registry per sub-run."""
            # A document is checked by reading it: nothing rendered changed, so the verifier is not
            # given the one tool that went and screenshotted an unrelated website 29 times.
            _not_for_prose = {"preview"} if kind == "document" else set()
            sub_registry = self._registry_for(store, set(disabled_tools) | SUB_AGENT_DISABLED | VERIFIER_DISABLED
                                              | _not_for_prose, project_id)
            expose_core(sub_registry, VERIFIER_CORE - _not_for_prose,
                        [t for t in (evidence(sub_registry) if evidence is not None else ())
                         if t not in _not_for_prose])
            try:
                return await _verify(sub_registry, messages, task=task, acceptance=acceptance,
                                     node_id=node_id, reference=reference,
                                     committed_base=committed_base,
                                     committed_elsewhere=committed_elsewhere, where=where,
                                     changed=changed, kind=kind, recheck=recheck)
            finally:
                # Best-effort by contract, and it also drops the registry from the run's sweep so
                # the backstop does not close the same browser twice.
                await self._close_registry_browser(sub_registry)

        return verifier

    async def decompose_node(self, session_id: str, node_id: str) -> dict:
        """Decompose a blueprint node into children via the planning LLM.

        Resolves the working-dir blueprint base, loads the node, delegates to
        _architect_decompose, broadcasts blueprint_updated, and returns
        {"ok": True, "children": <new child count>} or {"ok": False, "error": ...}.
        """
        from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
        sess = await self.db.get_session(session_id)
        wd = (sess or {}).get("working_dir") or ""
        store = self.store_factory((sess or {}).get("project_id") or "")
        bp = BlueprintStore(resolve_blueprint_base(wd, str(store.project_dir), session_id))
        node = bp.get_node(session_id, node_id)
        if node is None:
            return {"ok": False, "error": "no such node"}
        before = len(node.children or [])
        # Outside a run, but the conversation's own model still does its decomposition.
        await self._architect_decompose(bp, session_id, node,
                                        models=await self._resolve_run_models(sess))
        after_node = bp.get_node(session_id, node_id)
        after = len((after_node.children if after_node else None) or [])
        if after <= before:
            # Nothing was split out: the node is untouched and still blocked. Answered as ok, the
            # Plan tab said "Task broken down" over a task nothing had happened to.
            self.broadcast({"type": "blueprint_updated", "session_id": session_id})
            return {"ok": False, "children": 0,
                    "error": "it could not be broken down — nothing was split out"}
        if after_node is not None and after_node.status == "blocked":
            # Broken down is an answer: its pieces carry the work now, so it is no longer blocked and
            # no longer a question for anyone. (next_leaf walks into a container whatever its status,
            # but a card left on it read "Waiting for your decision" over work already under way.)
            bp.set_status(session_id, node_id, "todo")
            self.withdraw_cards(session_id, node_id)
        self.broadcast({"type": "blueprint_updated", "session_id": session_id})
        return {"ok": True, "children": after - before}

    async def _architect_decompose(self, bp, slug: str, node, emit=None, main_model: str = "",
                                   effort: str = "", models: RunModels | None = None) -> None:
        """Ask the planning model to split a blocked node into child tasks and write them.
        If nothing is produced, the node stays blocked — the loop handles that gracefully.
        emit: optional callable(event) — if provided, emits ActivityPhase(decompose) before
        splitting and BlueprintUpdated once after all children are written.
        main_model: fallback model name when decomposition_model is not set.
        effort: the run's resolved task-vs-project reasoning effort, if this split happens inside a
        run. Empty when called from the standalone decompose_node endpoint, which has no run to
        inherit from and so falls through to the role and global layers."""
        try:
            import glyph.agent.events as _ev
            from glyph.knowledge.blueprint import TaskNode
            models = models or self._settings_run_models()
            _decomp_model = models.decomposition or None
            if emit is not None:
                _emit_model = _decomp_model or main_model or ""
                emit(_ev.ActivityPhase(
                    phase="decompose", title=node.title,
                    model=_emit_model, node_id=node.id))
            prompt = (
                f"Split this blocked task into 2-4 concrete subtasks as a JSON array.\n\n"
                f"Task: {node.title}\n{node.body}\n\n"
                f"Return ONLY a JSON array of objects with keys: id, title, body, acceptance, checks.\n"
                f"Ids must be lowercase alphanumeric with hyphens (e.g. 'step-1').\n"
                f"Each subtask's `acceptance` must be verifiable for THAT subtask alone (e.g. a local "
                f"compile/parse check). Do NOT make a subtask's acceptance require the whole project to "
                f"build, launch, or run without crashes — that only passes once everything else is done, so "
                f"it fails and loops here. Whole-system 'run it and see it work' is a final task, not a subtask.\n"
                f"`checks` is what a MACHINE can run to settle it, as a JSON array — "
                f'[{{"type": "command", "command": "..."}}], or "file_exists"/"file_contains" with a '
                f'"path", or "http_ok" with a "url". Give each subtask one it can pass on its own. '
                f"Leave it as [] when there is honestly nothing machine-checkable for that piece; it "
                f"then inherits the parent task's check rather than being judged on prose alone."
            )
            llm = self._llm_for(_decomp_model, models)
            _set_effort(llm, self._role_effort("decomposition", effort))
            _on_token = (lambda d: emit(_ev.AssistantToken(delta=d))) if emit is not None else None
            _on_reasoning = (lambda d: emit(_ev.ReasoningToken(delta=d))) if emit is not None else None
            # `complete` has more implementations than the real client — every LLM double in the
            # suite, and any alternate backend — so ask before passing a new argument, exactly as
            # `_set_effort` getattrs before calling. A client that cannot take a schema simply
            # gets the unconstrained request, which is the case the retry below already covers.
            import inspect as _inspect
            try:
                _takes_schema = "response_schema" in _inspect.signature(llm.complete).parameters
            except (TypeError, ValueError):
                _takes_schema = False

            async def _ask(msgs):
                # `response_schema` constrains the answer where the provider takes it (measured: the
                # ds4/oMLX endpoint obeys it exactly) and is dropped where it does not — so the
                # parse below still has to be forgiving, and the retry below still has to exist.
                kw = {"response_schema": SUBTASK_SCHEMA} if _takes_schema else {}
                return await llm.complete(msgs, tools=[], on_token=_on_token,
                                          on_reasoning=_on_reasoning, **kw)

            turn = await _ask([{"role": "user", "content": prompt}])
            import json as _json

            def _gave_up(why: str) -> None:
                """Say why nothing came back. Every exit below used to be a bare `return` or a
                bare `except: pass`, so a decompose that produced nothing left no trace at all —
                and "the loop handles it" means the task blocks. Measured on a real run: task 03a
                blocked with `children=[]` and there was no way, afterwards, to tell which of the
                four silent paths had been taken."""
                if emit is not None:
                    emit(_ev.Notice(message=f"⚠️ Could not split '{node.title}': {why}"))
                print(f"Glyph: architect decompose produced nothing for {node.id}: {why}")

            text = getattr(turn, "content", "") or ""
            children_data = parse_subtasks(text)
            if children_data is None:
                # One blunt retry before giving up. On an unconstrained provider the first answer is
                # often prose — measured on a real run, 115 characters of it — and a task that
                # cannot be split blocks with its work half done. Restating the demand flatly costs
                # one call; giving up costs the task.
                retry = await _ask([
                    {"role": "user", "content": prompt},
                    {"role": "assistant", "content": text[:400]},
                    {"role": "user", "content": (
                        "That was not JSON and could not be used. Reply with NOTHING but a JSON "
                        'array, starting with [ and ending with ]. Each element: {"id": "step-1", '
                        '"title": "...", "body": "...", "acceptance": "...", "checks": []}. No prose, no '
                        "explanation, no code fence.")},
                ])
                retry_text = getattr(retry, "content", "") or ""
                children_data = parse_subtasks(retry_text)
                if children_data is None:
                    _gave_up(f"no JSON array in either answer ({len(text)} then "
                             f"{len(retry_text)} chars)")
                    return
            children = []
            for c in children_data:
                if not isinstance(c, dict) or not c.get("id") or not c.get("title"):
                    continue
                children.append(TaskNode(
                    id=str(c["id"]), title=str(c["title"]),
                    body=str(c.get("body", "")), acceptance=str(c.get("acceptance", "")),
                    # A split child is still a task, and a task nobody can check is a task judged
                    # on prose. Its own check when it brought a usable one, the parent's otherwise.
                    checks=checks_for_child(c, node),
                    # Same reasoning for the address: a split works in the repository the task it
                    # came from was addressed to.
                    part=node.part))
            if not children:
                _gave_up(f"none of the {len(children_data)} subtasks had both an id and a title")
                return
            bp.decompose(slug, node.id, children)
            if emit is not None:
                emit(_ev.BlueprintUpdated())
        except Exception as exc:
            # A failure leaves the node blocked and the run carries on — but it says so now.
            if emit is not None:
                emit(_ev.Notice(message=f"⚠️ Could not split '{node.title}': "
                                        f"{type(exc).__name__}: {exc}"))
            traceback.print_exc()

    async def auto_decompose_tree(self, bp, slug: str, max_depth: int = _AUTO_DECOMPOSE_MAX_DEPTH,
                                  emit=None, main_model: str = "",
                                  models: RunModels | None = None) -> int:
        """Recursively sweep todo leaves; for each leaf that looks_large, is within max_depth,
        and is not already marked auto_decomposed, call _architect_decompose to split it.
        Mark each processed node auto_decomposed (so it is split at most once).
        Re-scan after each split so newly created children are considered.
        Returns the count of nodes actually split (i.e. that gained children).

        Safety caps: at most 50 iterations total (prevents runaway on pathological trees).
        max_depth counts the depth from the tree root (root = depth 0).
        """
        from glyph.knowledge.blueprint import looks_large
        from dataclasses import replace

        # Bucket 3: a capable large-context model handles large leaves in one focused run — the
        # char-count looks_large sweep is scaffolding it doesn't need.
        if models is not None and large_tier(models.window):
            return 0

        _MAX_ITERATIONS = 50
        total_split = 0

        for _ in range(_MAX_ITERATIONS):
            # Build the current node map (re-read each iteration to pick up newly written children)
            nodes = bp.list_nodes(slug)
            by_id = {n.id: n for n in nodes}

            # Compute depth for each node by walking parent pointers
            def _depth(node_id: str, seen: frozenset) -> int:
                n = by_id.get(node_id)
                if n is None or not n.parent or n.parent == node_id or n.parent in seen:
                    return 0
                return 1 + _depth(n.parent, seen | {node_id})

            # Find the first eligible candidate: todo leaf, looks_large, not marked, under cap
            candidate = None
            for n in nodes:
                if n.children:
                    continue  # not a leaf
                if n.status != "todo":
                    continue
                if n.auto_decomposed:
                    continue
                if not looks_large(n):
                    continue
                if _depth(n.id, frozenset()) >= max_depth:
                    continue
                candidate = n
                break

            if candidate is None:
                break  # no more eligible leaves — done

            # Call _architect_decompose (may add children; may add nothing)
            before_node = bp.get_node(slug, candidate.id)
            before_child_count = len((before_node.children or []) if before_node else [])

            await self._architect_decompose(bp, slug, candidate, emit=emit, main_model=main_model,
                                            **({"models": models} if models is not None else {}))

            # Re-read to check whether children were added
            after_node = bp.get_node(slug, candidate.id)
            after_child_count = len((after_node.children or []) if after_node else [])

            children_added = after_child_count > before_child_count

            # Always mark the node so it isn't retried regardless of outcome
            if after_node is not None:
                bp.write_node(slug, replace(after_node, auto_decomposed=True))
            elif before_node is not None:
                bp.write_node(slug, replace(before_node, auto_decomposed=True))

            if children_added:
                total_split += 1

        return total_split

    async def _git(self, work_dir: str, *args: str, timeout: float = 20):
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=work_dir,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        async with asyncio.timeout(timeout):
            out, err = await proc.communicate()
        return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    async def _capture_checkpoint(self, session_id: str, work_dir: str) -> None:
        """Record the pre-task git state so the user can undo. One-click undo is only offered
        when the tree was CLEAN (committed) at start — the safe, common 'commit then let Glyph
        work' flow. Best-effort; non-git work dirs just get no checkpoint.
        `ref` is the branch HEAD was on: an undo on any other branch is refused."""
        try:
            rc, head, _ = await self._git(work_dir, "rev-parse", "HEAD")
            if rc != 0:
                self._checkpoints.pop(session_id, None)
                return
            _, status, _ = await self._git(work_dir, "status", "--porcelain")
            _, ref, _ = await self._git(work_dir, "symbolic-ref", "-q", "HEAD")
            self._checkpoints[session_id] = {
                "head": head.strip(), "clean": status.strip() == "", "ref": ref.strip(),
                "work_dir": work_dir}
        except Exception:
            self._checkpoints.pop(session_id, None)

    async def _capture_github_pr(self, session_id: str, collected: list) -> None:
        """If a github run opened a PR (open_pr → {pr_url}), persist it on the session so the
        issue-board can show 'PR #n' as the fix outcome. Best-effort: last PR wins; a URL we
        can't parse a number from is still stored (number left NULL)."""
        pr_url = None
        for e in collected:
            if getattr(e, "type", None) == "tool_call_result" and getattr(e, "tool", None) == "github":
                url = (getattr(e, "result", None) or {}).get("pr_url")
                if url:
                    pr_url = url
        if not pr_url:
            return
        m = re.search(r"/pull/(\d+)", pr_url)
        await self.db.set_session_github(session_id, pr_number=int(m.group(1)) if m else None,
                                         pr_url=pr_url)

    async def _emit_change_summary(self, session_id: str, work_dir: str, emit) -> None:
        """After a task, surface what changed (git diff) as a reviewable card; can_undo is true
        only when there's a clean-start checkpoint to restore to, and Undo would take nothing off
        the branch but commits Glyph landed in this session (`_undo_refusal`)."""
        try:
            rc, status, _ = await self._git(work_dir, "status", "--porcelain")
            if rc != 0:
                return
            cp = self._checkpoints.get(session_id)
            # Work a concurrent turn's writers landed is COMMITTED, so the tree reads clean after
            # the very turns that put commits on the person's branch. What changed since the task
            # started is measured from the checkpoint's HEAD, commits included — but only on the
            # same branch, grown from that HEAD: after a switch, or a reset, another branch's own
            # commits are not this task's changes.
            since = None
            if cp and cp.get("head") and cp.get("work_dir") == work_dir:
                _, head, _ = await self._git(work_dir, "rev-parse", "HEAD")
                _, ref, _ = await self._git(work_dir, "symbolic-ref", "-q", "HEAD")
                if (head.strip() and head.strip() != cp["head"]
                        and ref.strip() == cp.get("ref", "")
                        and (await self._git(work_dir, "merge-base", "--is-ancestor", cp["head"],
                                             "HEAD"))[0] == 0):
                    since = cp["head"]
            if not status.strip() and since is None:
                return
            files = [{"path": ln[3:], "status": ln[:2].strip()} for ln in status.splitlines() if ln[3:]]
            if since is not None:
                _, names, _ = await self._git(work_dir, "diff", "--name-status", "--no-renames", since)
                seen = {f["path"] for f in files}
                for ln in names.splitlines():
                    st, _, path = ln.partition("\t")
                    if path and path not in seen:
                        files.append({"path": path, "status": st.strip()})
                        seen.add(path)
                _, diff, _ = await self._git(work_dir, "diff", since)
            else:
                _, diff, _ = await self._git(work_dir, "diff")
            can_undo = bool(cp and cp.get("clean")) and await self._undo_refusal(session_id) is None
            emit(ev.ChangeSummary(files=files, diff=diff[:8000], truncated=len(diff) > 8000,
                                  can_undo=can_undo))
        except Exception:
            pass

    #: Undo's answer when it would take a commit off the branch that Glyph did not land here.
    #: Not "commits you made yourself": a sequential sub-agent's own commit trips it too.
    UNDO_FOREIGN_COMMITS = ("Undo would remove commits made after this task started that Glyph "
                            "did not land — nothing was changed.")
    #: Undo's answer when the checkpoint is no longer on the branch at all.
    UNDO_REWRITTEN = ("Undo would act on a branch that was reset or rewritten since this task "
                      "started — nothing was changed.")

    async def _undo_refusal(self, session_id: str) -> str | None:
        """Why Undo must not run for `session_id` now, or None when it may. Reads only.

        Undo is `reset --hard <checkpoint head>` on whatever branch is checked out. It may only
        rewind the branch the task ran on, and only over commits Glyph put there in this session —
        the ones a landing fast-forwarded in. Offered over anything else, it rewound the person's
        own commits, or moved another branch to this one's checkpoint (N3)."""
        cp = self._checkpoints.get(session_id)
        if not cp:
            return None
        work_dir, head = cp["work_dir"], cp["head"]
        _, ref, _ = await self._git(work_dir, "symbolic-ref", "-q", "HEAD")
        ref = ref.strip()
        if ref != cp.get("ref", ""):
            was = (cp.get("ref") or "a detached HEAD").removeprefix("refs/heads/")
            now = (ref or "a detached HEAD").removeprefix("refs/heads/")
            return (f"Undo would act on {now}, not {was} where the task ran — nothing was changed. "
                    f"Switch back to {was} to undo it.")
        rc, now_head, _ = await self._git(work_dir, "rev-parse", "HEAD")
        if rc != 0 or now_head.strip() == head:
            return None
        rc, _, _ = await self._git(work_dir, "merge-base", "--is-ancestor", head, "HEAD")
        if rc != 0:                        # the branch was reset or rewritten since the task began
            return self.UNDO_REWRITTEN
        _, between, _ = await self._git(work_dir, "rev-list", f"{head}..HEAD")
        mine = (getattr(self, "_landed_commits", None) or {}).get(session_id, set())
        if any(sha not in mine for sha in between.split()):
            return self.UNDO_FOREIGN_COMMITS
        return None

    async def undo_changes(self, session_id: str) -> dict:
        """Restore the work dir to the clean-start checkpoint: discard tracked changes + remove
        new untracked files (NOT ignored ones like node_modules). Only when the tree was clean,
        only on the branch the task ran on, and only over commits Glyph landed in this session
        (`_undo_refusal`) — otherwise it refuses and changes nothing."""
        cp = self._checkpoints.get(session_id)
        if not cp or not cp.get("clean"):
            return {"ok": False, "error": "Undo is only possible when the working directory was clean "
                                          "(everything committed) at task start."}
        work_dir, head = cp["work_dir"], cp["head"]
        # Under the checkout's lock, like every other writer of it, and only if it is free: an undo
        # clicked during a run is not queued to fire unseen when it ends, and never races a landing.
        _locks = getattr(self, "repo_locks", None)      # `Engine.__new__` harnesses may not have it
        lock = _locks.for_root(work_dir) if _locks is not None else None
        if lock is not None and not await lock.try_acquire():
            return {"ok": False, "busy": True, "error": GIT_BUSY}
        try:
            refusal = await self._undo_refusal(session_id)
            if refusal is not None:
                return {"ok": False, "error": refusal}
            rc1, _, e1 = await self._git(work_dir, "reset", "--hard", head)
            rc2, _, e2 = await self._git(work_dir, "clean", "-fd")  # -fd: no -x, so .gitignore survives
        finally:
            if lock is not None:
                lock.release()
        if rc1 != 0 or rc2 != 0:
            return {"ok": False, "error": (e1 or e2 or "git failed").strip()[:300]}
        self._checkpoints.pop(session_id, None)
        return {"ok": True}

    async def _pop_verify_stash(self, work_dir: str) -> None:
        """If the verifier left a `glyph-verify-before` stash (e.g. it errored before popping),
        restore it so the user's changes aren't stranded in the stash. Best-effort."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "git", "stash", "list", cwd=work_dir,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            async with asyncio.timeout(10):
                out, _ = await proc.communicate()
            for line in out.decode("utf-8", "replace").splitlines():
                if "glyph-verify-before" in line:
                    ref = line.split(":", 1)[0].strip()  # e.g. "stash@{0}"
                    pop = await asyncio.create_subprocess_exec(
                        "git", "stash", "pop", ref, cwd=work_dir,
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                    async with asyncio.timeout(15):
                        await pop.communicate()
                    break
        except Exception:
            pass

    async def _proposal_part(self, session: dict | None) -> str:
        """The repository this run's proposal belongs to, or "" when it has none.

        "" also covers a chat session, a project with one part, and a proposal written before
        `part` existed — all of which keep the run's boundary exactly as it was."""
        pid = (session or {}).get("proposal_id")
        if not pid:
            return ""
        try:
            from glyph.improve.dispatch import project_dir as _pdir
            from glyph.knowledge.improve import ProposalStore as _PS
            p = next((x for x in _PS(_pdir(session["project_id"])).load() if x.id == pid), None)
            return str(getattr(p, "part", "") or "")
        except Exception:
            return ""          # an unreadable ledger widens nothing; it just leaves the old boundary

    async def _learn_context_window(self, model: str, window: int) -> None:
        """Remember the TRUE context window a provider named when it rejected a prompt.

        A provider can report the architecture's ceiling (262k for a Qwen3 27B) for a model actually
        loaded with a fraction of it (38k) — so detection says there's room, compaction never fires,
        and the call dies. The rejection itself carries the real number, which beats anything we can
        probe: record it so the very next run compacts against the truth.

        Stored under `ctx_learned_<model>`: a ceiling learned from one load must be able to expire,
        so it retires when the running instance is seen to disagree."""
        if not model or window <= 0:
            return
        # Tolerate an Engine built without __init__ (tests do this) — losing the learned
        # window is recoverable; an AttributeError mid-run is not.
        if getattr(self, "_ctx_override", None) is None:
            self._ctx_override = {}
        self._ctx_override[model] = window
        learn = getattr(self, "context_learn", None)
        if learn is not None:
            try:
                await learn(model, window)
                return
            except Exception:
                pass
        try:
            await self.db.set_setting(f"ctx_learned_{_model_servers.plain(model)}", str(window))
        except Exception:
            pass

    async def _on_model_answered(self, model: str, prompt_tokens: int) -> int | None:
        """The model has just answered. Returns a corrected context window, or None.

        Two kinds of evidence arrive at this moment, and a learned ceiling is retired by either:

        * The provider is now RUNNING this model, so it can be asked what it is loaded with. Before
          the first call there is nothing to ask — only the model card, which states the
          architecture's ceiling and is the reason a ceiling gets learned in the first place. This
          is the only moment the question has an answer, and it is why a stale 8192 could otherwise
          survive a whole run against a 262144 load.
        * A prompt this size was ACCEPTED, so the window is at least that big. True, but it cannot
          be relied on alone: compaction keeps prompts under whatever window it was given, so a
          window that is too small suppresses its own disproof.

        Does nothing at all unless a learned ceiling is actually in force. `prompt_tokens` is 0 when
        the server reported no usage: the probe still runs, and no prompt is offered as evidence."""
        if not model or prompt_tokens < 0:
            return None
        recheck = getattr(self, "context_recheck", None)
        if recheck is not None:
            # Asked WITHOUT consulting `_ctx_override` first. That dict is written only by
            # `_learn_context_window` and is never seeded from the database, so after a restart it
            # is empty — while the ceiling that is actually sizing the run lives in the server's
            # settings-loaded state. Gating on the empty cache made this whole mechanism, written
            # for exactly the cold-start case, unreachable on every restart. The hook gates itself:
            # it returns None without probing when no ceiling is in force.
            corrected = await recheck(model, prompt_tokens)
            if corrected:
                (getattr(self, "_ctx_override", None) or {}).pop(model, None)
                self._remember_corrected_window(model, corrected)
            return corrected
        learned = (getattr(self, "_ctx_override", None) or {}).get(model) or 0
        if learned and prompt_tokens > learned:   # no server hook (embedded/test): the prompt alone
            self._ctx_override.pop(model, None)
            self._remember_corrected_window(model, prompt_tokens)
            try:
                await self.db.set_setting(f"ctx_learned_{_model_servers.plain(model)}", "0")
            except Exception:
                pass
            return prompt_tokens
        return None

    def _remember_corrected_window(self, model: str, window: int) -> None:
        if getattr(self, "_ctx_corrected", None) is None:
            self._ctx_corrected = {}
        key = self._window_key(model)
        self._ctx_corrected[key] = max(int(self._ctx_corrected.get(key) or 0), int(window))

    def _primary_server_id(self) -> str:
        try:
            return _model_servers.servers_from_settings(getattr(self, "_llm_settings", None) or {})[0].id
        except Exception:
            return _model_servers.PRIMARY_ID

    def _window_key(self, ref: str | None, server=None) -> str:
        """The key a run's window corrections are filed and read under — ONE key per model, however
        it is referred to. A model on the primary keeps its plain id (as it always was); a model on
        any other server is its qualified reference, `"<server id>::<model>"`. The judge's loop, a
        sub-agent's and `_limit_for` all go through here, so a correction one of them observes
        reaches the runs that start after it — a `"mac::qwen"` read against a `"qwen"` write never
        met. `server`: the server a client is known to be on, for an unqualified id."""
        if ref is not None and not isinstance(ref, str):
            return ref            # a test double's model: nothing to resolve, keep it as it came
        sid, model = _model_servers.split_ref(ref or "")
        if sid is None and server is not None:
            sid = getattr(server, "id", None)
        if sid is None and model:
            try:
                servers = _model_servers.servers_from_settings(getattr(self, "_llm_settings", None) or {})
                found, _, certain = _model_servers.resolve_now(model, servers)
                sid = found.id if certain else None
            except Exception:
                sid = None
        if sid and sid != self._primary_server_id():
            return f"{sid}{_model_servers.SEPARATOR}{model}"
        return model

    def _client_window_key(self, client, fallback: str | None = "") -> str:
        """`_window_key` for a client: its model on its server (the one it has SETTLED on — until a
        late-resolved client has, it is not known to be anywhere yet)."""
        model = getattr(client, "model", None) or _model_servers.plain(fallback or "")
        server = None if getattr(client, "_late_server", None) is not None else getattr(client, "server", None)
        return self._window_key(model, server)

    async def _window_for_client(self, client, main_model: str | None, limit: int) -> tuple[int, str]:
        """`(context_limit, key)` for a run on `client` started inside a run on `main_model`.

        `limit` was resolved for the MAIN model. A client that is not the main model's — a verifier,
        a second opinion or an execution model on another server, the person's 38k Qwen verifier on
        their Mac beside an 850k GLM — gets ITS OWN window, asked of its own server through the
        qualified reference. Bounded and never raising: a server that does not answer in time gets
        the smaller of the main window and the configured default. Asked once per run. `key` is what
        the run's loop must report corrections under (`model=`), so `_limit_for` finds them."""
        key = self._client_window_key(client, main_model)
        main_key = self._window_key(main_model or getattr(client, "model", "") or "")
        server = getattr(client, "server", None)
        if key == main_key or server is None:
            # The main model's own client (or one with no server to ask): the run's window.
            return self._limit_for(main_model or key, limit), key
        cache = getattr(self, "_foreign_windows", None)
        if cache is None:
            cache = self._foreign_windows = {}
        if key not in cache:
            ref = f"{server.id}{_model_servers.SEPARATOR}{_model_servers.plain(client.model)}"
            safe = min([n for n in (int(limit or 0), int(getattr(self, "context_limit", 0) or 0)) if n > 0]
                       or [0])
            window = 0
            resolver = getattr(self, "context_resolver", None)
            if resolver is not None:
                try:
                    async with asyncio.timeout(FOREIGN_WINDOW_TIMEOUT_S):
                        window = int(await resolver(ref) or 0)
                except Exception:          # TimeoutError included; a CancelledError still propagates
                    window = 0
            cache[key] = window if window > 0 else safe
        return self._limit_for(key, cache[key]), key

    def _limit_for(self, model: str, fallback: int) -> int:
        """The window to hand a run started LATER in this one.

        A run's `limit` is resolved once at the top and passed to every sub-agent, nudge run and
        the verifier. When the main loop discovers mid-run that the real window is bigger, that
        correction reached only its own local variable — so the delegated half of the task, which
        is where the file reading happens, went on running at a fraction of the window with nothing
        on screen to say so.

        A correction is valid only WITHIN the run that observed it. Kept across runs and max()-ed,
        it outlived the very thing that could overrule it: a user who then pins the real window in
        Settings would see the main loop obey the pin while every delegated call was still handed
        the old, larger number — prompts several times the real window, compaction effectively off,
        and no way back short of a restart. `fallback` is what the resolver decided this run; it
        wins whenever the two disagree in that direction, and `clear_corrected_windows` drops the
        rest at the start of each run. Keyed by `_window_key`, like the corrections."""
        corrected = int((getattr(self, "_ctx_corrected", None) or {}).get(self._window_key(model)) or 0)
        return max(int(fallback or 0), corrected)

    def clear_corrected_windows(self) -> None:
        """Forget mid-run corrections. Called at the start of every run: the resolver has just been
        asked afresh, so anything remembered from a previous run is at best redundant and at worst
        an override of a decision the user has since made. The windows asked of other servers for
        this run's judges and sub-agents go with them, for the same reason."""
        if getattr(self, "_ctx_corrected", None):
            self._ctx_corrected.clear()
        if getattr(self, "_foreign_windows", None):
            self._foreign_windows.clear()

    async def _persist_session_outcomes(self, session_id, transcript, emit=None) -> None:
        """Save what a special session PRODUCED: a finished charter, or a user-test's findings.

        Runs after every completed run, unconditionally — each helper decides for itself whether the
        session is its kind. It is deliberately not inside the reflection tail: that tail is gated on
        the self-improvement setting and on the run having called a tool, neither of which has anything
        to do with whether the user's charter gets saved. The turn that WRITES a charter is pure
        synthesis and calls no tools, so it failed that gate every time it mattered.

        Best-effort per hook, and narrated — a save the user can't see is one they'll redo by hand."""
        try:
            from glyph.steward.charter import maybe_save_charter
            if await maybe_save_charter(self.db, session_id, transcript) and emit:
                emit(ev.Notice(message="📜 Charter saved to the project"))
        except Exception as e:
            print(f"Glyph: charter save skipped: {e}")
        try:
            from glyph.improve.usertest import maybe_file_usertest_findings

            async def _check(project_id, proposals):
                # The judge's row lands in the user-test session itself, beside the run it judges.
                return await self.check_findings(project_id, proposals, session_id=session_id,
                                                 emit=emit)
            n = await maybe_file_usertest_findings(self.db, session_id, transcript, checker=_check)
            if n and emit:
                emit(ev.Notice(message=f"🧪 Filed {n} finding(s) from the user test"))
        except Exception as e:
            print(f"Glyph: user-test findings skipped: {e}")

    def _schedule_reflection(self, transcript, store, utility_llm, llm, session_id, project_id, default_tier="project", role="", work_dir=""):
        """Fire-and-forget post-task reflection. Runs AFTER the task is marked done so
        it never blocks the UI or the queue. Cheaper: only the system prompt + the most
        recent exchanges are sent (enough to distil a skill/fact).

        WHAT A CANCELLATION OF THIS TASK CAN INTERRUPT — the record behind
        `cancel_project_background`'s "actually impossible … not merely unlikely": `_reflect()` below
        is, in full, one call to `reflect_and_save` — cancelling the `asyncio.Task` and awaiting it
        (`cancel_project_background`) is what makes that claim true, not merely likely. `_reflect()`
        used to also refresh and commit the Codebase Atlas here (two further awaits reaching into the
        USER's own repository, both separately checked safe under cancellation); that code is deleted
        along with the rest of the atlas, so the claim now rests on `reflect_and_save` alone."""
        capped = transcript[:1] + transcript[-24:] if len(transcript) > 25 else transcript

        # If the independent verifier REJECTED the work and it was then fixed, point the
        # reflection at that lesson so the model stops repeating the mistake.
        rejected = any(m.get("role") == "user" and "Verification REJECTED" in str(m.get("content") or "")
                       for m in transcript)
        lesson_hint = ("IMPORTANT: Verification REJECTED the work partway through, and it was fixed "
                       "afterwards. Extract the key lesson — what went wrong, and how to avoid it "
                       "in future — and save it as a skill or a memory so the mistake isn't repeated.") if rejected else ""

        def bg_emit(event):
            data = event.model_dump()
            data["session_id"] = session_id
            self.broadcast(data)

        async def _reflect():
            from glyph.knowledge.curator import reflect_and_save
            reflect_llm = utility_llm or llm
            # Surface it: this is silent background GPU work, so tell the user it's the learner.
            bg_emit(ev.Notice(message="🧠 Learning from the task (background)…"))
            try:
                async with _offclock.bounded(_REFLECT_TIMEOUT):
                    await reflect_and_save(capped, reflect_llm, store, emit=bg_emit,
                                           default_tier=default_tier, lesson_hint=lesson_hint,
                                           role=role, work_dir=work_dir)
            except asyncio.TimeoutError:
                # The model is spiralling — abort instead of pegging the GPU forever. Reflection
                # is optional, so just drop it (do NOT retry: the same model would spiral again).
                bg_emit(ev.Notice(message="🧠 Reflection skipped (took too long)."))
                print("Glyph: reflection aborted after timeout")
            except Exception as exc:
                retried_ok = False
                if reflect_llm is not llm:  # utility model errored → one bounded retry on the main model
                    try:
                        async with _offclock.bounded(_REFLECT_TIMEOUT):
                            await reflect_and_save(capped, llm, store, emit=bg_emit,
                                                   default_tier=default_tier, lesson_hint=lesson_hint,
                                                   role=role, work_dir=work_dir)
                        retried_ok = True
                    except Exception as exc2:
                        exc = exc2
                if not retried_ok:
                    print(f"Glyph: reflection skipped ({type(exc).__name__}: {str(exc)[:120]})")

        task = asyncio.create_task(_reflect())
        self._bg_tasks.add(task)
        self._bg_task_owner[task] = (session_id, project_id)
        task.add_done_callback(self._bg_tasks.discard)
        task.add_done_callback(lambda t: self._bg_task_owner.pop(t, None))

    async def _emit_resting(self, session_id: str, emit, collected: list, budget: int, window: int,
                            model: str, saved: bool = False) -> None:
        """After a run, the meter's reading of what the NEXT run starts with — said as resting, so the
        bar never reads a finished run's live size as the session's size. The fixed part of the
        prompt (persona, memory, tools) is the last main reading's bill without its history row; the
        carried part is the snapshot's own estimate. Never raises."""
        # Only a snapshot THIS run saved is what the next run starts from. Without one (a small
        # window, a failed save, a path that saves none) any number here would be a finished run's
        # live size or an older snapshot's, said as resting — so nothing is said.
        if not saved:
            return
        try:
            main = [e for e in collected if getattr(e, "type", None) == "context_usage"
                    and not getattr(e, "delegation_id", None)]
            if not main:
                return
            last = main[-1]
            peak = max(int(getattr(e, "peak", 0) or 0) for e in main)
            fixed = sum(int(b.get("tokens") or 0) for b in (last.bill or []) if b.get("name") != "history")
            ctx = await self.db.get_session_context(session_id)
            if ctx is None:
                return
            used = round(_estimate_tokens(ctx["body"]["messages"]) * context_calibration(model)) + fixed
            emit(ev.ContextUsage(used=used, limit=window, bill=list(last.bill or []), budget=budget,
                                 window=window, peak=peak, resting=True))
        except Exception:
            traceback.print_exc()

    async def _save_carried(self, session_id: str, transcript: list[dict] | None, history_len: int,
                            events: list, budget: int, answered_user_id: str | None) -> bool:
        """Keep what the model last saw (agent/carried.py) so the next run starts from it.

        Only for a budget that carries transcripts at all; a small window keeps the prose history.
        Never raises: a run that cannot be saved still happened, and the next history falls back to
        its prose rows."""
        if not carries_transcript(budget) or not isinstance(transcript, list) or not transcript:
            return False
        try:
            from glyph.agent.carried import snapshot_after_run
            reply = next((getattr(e, "content", "") or "" for e in reversed(events or [])
                          if getattr(e, "type", None) == "assistant_message_complete"
                          and not getattr(e, "delegation_id", None)
                          and not getattr(e, "internal", False)), "")
            prior = await self.db.get_session_context(session_id)
            snap = snapshot_after_run(transcript, history_len, prior["body"] if prior else None, reply)
            covers = await self.db.next_seq(session_id) - 1
            await self.db.set_session_context(session_id, snap, answered_user_id=answered_user_id,
                                              covers_seq=covers)
            return True
        except Exception:
            traceback.print_exc()
            return False

    async def _build_history(self, session_id: str, utility_llm, limit: int, model: str = "", role: str = "",
                             large: bool = False, budget: int = 0, summary_llm=None) -> list[dict]:
        # A row compression folded into a summary is the person's to read, not the model's.
        prior = [m for m in await self.db.get_messages(session_id) if not m.get("folded")]
        # A budget that carries transcripts starts from what the model last saw (agent/carried.py):
        # the tool calls and results behind what was said, not the prose alone. With no snapshot yet
        # (an older session, the first run after this change) the prose path below is the history.
        if carries_transcript(budget):
            ctx = await self.db.get_session_context(session_id)
            if ctx is not None:
                from glyph.agent import carried
                body = ctx["body"]
                calib = context_calibration(model)
                if _estimate_tokens(body["messages"]) * calib >= carried.TRIGGER * budget:
                    # Sticky: the compacted list is written back, so the next run starts from it and
                    # the prompt only grows by appending until the next crossing.
                    target = int(carried.TARGET * budget / max(calib, 0.01))
                    events = await self.db.get_tool_events_by_ids(session_id, carried.result_ids(body))
                    summaries = {k: v.get("summary") or v["tool"] for k, v in events.items()}
                    changed = carried.trim_tool_bodies(body, summaries, target)
                    if _estimate_tokens(body["messages"]) >= target:
                        # Stage 2: pointers were not enough. The main model folds the oldest runs —
                        # the utility model's window may not hold them — beside a ledger from code.
                        ids = carried.folded_ids(body)
                        rows = await self.db.get_tool_events_by_ids(session_id, ids)
                        ledger = carried.ledger_lines(sorted(rows.values(), key=lambda r: r.get("seq") or 0))
                        folded = await carried.fold_oldest(body, summary_llm or utility_llm, ledger,
                                                           chunk_tokens=int(0.5 * budget))
                        changed = changed or folded is not body
                        body = folded
                    if changed:
                        await self.db.set_session_context(session_id, body,
                                                          answered_user_id=ctx["answered_user_id"],
                                                          covers_seq=ctx["covers_seq"])
                        self.broadcast({"type": "context_compressed", "session_id": session_id})
                return carried.history_from(body, prior, ctx["covers_seq"])
        # A sub-agent's output is persisted on THIS session so the user can see it, and excluded
        # from the rebuild so it never re-enters the orchestrator's prompt. Same split `thought`,
        # `note` and `learned` rows already live under — they are for rehydration, not for the model.
        convo = [m for m in prior
                 if m["role"] in ("user", "assistant") and not m.get("delegation_id")]
        used = round(_estimate_tokens([{"content": m["content"]} for m in convo])
                     * context_calibration(model))
        if needs_compression(used, limit) and not large:
            await compress_session(self.db, session_id, utility_llm, role=role)
            self.broadcast({"type": "context_compressed", "session_id": session_id})
            prior = [m for m in await self.db.get_messages(session_id) if not m.get("folded")]

        summaries = [m["content"] for m in prior if m["role"] == "summary"]
        rows = [m for m in prior if m["role"] in ("user", "assistant") and not m.get("delegation_id")]
        # The last user message is the current task — run_agent appends it itself,
        # so drop it here to avoid duplicating it in the prompt.
        if rows and rows[-1]["role"] == "user":
            rows = rows[:-1]
        if budget > 0 and not carries_transcript(budget):
            # A small window keeps prose, plus a log of what each reply rested on (agent/carried.py).
            from glyph.agent.carried import with_tool_logs
            convo = with_tool_logs(rows, await self.db.get_tool_events(session_id))
        else:
            convo = [{"role": m["role"], "content": m["content"]} for m in rows]
        history: list[dict] = []
        if summaries:
            history.append({"role": "system",
                            "content": "Summary of earlier conversation:\n" + "\n\n".join(summaries)})
        history += convo
        return history

    async def _maybe_autotitle(self, session_id: str, session: dict | None,
                               has_history: bool, first_text: str, utility_llm=None) -> None:
        if has_history or not session:
            return
        title = (session.get("title") or "").strip()
        # only rename auto-generated titles, never user-named or cron ("⏰") ones
        if title not in ("", "New session", "New chat") and not re.fullmatch(r"(?:Session|Chat) \d+", title):
            return
        # Derive the title from the question itself — no extra (slow, token-heavy) LLM call.
        new_title = " ".join(first_text.split())[:48] or title
        await self.db.set_session_title(session_id, new_title)
        self.broadcast({"type": "session_renamed", "session_id": session_id,
                        "title": new_title})

    async def _persist(self, session_id: str, events: list, start_args: dict | None = None,
                       streams: dict | None = None) -> None:
        """Persist the run's full timeline (not just the final messages) so reopening the
        session rehydrates the rich view: pre-tool thoughts, reasoning, tool calls with their
        results, notices, and screenshots — in the exact order they happened (via `seq`).

        `start_args` carries the arguments of steps whose start was in an EARLIER batch than their
        result; a caller that flushes more than once passes the same dict every time. `streams`
        (`{"draft": {}, "reasoning": {}}`) carries the same way what each delegation has streamed
        and not yet written: a flush is scheduled when ONE sub-agent ends, and takes whatever has
        been collected — which can stop halfway through a sibling's thinking. Kept local to one
        call, that first half was dropped and the row said "about b" for "thinking about b".

        Only a DELEGATION's stream is carried, and only until that delegation ends. The
        orchestrator's own (key None) is dropped at the end of every batch, as it always was: it
        is never mid-stream at a flush, and what it does hold then is a stream that ended in no
        message — the task splitter's, between two leaves — which, carried, was saved hours later
        as the reasoning of the next phase report. Reasoning is saved with the message it
        produced, or not at all."""
        from glyph.persistence.screenshots import save_screenshot
        args_by_id = start_args if start_args is not None else {}
        args_by_id.update({e.id: e.args_raw for e in events if getattr(e, "type", None) == "tool_call_start"})
        seq = await self.db.next_seq(session_id)
        # Keyed by delegation (None = the orchestrator): several read-only sub-agents of one turn
        # stream AT ONCE, so their tokens interleave in this one list. A single buffer glued two
        # sub-agents' thinking into one row, under whichever of them called a tool first.
        streams = streams if streams is not None else {}
        draft: dict = streams.setdefault("draft", {})         # chatter before a tool call → a "thought" row
        reasoning: dict = streams.setdefault("reasoning", {})  # chain-of-thought for the current turn
        # A screenshot waiting for its tool_call_result. One slot is enough even with concurrent
        # sub-agents: the loop emits a Screenshot and its result back to back, with no await
        # between, so no other branch's event can land in the middle.
        pending_shot: str | None = None

        def _is_tool_json(t: str) -> bool:
            t = t.strip()
            return (t.startswith("{") or t.startswith("```")) and '"name"' in t

        def _at(event, back: int | None = None) -> str | None:
            """The stamp `emit` took when the event happened, or None to keep the column default.

            `back` winds it back by that many milliseconds — for a tool RESULT, whose own time is
            when it returned, so the row can say when the step began."""
            when = getattr(event, "at", None)
            if not isinstance(when, (int, float)):
                return None
            if isinstance(back, (int, float)) and back > 0:
                when -= back / 1000.0
            return stamp_time(when)

        for e in events:
            t = getattr(e, "type", None)
            who = getattr(e, "delegation_id", None)
            if t == "assistant_token":
                draft[who] = draft.get(who, "") + e.delta
            elif t == "reasoning_token":
                reasoning[who] = reasoning.get(who, "") + e.delta
            elif t == "tool_call_start":
                thought = draft.pop(who, "").strip()
                if thought and not _is_tool_json(thought):
                    # Marked with the delegation the SAME event carries. Without it, a sub-agent's
                    # thinking reads as the orchestrator's: one real session held 2,582 thought
                    # rows, all unmarked, against 144 marked messages — and once the sub-agent's
                    # steps moved behind its own thread, those thoughts were the whole flood that
                    # was left in the conversation.
                    # Dated by the tool call that FLUSHED it, which is when the thinking ended.
                    await self.db.add_message(uuid.uuid4().hex, session_id, "thought", thought,
                                              seq=seq, at=_at(e),
                                              delegation_id=getattr(e, "delegation_id", None))
                    seq += 1
            elif t == "screenshot":
                pending_shot = e.b64
            elif t == "tool_call_result":
                has_shot = pending_shot is not None and save_screenshot(session_id, e.id, pending_shot)
                pending_shot = None
                await self.db.add_tool_event(
                    e.id, session_id, e.tool, args_by_id.pop(e.id, ""),
                    json.dumps(e.result), e.ok,
                    delegation_id=getattr(e, "delegation_id", None),
                    summary=getattr(e, "summary", None), ms=getattr(e, "ms", None),
                    # A step is dated when it STARTED. The result event carries the moment it came
                    # back, so a command that ran for three minutes would otherwise show a clock
                    # three minutes after it began — and started_at is what the row renders.
                    seq=seq, has_screenshot=has_shot,
                    has_video=bool(getattr(e, "has_video", False)),
                    at=_at(e, back=getattr(e, "ms", None)), finished=_at(e))
                seq += 1
            elif t == "assistant_message_complete":
                _why = reasoning.pop(who, "")
                await self.db.add_message(uuid.uuid4().hex, session_id, "assistant", e.content,
                                          reasoning=(_why or getattr(e, "reasoning", "")) or None,
                                          seq=seq, at=_at(e),
                                          delegation_id=who)
                seq += 1
                draft.pop(who, None)
            elif t == "notice":
                # A notice raised inside a sub-agent is that sub-agent's, like its steps.
                await self.db.add_message(uuid.uuid4().hex, session_id, "note", e.message, seq=seq,
                                          at=_at(e),
                                          delegation_id=getattr(e, "delegation_id", None))
                seq += 1
            elif t == "run_error" and not who:
                # The run's own failure, in the session's own record. It was broadcast and nothing
                # else — so once the socket was gone a session that never reached its model read as
                # one that finished and said nothing. A UI-only role like `note`: history is rebuilt
                # from user/assistant rows alone, so it is never fed back to the model. A
                # sub-agent's failure is its delegation row's, and stays there.
                await self.db.add_message(uuid.uuid4().hex, session_id, "error", e.message,
                                          seq=seq, at=_at(e))
                seq += 1
            elif t == "left_running":
                # The card, under the id its answer will look it up by. A UI-only role: history
                # is rebuilt from user/assistant rows alone.
                await self.db.add_message(e.id, session_id, "left_running",
                                          json.dumps({"run": e.run, "processes": e.processes,
                                                      "state": "open"}),
                                          seq=seq, at=_at(e))
                seq += 1
            elif t == "behaviour_spoke":
                # Which rule spoke, and what it cost — kept so a reopened session can still say so.
                # A UI-only role like `note`: history is rebuilt from user/assistant rows alone, so
                # this never re-enters the prompt it was describing.
                await self.db.add_message(uuid.uuid4().hex, session_id, "behaviour",
                                          json.dumps({"name": e.name, "tokens": e.tokens}),
                                          seq=seq, at=_at(e),
                                          delegation_id=getattr(e, "delegation_id", None))
                seq += 1
            elif t == "lead_note":
                # Its own role, and persisted like any other message: without this the commentary
                # lived only in the open socket, so a refresh or a night away left nothing to read —
                # and the commentary IS what a long run is meant to produce.
                if (getattr(e, "comment", "") or "").strip():
                    await self.db.add_message(uuid.uuid4().hex, session_id, "lead",
                                              e.comment, seq=seq, at=_at(e))
                    seq += 1
            elif t == "knowledge_used":
                parts = ([", ".join(e.skills)] if e.skills else []) + \
                        ([f"{e.memory} remembered facts"] if e.memory else [])
                if parts:
                    await self.db.add_message(uuid.uuid4().hex, session_id, "learned",
                                              "Used: " + " · ".join(parts), seq=seq)
                    seq += 1
            elif t == "knowledge_learned":
                items = [*e.skills, *e.memory]
                if items:
                    await self.db.add_message(uuid.uuid4().hex, session_id, "learned",
                                              "Learned: " + "; ".join(items), seq=seq)
                    seq += 1
            elif t == "delegation_complete":
                # That delegation's stream is over: anything it streamed and never said (a
                # researcher's final answer is its finding, not a message) is not held for the run.
                draft.pop(e.id, None)
                reasoning.pop(e.id, None)
        # The orchestrator's stream ends with the batch (see the docstring).
        draft.pop(None, None)
        reasoning.pop(None, None)
