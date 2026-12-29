"""Structured events emitted by the agent loop.

These are the contract between backend and frontend: the server serialises them
to JSON and pushes them over the WebSocket; the activity rail and conversation
pane consume them. Mirror any change here in frontend/src/lib/events.ts.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel


class RunStarted(BaseModel):
    type: Literal["run_started"] = "run_started"
    task: str
    model: str = ""
    delegation_id: str | None = None  # set by the emit wrapper for sub-agent runs (so the UI can tell them apart)


class AssistantToken(BaseModel):
    type: Literal["assistant_token"] = "assistant_token"
    delta: str
    # Who produced this. None = the main run; a delegation id = one sub-agent's work. The engine
    # stamps it automatically on any event that carries the field (see the emit wrapper in
    # engine.py), so the UI can separate the thread you are talking to from the work underneath it.
    # Without it, 2,582 thoughts from 95 sub-agents arrived as one undifferentiated voice.
    delegation_id: str | None = None


class ReasoningToken(BaseModel):
    """Chain-of-thought from a reasoning model — shown separately from the answer."""
    type: Literal["reasoning_token"] = "reasoning_token"
    delta: str
    delegation_id: str | None = None


class AssistantMessageComplete(BaseModel):
    type: Literal["assistant_message_complete"] = "assistant_message_complete"
    content: str
    reasoning: str = ""  # full chain-of-thought for this turn (reasoning models)
    internal: bool = False  # control-signal message (e.g. the STUCK sentinel) — captured for the
                            # caller/executor but NOT rendered raw in the UI; a clean Notice is shown
    delegation_id: str | None = None
    # When it HAPPENED. A whole run is persisted in ONE loop after it ends, so
    # without this every row of a run carried the same instant — 7,063 actions
    # across 63 times on one real session — and a thread cannot answer the one
    # question it is for.
    at: float | None = None


class ToolCallDelta(BaseModel):
    """Incremental arguments streamed by the LLM while composing a tool call (e.g. Slipstream
    streaming a `files` write/edit/append call before `tool_call_start` fires).
    Live-only: NOT persisted — once the turn completes, `tool_call_start` + `tool_call_result`
    replace it."""
    type: Literal["tool_call_delta"] = "tool_call_delta"
    index: int = 0
    id: str = ""
    tool: str = ""
    args_delta: str = ""
    reset: bool = False
    delegation_id: str | None = None  # set by the emit wrapper for sub-agent runs


class ToolCallStart(BaseModel):
    type: Literal["tool_call_start"] = "tool_call_start"
    id: str
    tool: str
    args_raw: str
    delegation_id: str | None = None
    # When it HAPPENED. A whole run is persisted in ONE loop after it ends, so
    # without this every row of a run carried the same instant — 7,063 actions
    # across 63 times on one real session — and a thread cannot answer the one
    # question it is for.
    at: float | None = None


class ToolCallResult(BaseModel):
    type: Literal["tool_call_result"] = "tool_call_result"
    id: str
    tool: str
    ok: bool
    summary: str
    result: dict
    ms: int = 0
    delegation_id: str | None = None
    # The step took a screenshot. The image goes out as its own event and is saved under this id,
    # so an opened action can show what the page looked like — the event is how a live row knows.
    has_screenshot: bool = False
    # The step made a video and kept the conversation's copy of it (plugins/video/tool.py), so the
    # row can show a player — read here because the result itself never carries it (the model reads
    # the result).
    has_video: bool = False
    # When it HAPPENED. A whole run is persisted in ONE loop after it ends, so
    # without this every row of a run carried the same instant — 7,063 actions
    # across 63 times on one real session — and a thread cannot answer the one
    # question it is for.
    at: float | None = None


class ToolCallProgress(BaseModel):
    """How far a running tool call has got ("step 12/40"). Keyed on the call's id so the UI updates
    that call's row in place. Not persisted: it describes a call in flight, and its result replaces it."""
    type: Literal["tool_call_progress"] = "tool_call_progress"
    id: str
    tool: str
    text: str
    delegation_id: str | None = None  # set by the emit wrapper for sub-agent runs
    # The call has not begun: it waits (a background delegate behind a writer, or for a slot). The
    # row is not drawn as running work while this holds; the call's result replaces it.
    waiting: bool = False


class KnowledgeUsed(BaseModel):
    """Which learned skills/memory are in context for this run (injected at start)."""
    type: Literal["knowledge_used"] = "knowledge_used"
    skills: list[str]
    memory: int = 0
    # When it HAPPENED. A whole run is persisted in ONE loop after it ends, so
    # without this every row of a run carried the same instant — 7,063 actions
    # across 63 times on one real session — and a thread cannot answer the one
    # question it is for.
    at: float | None = None


class KnowledgeLearned(BaseModel):
    type: Literal["knowledge_learned"] = "knowledge_learned"
    skills: list[str]
    memory: list[str]
    # When it HAPPENED. A whole run is persisted in ONE loop after it ends, so
    # without this every row of a run carried the same instant — 7,063 actions
    # across 63 times on one real session — and a thread cannot answer the one
    # question it is for.
    at: float | None = None


class ContextUsage(BaseModel):
    type: Literal["context_usage"] = "context_usage"
    used: int
    limit: int
    label: str = ""  # what this window IS right now (e.g. "Research 3/5", "Syntese") — deep research
    # What the prompt is made of: [{"name", "tokens"}] per named contributor, per exposed tool
    # schema ("tools:<name>"), then "history" (see agent/manifest.py). Empty where no run built it.
    bill: list[dict] = []
    # Whose window this is: None = the main run's; a delegation id = one sub-agent's (stamped by
    # the engine's emit, like every sub-agent event). Several sub-agents run at once now, and an
    # unmarked reading from one of them read as the main run's context on every client.
    delegation_id: str | None = None
    # What the bar is measured against (agent/context_budget.py). `limit` stays the window for
    # older clients; `budget` is the share of it the gates use (0: none known), `window` the same
    # number as `limit`, said by name. `peak`: this run's largest prompt so far. `resting`: the
    # reading taken after a run — what the next run starts with — not a live one.
    budget: int = 0
    window: int = 0
    peak: int = 0
    resting: bool = False


class ApprovalRequested(BaseModel):
    type: Literal["approval_requested"] = "approval_requested"
    id: str
    command: str


class AppAccessRequested(BaseModel):
    """Computer use: the first time a run wants to operate an app in this conversation, the person
    is asked — a real prompt, answered Allow / Don't allow through /api/approvals/{id}. The grant
    is keyed on the bundle id the driver reported (`bundle_id`), never on the name the model used."""
    type: Literal["app_access_requested"] = "app_access_requested"
    id: str
    app: str
    bundle_id: str
    question: str


class ComputerStatus(BaseModel):
    """Computer use: which app this conversation is operating right now ("" = none). Live-only: it
    is NOT persisted (`Engine._persist` has no case for it) — a status line is true only while the
    driver session it describes is live, so a reopened session must never replay an old one. A
    refresh reads the current state from GET /api/computer/status instead."""
    type: Literal["computer_status"] = "computer_status"
    app: str = ""


class PasswordRequested(BaseModel):
    """A command needs the sudo password. The UI shows a masked field; the typed password goes
    straight to the resolve endpoint and is NEVER carried in any event/log/DB."""
    type: Literal["password_requested"] = "password_requested"
    id: str
    prompt: str = "sudo password required"


class ClarifyRequested(BaseModel):
    type: Literal["clarify_requested"] = "clarify_requested"
    id: str
    question: str
    options: list[str] = []
    multi: bool = False  # the user may select MULTIPLE of the options
    area: str = ""                 # ask_area / ask_user: the project topic this card settles
    intro: str = ""
    questions: list[dict] = []     # ask_area / ask_user: [{question, options, recommended, multi}]
    can_skip: bool = False         # ask_user: show "Enough questions — make the plan" button


class RunFinished(BaseModel):
    type: Literal["run_finished"] = "run_finished"
    delegation_id: str | None = None  # set by the emit wrapper for sub-agent runs


class PromptWithdrawn(BaseModel):
    """A question that was put to the person is no longer wanted — whoever asked it has gone.

    A prompt card is drawn from the request event and removed only when it is answered or the
    session changes, so a question whose asker died stayed on screen for ever, indistinguishable
    from a live one. This is how it says it is gone."""
    type: Literal["prompt_withdrawn"] = "prompt_withdrawn"
    id: str
    delegation_id: str | None = None


class LeadNote(BaseModel):
    """The coordinator's own word on what just happened (the class kept its old name so sessions
    written by the project lead render the same). Its own type, not a Notice: a Notice is the
    machine telling you what it did, and this is somebody telling you what they make of it."""
    type: Literal["lead_note"] = "lead_note"
    comment: str
    outcome: str = ""                     # done | blocked | split | rescued
    task: str = ""
    halt: bool = False
    delegation_id: str | None = None
    # When it HAPPENED. A whole run is persisted in ONE loop after it ends, so
    # without this every row of a run carried the same instant — 7,063 actions
    # across 63 times on one real session — and a thread cannot answer the one
    # question it is for.
    at: float | None = None


class Notice(BaseModel):
    """A non-fatal heads-up shown inline (e.g. vision dropped due to small context)."""
    type: Literal["notice"] = "notice"
    message: str
    delegation_id: str | None = None
    # When it HAPPENED. A whole run is persisted in ONE loop after it ends, so
    # without this every row of a run carried the same instant — 7,063 actions
    # across 63 times on one real session — and a thread cannot answer the one
    # question it is for.
    at: float | None = None


class LeftRunning(BaseModel):
    """Programs this run started that are still running after it (glyph.leftovers): shown as a
    card that asks the person whether to stop them. `id` is the message id it is persisted under,
    so the card's answer finds its row."""
    type: Literal["left_running"] = "left_running"
    id: str
    run: str
    processes: list[dict]
    at: float | None = None


class BehaviourSpoke(BaseModel):
    """A catalogued behaviour (behaviours.py) acted in this run: `tokens` is what it added to the
    prompt (0 for a notice to the person). Persisted as a UI-only `behaviour` row — never context."""
    type: Literal["behaviour_spoke"] = "behaviour_spoke"
    name: str
    tokens: int
    delegation_id: str | None = None
    at: float | None = None


class VerificationReport(BaseModel):
    """The independent verifier's verdict + report (before/after findings, side-effects),
    surfaced to the user as a report card. images: optional [{label, before, after}] paths."""
    type: Literal["verification_report"] = "verification_report"
    ok: bool
    report: str
    #: The verifier ended WITHOUT a verdict (stopped, outgrew its window, crashed): not approved, and
    #: not a rejection either — the work was not judged.
    incomplete: bool = False
    images: list = []


class TokenUsage(BaseModel):
    """Tokens processed by one model call (prompt + completion), for the session meter. Real
    counts when the server reports them, else an estimate (~4 chars/token)."""
    type: Literal["token_usage"] = "token_usage"
    prompt: int = 0
    completion: int = 0
    delegation_id: str | None = None   # whose call: None = the main run's (stamped by emit)


class Screenshot(BaseModel):
    """A browser screenshot surfaced to the USER (so they can see what the agent/verifier saw).
    The base64 PNG goes over the websocket to the UI only — it is NOT added to the model context
    here (the vision path handles that separately) and is not persisted."""
    type: Literal["screenshot"] = "screenshot"
    b64: str
    caption: str = ""


class ChangeSummary(BaseModel):
    """What a task changed in the working dir (git), shown as a reviewable diff card.
    can_undo: a clean-start checkpoint exists so the change can be reverted in one click."""
    type: Literal["change_summary"] = "change_summary"
    files: list = []
    diff: str = ""
    truncated: bool = False
    can_undo: bool = False


class VerifyEscalation(BaseModel):
    """The verifier could not approve after the fix-loop cap — ask the user to overrule
    ('Approve anyway') or stop. Resolved over the approval mechanism by `id`."""
    type: Literal["verify_escalation"] = "verify_escalation"
    id: str
    feedback: str
    #: Asked because verification could not complete, not because it rejected the work.
    incomplete: bool = False


class RunError(BaseModel):
    type: Literal["run_error"] = "run_error"
    message: str
    delegation_id: str | None = None  # stamped by emit for sub-agent runs


class DelegationStarted(BaseModel):
    type: Literal["delegation_started"] = "delegation_started"
    id: str
    employee: str = ""
    role: str = ""
    task: str = ""
    parent_delegation_id: str | None = None
    # The plan task this sub-agent works on — its worker, or its verification — or "" for one the
    # conversation delegated. A task used to guess its sub-agent as "whatever is running", which
    # picked up the verifier and unrelated chat sub-agents and showed their steps as the task's own.
    node_id: str = ""
    # What kind of sub-agent this is, for a client to label it: a delegate's playbook ("research",
    # "review", "implement", "design"; "" for a plain one), "verify" for the verifier, and
    # "second-opinion" for the second opinion. `employee`/`role` are from the per-employee personas
    # playbooks replaced, and are always empty.
    playbook: str = ""
    # The branch this sub-agent works on (`glyph/sub/<id>`) when it is one of several writers run
    # at once in their own worktrees (plan C2); None for one that works in the checkout itself.
    branch: str | None = None
    # A second opinion: which answer it checks (second_opinion.answer_digest of the exact text it
    # was handed), so a client puts it on that answer by identity, never by position. "" otherwise.
    answer_digest: str = ""
    # The `delegate` call that started it ("" for a sub-agent nothing called — a plan task, the
    # verifier, a second opinion), so a client shows the call and its sub-agent as one line.
    call_id: str = ""


class DelegationComplete(BaseModel):
    type: Literal["delegation_complete"] = "delegation_complete"
    id: str
    ok: bool = True
    # done | error | stopped. `ok` is a two-way answer to a three-way question: a run the user
    # stopped, or one that hit its context budget, neither finished nor failed — and the line in
    # the conversation is now the only thing on screen saying which it was.
    status: str = ""
    result: str = ""
    # A second opinion's outcome (second_opinion.review_outcome): what the conversation shows on the
    # report the review checked. None for every other sub-agent.
    review: dict | None = None


class DelegationLanding(BaseModel):
    """A plan leaf on a branch of its own has FINISHED and waits its turn to land (parallel C3):
    not running any more, not done either — its outcome is its landing, and the verdict after it.
    `result` is what it reported. A `delegation_complete` follows once it has landed or not."""
    type: Literal["delegation_landing"] = "delegation_landing"
    id: str
    result: str = ""


class BlueprintUpdated(BaseModel):
    """Emitted when a task node is written, status-changed, or decomposed."""
    type: Literal["blueprint_updated"] = "blueprint_updated"


class ScopeUpdated(BaseModel):
    """Emitted when a scope dimension is set or skipped."""
    type: Literal["scope_updated"] = "scope_updated"


class SpecUpdated(BaseModel):
    """Emitted when the living Project Spec is created, updated, or confirmed."""
    type: Literal["spec_updated"] = "spec_updated"


class BlockedTask(BaseModel):
    """A plan task that cannot proceed and requires user intervention (retry/decompose/skip/fix)."""
    type: Literal["blocked_task"] = "blocked_task"
    id: str
    task_id: str
    title: str = ""
    feedback: str = ""


class BranchConflict(BaseModel):
    """A writing sub-agent's branch did not land: it conflicts with work that landed before it.
    The branch is kept; the card asks what to do with it (keep / try again / discard). Not awaited —
    the run carries on, and the model already has the line saying where the work is."""
    type: Literal["branch_conflict"] = "branch_conflict"
    id: str
    delegation_id: str
    task: str = ""
    branch: str
    files: list[str] = []
    #: conflict | untracked | symlink | dirty | busy | detached | inprogress | moved | switched |
    #: merge | submodule | hidden | git | interrupted | unfinished (worktrees.Blocked). For
    #: "interrupted" and "unfinished" the checkout holds part of a landing; Glyph never repairs it.
    kind: str = "conflict"
    #: why it did not land, worded for the person ("it conflicts with earlier work in a.txt")
    reason: str = ""
    #: the checkout's branch it was to land on — a Retry lands there or not at all ("" = unknown)
    onto: str = ""
    #: for a landing that did not finish: the exact commands to settle it by hand, which Glyph
    #: never runs ("#"-lines say what the next ones do)
    commands: list[str] = []


class SessionNeedsYou(BaseModel):
    """How many prompts wait on the person in a session (clarify, approval, password, blocked task,
    verify escalation, branch conflict), sent whenever that number changes. With several projects
    running, it is how a session that is not on screen says it waits for you. Broadcast by the
    server (`_announce_needs_you`), not emitted by a run; not itself a prompt."""
    type: Literal["session_needs_you"] = "session_needs_you"
    session_id: str
    #: the session's project, so a screen showing another project can count it on that project
    project_id: str = ""
    count: int


class LoopProgress(BaseModel):
    """Emitted on each unproductive-turn count change (count=0 on reset/at start, climbing toward limit=LOOP_STOP)."""
    type: Literal["loop_progress"] = "loop_progress"
    count: int
    limit: int


class ActivityPhase(BaseModel):
    """Signals the current plan action phase (decompose/execute/verify/escalate).
    Emitted at the start of each phase so the UI can show a live cockpit view."""
    type: Literal["activity_phase"] = "activity_phase"
    phase: str   # "decompose" | "execute" | "verify" | "escalate"
    title: str   # the task node title
    model: str   # the model being used for this phase
    node_id: str
    #: Parallel C3: the titles of the OTHER leaves running at the same time as `title` (a wave).
    #: Empty for a leaf that runs alone, which is every leaf outside a wave.
    running: list[str] = []
