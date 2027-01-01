"""Thin SQLite persistence (aiosqlite).

Stores sessions, messages and tool events. The tool_events table doubles as a
replayable audit trail — the foundation of the "visibility = safety net" stance.
"""
from __future__ import annotations

from glyph.config import SPLIT_SENTINEL as _SPLIT_SENTINEL

import json
import os
import uuid

import aiosqlite

from glyph import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT DEFAULT '',
    manager_id TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    title TEXT,
    status TEXT DEFAULT 'idle',
    pinned INTEGER DEFAULT 0,
    category TEXT,
    employee_id TEXT,
    kind TEXT DEFAULT 'normal',
    parent_session_id TEXT,
    brief TEXT DEFAULT '',
    working_dir TEXT DEFAULT '',
    github_issue INTEGER,
    github_action TEXT,
    github_pr_number INTEGER,
    github_pr_url TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    role TEXT NOT NULL,
    content TEXT,
    tool_call_id TEXT,
    tool_name TEXT,
    reasoning TEXT,
    seq INTEGER,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS tool_events (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    message_id TEXT,
    tool TEXT NOT NULL,
    args_json TEXT,
    result_json TEXT,
    ok INTEGER,
    summary TEXT,
    ms INTEGER,
    seq INTEGER,
    has_screenshot INTEGER DEFAULT 0,
    has_video INTEGER DEFAULT 0,
    started_at TEXT DEFAULT (datetime('now')),
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS crons (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    task_text TEXT NOT NULL,
    interval_seconds INTEGER NOT NULL,
    enabled INTEGER DEFAULT 1,
    next_run REAL,
    last_run REAL,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS project_vars (
    project_id TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT,
    secret INTEGER DEFAULT 0,
    PRIMARY KEY (project_id, key)
);
CREATE TABLE IF NOT EXISTS feature_toggle (
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (project_id, kind, name)
);
-- What the person said to a run while it worked, until a turn answered it or it became a queued
-- request (agent/interject.py, Engine.settle_interjections). Left behind by a process that died,
-- it is queued at the next start.
CREATE TABLE IF NOT EXISTS interjection (
    id         TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    text       TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS queue_item (
    session_id    TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL,
    think         INTEGER DEFAULT 1,
    deep_research INTEGER DEFAULT 0,
    depth         TEXT DEFAULT 'grundig',
    position      INTEGER NOT NULL,
    employee_id   TEXT,
    area_id       TEXT,
    verify        INTEGER DEFAULT 1,
    run_mode      TEXT DEFAULT 'normal',
    attachments   TEXT,
    created_at    TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS area (
    id           TEXT PRIMARY KEY,
    project_id   TEXT NOT NULL,
    employee_id  TEXT,
    name         TEXT NOT NULL,
    goals        TEXT DEFAULT '',
    charter_path TEXT DEFAULT '',
    status       TEXT DEFAULT 'idle',
    autonomous      INTEGER DEFAULT 0,
    interval_seconds INTEGER DEFAULT 3600,
    next_run        REAL,
    daily_cap       INTEGER DEFAULT 24,
    runs_today      INTEGER DEFAULT 0,
    runs_date       TEXT DEFAULT '',
    created_at   TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS area_log (
    id         TEXT PRIMARY KEY,
    area_id    TEXT NOT NULL,
    session_id TEXT,
    summary    TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS delegation (
    id                   TEXT PRIMARY KEY,
    session_id           TEXT NOT NULL,
    employee_id          TEXT,
    parent_delegation_id TEXT,
    task                 TEXT NOT NULL,
    status               TEXT DEFAULT 'running',
    result               TEXT DEFAULT '',
    created_at           TEXT DEFAULT (datetime('now')),
    finished_at          TEXT,
    seq                  INTEGER,
    title                TEXT DEFAULT '',
    node_id              TEXT DEFAULT '',
    part                 TEXT DEFAULT '',
    branch               TEXT DEFAULT '',
    playbook             TEXT DEFAULT '',
    review_json          TEXT DEFAULT '',
    call_id              TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS notification (
    id         TEXT PRIMARY KEY,
    project_id TEXT,
    kind       TEXT NOT NULL,
    title      TEXT NOT NULL,
    body       TEXT DEFAULT '',
    session_id TEXT,
    area_id    TEXT,
    source     TEXT DEFAULT '',
    read       INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS process (
    id          TEXT PRIMARY KEY,
    project_id  TEXT,
    session_id  TEXT,
    command     TEXT NOT NULL,
    cwd         TEXT,
    pid         INTEGER,
    status      TEXT DEFAULT 'running',
    exit_code   INTEGER,
    log_path    TEXT,
    kind        TEXT DEFAULT 'local',
    service     TEXT DEFAULT '',
    started_at  TEXT DEFAULT (datetime('now')),
    ended_at    TEXT
);
CREATE TABLE IF NOT EXISTS session_token (
    token      TEXT PRIMARY KEY,
    username   TEXT,
    exp        INTEGER,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS ctx_calib (
    model  TEXT PRIMARY KEY,
    factor REAL NOT NULL
);
-- Calibration learned from a server's own prompt_tokens. `ctx_calib` above is kept only because older
-- checkouts still write it; every factor in it was learned from Glyph's char/4 fallback.
CREATE TABLE IF NOT EXISTS ctx_calib_measured (
    model  TEXT PRIMARY KEY,
    factor REAL NOT NULL
);
-- One row per MODEL call. Not per tool call: the turn where the model finally answers makes no tool
-- call at all, and that is the largest prompt and the one that dies. Everything here is emitted
-- today as a ContextUsage/TokenUsage event and then thrown away, which is why "what window did that
-- leaf have?" was unanswerable after the fact.
-- wait_ms and gen_ms are separate because every LLM call is serialised behind one process-wide
-- lock: a single duration would mostly measure queueing, and "this model slows down on long
-- prompts" would be indistinguishable from "something else was running".
CREATE TABLE IF NOT EXISTS turn_metric (
    id               TEXT PRIMARY KEY,
    session_id       TEXT NOT NULL,
    delegation_id    TEXT,          -- which sub-task; NULL = the main run
    model            TEXT,
    context_limit    INTEGER,       -- the window in force for this call
    estimate         INTEGER,       -- what Glyph believed, calibrated
    calib            REAL,          -- the factor it believed it with
    prompt_tokens    INTEGER,       -- what the server said. estimate vs this is the meter's error
    completion_tokens INTEGER,      -- gen_ms without this cannot separate a long answer from a long prompt
    wait_ms          INTEGER,
    gen_ms           INTEGER,
    created_at       TEXT DEFAULT (datetime('now')),
    bill             TEXT,          -- JSON [{name, tokens}]: what the prompt was made of (agent/manifest.py)
    ttft_ms          INTEGER        -- slot owned → first streamed token: gen_ms minus this is WRITING
);
CREATE INDEX IF NOT EXISTS idx_turn_metric_session ON turn_metric(session_id, id);
-- What the model last saw in a session: the messages after the system prompt, as the loop held them
-- when the last run ended (agent/carried.py). The next run's history starts from it, so it sees the
-- tool calls and results behind what was said, not only the prose. One row per session, replaced.
-- `answered_user_id`: the user row that run answered; `covers_seq`: the session's last timeline
-- position when it was written — together they say which prose rows it already holds.
CREATE TABLE IF NOT EXISTS session_context (
    session_id       TEXT PRIMARY KEY,
    body             TEXT NOT NULL,
    answered_user_id TEXT,
    covers_seq       INTEGER DEFAULT 0,
    updated_at       TEXT DEFAULT (datetime('now'))
);
-- What Glyph asked a PERSON, and what came of it. A run asked for one password three times
-- while the user was away (2026-09-20); the question "why three?" could only be answered
-- because that run happened to still be blocked and the live server could be asked. Prompts
-- were persisted nowhere, so once a run ends such an incident is unreconstructable.
--
-- The QUESTION and its outcome. Never the answer: the secret goes to a socket, and `label` is
-- the wording shown to the person ("sudo password for alice@host"), which names an account, not a
-- password. `outcome` is NULL until it settles, which is itself the finding — a prompt that was
-- never settled is one nobody was ever going to answer.
CREATE TABLE IF NOT EXISTS prompt_log (
    id            TEXT PRIMARY KEY,   -- the prompt id, as emitted and as resolved
    session_id    TEXT NOT NULL,
    kind          TEXT NOT NULL,      -- 'password' | 'approval'; clarify can follow
    label         TEXT,               -- what the person was shown
    delegation_id TEXT,               -- which sub-task asked; NULL = the main run
    outcome       TEXT,               -- answered | withdrawn | denied | stopped | unattended
    asked_at      TEXT DEFAULT (datetime('now')),
    settled_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_prompt_log_session ON prompt_log(session_id);
CREATE TABLE IF NOT EXISTS mcp_secret (
    token_ref TEXT PRIMARY KEY,
    value     TEXT
);
CREATE TABLE IF NOT EXISTS github_repos (
    slug           TEXT PRIMARY KEY,
    url            TEXT NOT NULL,
    local_path     TEXT NOT NULL,
    default_branch TEXT NOT NULL,
    push_policy    TEXT DEFAULT 'gated_pr',
    autonomy_level TEXT DEFAULT 'propose',
    project_id     TEXT,
    added_at       TEXT DEFAULT (datetime('now')),
    last_synced_at TEXT
);
CREATE TABLE IF NOT EXISTS improve_config (
    project_id TEXT NOT NULL,
    category   TEXT NOT NULL,
    level      TEXT NOT NULL DEFAULT 'propose',
    PRIMARY KEY (project_id, category)
);
CREATE TABLE IF NOT EXISTS project_part (
    id         TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    name       TEXT NOT NULL,
    root_dir   TEXT NOT NULL,
    repo_slug  TEXT,
    kind       TEXT DEFAULT '',
    is_default INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now'))
);
"""


class Database:
    def __init__(self, conn: aiosqlite.Connection):
        self.conn = conn

    #: One-shot migration flags, keyed in `settings`.
    PARTS_BACKFILL_FLAG = "migration.parts_backfill"
    ORPHAN_DELEGATIONS_FLAG = "migration.orphan_delegations"
    OUTCOMES_FLAG = "migration.outcomes_never_finished"
    # v2: the first rule claimed the orchestrator's own pre-delegate thought. A database that ran
    # v1 cannot be un-marked, so the corrected pass gets its own flag and runs on top.
    THOUGHTS_BACKFILL_FLAG = "migration.delegated_thoughts_v2"
    OPEN_CHATS_BACKFILL_FLAG = "migration.open_chats_backfill"

    @classmethod
    async def connect(cls, path: str) -> "Database":
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        conn = await aiosqlite.connect(path)
        conn.row_factory = aiosqlite.Row
        await conn.executescript(_SCHEMA)
        # Idempotent migrations for DBs created before these columns existed.
        for ddl in (
            "ALTER TABLE sessions ADD COLUMN status TEXT DEFAULT 'idle'",
            "ALTER TABLE sessions ADD COLUMN pinned INTEGER DEFAULT 0",
            "ALTER TABLE sessions ADD COLUMN category TEXT",
            "ALTER TABLE sessions ADD COLUMN employee_id TEXT",
            "ALTER TABLE sessions ADD COLUMN kind TEXT DEFAULT 'normal'",
            "ALTER TABLE queue_item ADD COLUMN employee_id TEXT",
            "ALTER TABLE queue_item ADD COLUMN area_id TEXT",
            "ALTER TABLE area ADD COLUMN autonomous INTEGER DEFAULT 0",
            "ALTER TABLE area ADD COLUMN interval_seconds INTEGER DEFAULT 3600",
            "ALTER TABLE area ADD COLUMN next_run REAL",
            "ALTER TABLE area ADD COLUMN daily_cap INTEGER DEFAULT 24",
            "ALTER TABLE area ADD COLUMN runs_today INTEGER DEFAULT 0",
            "ALTER TABLE area ADD COLUMN runs_date TEXT DEFAULT ''",
            "ALTER TABLE notification ADD COLUMN source TEXT DEFAULT ''",
            "ALTER TABLE sessions ADD COLUMN auto_approve INTEGER DEFAULT 0",
            # Distinct from auto_approve, which means "a person said yes in advance". This means
            # "there is no person": every human-in-the-loop gate answers instead of waiting.
            "ALTER TABLE sessions ADD COLUMN unattended INTEGER DEFAULT 0",
            "ALTER TABLE sessions ADD COLUMN plan_mode INTEGER DEFAULT 0",
            "ALTER TABLE projects ADD COLUMN manager_id TEXT",
            "ALTER TABLE projects ADD COLUMN root_dir TEXT DEFAULT ''",
            # A rhythm the person said in words (knowledge/rhythm.py): the words, the parsed schedule
            # as JSON ('' = a plain interval cron, as before), what kind of run it makes, and where
            # it was said. Every default keeps an existing row exactly as it was.
            "ALTER TABLE crons ADD COLUMN words TEXT DEFAULT ''",
            "ALTER TABLE crons ADD COLUMN schedule_json TEXT DEFAULT ''",
            "ALTER TABLE crons ADD COLUMN work TEXT DEFAULT 'task'",
            "ALTER TABLE crons ADD COLUMN source TEXT DEFAULT ''",
            "ALTER TABLE projects ADD COLUMN preview_url TEXT DEFAULT ''",  # running app URL for visual design review
            "ALTER TABLE projects ADD COLUMN goal TEXT DEFAULT ''",  # the site's overall purpose — anchors goal-gap initiatives
            # Named surfaces + the accounts to reach them, as one JSON blob (knowledge/surfaces.py).
            # A blob rather than columns: the shape is a list, and a project with three surfaces and
            # two accounts is ordinary.
            "ALTER TABLE projects ADD COLUMN surfaces TEXT DEFAULT ''",
            "ALTER TABLE tool_events ADD COLUMN delegation_id TEXT",
            "ALTER TABLE sessions ADD COLUMN parent_session_id TEXT",
            "ALTER TABLE sessions ADD COLUMN brief TEXT DEFAULT ''",
            "ALTER TABLE sessions ADD COLUMN working_dir TEXT DEFAULT ''",
            "ALTER TABLE sessions ADD COLUMN proposal_id TEXT",
            # rich session history: rehydrate the full timeline (reasoning, tool summaries,
            # screenshots, ordering) when reopening a session — not just bare messages.
            "ALTER TABLE messages ADD COLUMN reasoning TEXT",
            "ALTER TABLE messages ADD COLUMN seq INTEGER",
            "ALTER TABLE tool_events ADD COLUMN summary TEXT",
            "ALTER TABLE tool_events ADD COLUMN ms INTEGER",
            "ALTER TABLE tool_events ADD COLUMN seq INTEGER",
            "ALTER TABLE tool_events ADD COLUMN has_screenshot INTEGER DEFAULT 0",
            "ALTER TABLE tool_events ADD COLUMN has_video INTEGER DEFAULT 0",
            "ALTER TABLE queue_item ADD COLUMN verify INTEGER DEFAULT 1",  # per-task verification toggle
            "ALTER TABLE queue_item ADD COLUMN force_skill TEXT",
            "ALTER TABLE queue_item ADD COLUMN run_mode TEXT DEFAULT 'normal'",
            "ALTER TABLE queue_item ADD COLUMN attachments TEXT",  # JSON list of ephemeral attachment handles
            "ALTER TABLE sessions ADD COLUMN github_issue INTEGER",       # issue# a kind=github run works on
            "ALTER TABLE sessions ADD COLUMN github_action TEXT",         # triage | comment | fix | watch
            "ALTER TABLE sessions ADD COLUMN github_pr_number INTEGER",   # PR opened by the run (fix outcome)
            "ALTER TABLE sessions ADD COLUMN github_pr_url TEXT",
            "ALTER TABLE sessions ADD COLUMN part_id TEXT",
            # "<server id>::<model id>" the person chose for this conversation; '' = follow the default.
            "ALTER TABLE sessions ADD COLUMN model TEXT DEFAULT ''",
            # "<server id>::<model id>" for delegated sub-agents/workers; '' = follow Settings (execution_model or main), 'same' = same as main.
            "ALTER TABLE sessions ADD COLUMN worker_model TEXT DEFAULT ''",
            # Per-session worker thinking depth override: '' = follow Settings/orchestrator; off|low|medium|high.
            "ALTER TABLE sessions ADD COLUMN worker_reasoning_effort TEXT DEFAULT ''",
            "CREATE TABLE IF NOT EXISTS session_token (token TEXT PRIMARY KEY, username TEXT, exp INTEGER, created_at TEXT DEFAULT (datetime('now')))",
            "CREATE TABLE IF NOT EXISTS github_repos (slug TEXT PRIMARY KEY, url TEXT NOT NULL, local_path TEXT NOT NULL, default_branch TEXT NOT NULL, push_policy TEXT DEFAULT 'gated_pr', autonomy_level TEXT DEFAULT 'propose', project_id TEXT, added_at TEXT DEFAULT (datetime('now')), last_synced_at TEXT)",
            # per-repo autonomy dial (replaces push_policy in the gate); NULL on existing rows
            # so backfill_autonomy_levels() can map them from the legacy push_policy value.
            "ALTER TABLE github_repos ADD COLUMN autonomy_level TEXT",
            # autonomous GitHub watcher: dedup handled issues + a per-repo baseline watermark
            "CREATE TABLE IF NOT EXISTS github_processed (slug TEXT, number INTEGER, processed_at TEXT DEFAULT (datetime('now')), PRIMARY KEY (slug, number))",
            "CREATE TABLE IF NOT EXISTS github_watched (slug TEXT PRIMARY KEY, since TEXT DEFAULT (datetime('now')))",
            "CREATE TABLE IF NOT EXISTS github_reviewed (slug TEXT PRIMARY KEY, at REAL)",
            # The issue desk (docs/superpowers/specs/2026-11-28-issue-desk-investigate-design.md): the
            # per-repository setting — Off by default, whatever autonomy_level says — and one row per
            # issue the desk holds. GitHub is the shared truth; this table is this Glyph's cache.
            "ALTER TABLE github_repos ADD COLUMN desk_mode TEXT DEFAULT 'off'",
            "ALTER TABLE github_repos ADD COLUMN desk_scope TEXT DEFAULT 'all'",
            "ALTER TABLE github_repos ADD COLUMN desk_branch TEXT DEFAULT ''",
            "ALTER TABLE github_repos ADD COLUMN desk_project_id TEXT DEFAULT ''",
            # Autopilot = Fix issues + Glyph looks for bugs on beta itself and files them (30/11: the
            # person wanted fixing the issues people open apart from Glyph finding its own). Only
            # meaningful with desk_mode 'fix'; off unless chosen.
            "ALTER TABLE github_repos ADD COLUMN desk_hunt INTEGER DEFAULT 0",
            # Fixes the desk gave up on in a row; at desk_fix.BRAKE_AFTER it starts no new ones.
            "ALTER TABLE github_repos ADD COLUMN desk_failures INTEGER DEFAULT 0",
            "CREATE TABLE IF NOT EXISTS issue_desk (slug TEXT, number INTEGER, state TEXT DEFAULT 'queued', "
            "round INTEGER DEFAULT 0, last_comment_id INTEGER DEFAULT 0, session_id TEXT DEFAULT '', "
            "updated_at REAL, PRIMARY KEY (slug, number))",
            # Steps 3–5 (docs/superpowers/specs/2026-11-28-issue-desk-fix-deploy-hunt-design.md): the fix
            # round, the PR and squash commit Glyph made, who gave a go and which sensitive categories it
            # covered, and the reason the issue waits. Mirrored in the status comment's marker.
            "ALTER TABLE issue_desk ADD COLUMN fix_round INTEGER DEFAULT 0",
            "ALTER TABLE issue_desk ADD COLUMN pr_number INTEGER DEFAULT 0",
            "ALTER TABLE issue_desk ADD COLUMN fix_sha TEXT DEFAULT ''",
            "ALTER TABLE issue_desk ADD COLUMN go_login TEXT DEFAULT ''",
            "ALTER TABLE issue_desk ADD COLUMN go_categories TEXT DEFAULT ''",
            "ALTER TABLE issue_desk ADD COLUMN reason TEXT DEFAULT ''",
            # Why the last run stopped, for the Issue desk tab only — never posted, and kept apart
            # from `reason`, which a fix round reads as what the Tester found.
            "ALTER TABLE issue_desk ADD COLUMN stopped_why TEXT DEFAULT ''",
            # What GitHub knows of the issue and its PR, kept for the desk's overview (desk_history.learn):
            # a finished issue is no longer in the passes, and it is shown with its title all the same.
            "ALTER TABLE issue_desk ADD COLUMN title TEXT DEFAULT ''",
            "ALTER TABLE issue_desk ADD COLUMN opened_at REAL",
            "ALTER TABLE issue_desk ADD COLUMN found INTEGER DEFAULT 0",
            "ALTER TABLE issue_desk ADD COLUMN found_in TEXT DEFAULT ''",
            "ALTER TABLE issue_desk ADD COLUMN merged_at REAL",
            "ALTER TABLE issue_desk ADD COLUMN added INTEGER",
            "ALTER TABLE issue_desk ADD COLUMN deleted INTEGER",
            # A project's confirmed beta deploys: the person picked folder + command; `parts` (JSON) is
            # what it covers; `fingerprint` is what was confirmed — a changed script is asked again.
            "CREATE TABLE IF NOT EXISTS desk_deploy (id TEXT PRIMARY KEY, project_id TEXT, folder TEXT, "
            "command TEXT, beta_url TEXT, fingerprint TEXT, parts TEXT DEFAULT '[]', state TEXT DEFAULT 'ok', "
            "confirmed_at REAL)",
            "CREATE TABLE IF NOT EXISTS desk_deploy_run (id TEXT PRIMARY KEY, deploy_id TEXT, started_at REAL, "
            "ended_at REAL, exit_code INTEGER, commits TEXT DEFAULT '{}', issues TEXT DEFAULT '[]', "
            "tail TEXT DEFAULT '', state TEXT DEFAULT 'running')",
            # How the desk sets a repository up (github/desk_setup.py): the recipe (JSON), what proved it,
            # why it is missing, and a digest of the files it rests on.
            "CREATE TABLE IF NOT EXISTS desk_setup (slug TEXT PRIMARY KEY, state TEXT DEFAULT 'due', "
            "recipe TEXT DEFAULT '', proof TEXT DEFAULT '', why TEXT DEFAULT '', fingerprint TEXT DEFAULT '', "
            "session_id TEXT DEFAULT '', at REAL)",
            "CREATE TABLE IF NOT EXISTS desk_hunt (slug TEXT, part TEXT, last_at REAL, result TEXT DEFAULT '', "
            "PRIMARY KEY (slug, part))",
            # autopilot: one row per project — the autonomous improvement loop's control + live counters.
            "CREATE TABLE IF NOT EXISTS improve_autopilot (project_id TEXT PRIMARY KEY, state TEXT DEFAULT 'off', "
            "fixed INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, branch TEXT DEFAULT '', current_id TEXT, "
            "last_error TEXT DEFAULT '', updated_at TEXT DEFAULT (datetime('now')))",
            "ALTER TABLE improve_autopilot ADD COLUMN categories TEXT DEFAULT ''",  # JSON list; '' = all
            # How a passed fix is delivered. 'branch' (default) stacks it on improve/autopilot for a
            # human to merge; 'ship' opens its PR and merges it, per fix. 'ship' is still subject to
            # each repo's own autonomy_level — the project switch says what to do, the repo dial says
            # whether Glyph may act outwardly on it at all.
            "ALTER TABLE improve_autopilot ADD COLUMN delivery TEXT DEFAULT 'branch'",
            # The branch autopilot WORKS ON — a release line like `beta`. Fixes are cut from it and
            # their PRs target it, so a shift accumulates somewhere the user tests before merging to
            # production. '' = each repository's own default branch, which is the old behaviour.
            "ALTER TABLE improve_autopilot ADD COLUMN work_branch TEXT DEFAULT ''",
            # steward: the DURABLE ownership charter + cadence per project (never reset on boot, unlike the
            # volatile autopilot state row). enabled=1 opts a project into the self-directed shift.
            "CREATE TABLE IF NOT EXISTS project_steward (project_id TEXT PRIMARY KEY, enabled INTEGER DEFAULT 0, "
            "cadence TEXT DEFAULT 'off', charter TEXT DEFAULT '', last_shift_at REAL DEFAULT 0, "
            "next_shift_at REAL DEFAULT 0)",
            # The gauntlet's quality bar: what built work is judged AGAINST, and how hard it may try.
            # `enabled` is re-read at the START of every round, so switching it off stops the loop after
            # the current round instead of needing the whole shift paused.
            "CREATE TABLE IF NOT EXISTS project_gauntlet (project_id TEXT PRIMARY KEY, enabled INTEGER DEFAULT 0, "
            "reference_kind TEXT DEFAULT '', reference_value TEXT DEFAULT '', tier TEXT DEFAULT '', "
            "max_rounds INTEGER DEFAULT 3, reference_note TEXT DEFAULT '')",
            # Browser journeys: whether the SHIFT may drive `.glyph/journeys/*.yaml` on its own, and
            # which surface (and account) it does that as. Off by default — a journey clicks Submit
            # on real forms, so nothing autonomous happens until someone says so. The button in the
            # UI is a human act and is deliberately not gated on it.
            "CREATE TABLE IF NOT EXISTS project_journeys (project_id TEXT PRIMARY KEY, enabled INTEGER DEFAULT 0, "
            "surface_name TEXT DEFAULT '', account TEXT DEFAULT '')",
            "CREATE TABLE IF NOT EXISTS push_subscription (id TEXT PRIMARY KEY, endpoint TEXT UNIQUE NOT NULL, "
            "p256dh TEXT NOT NULL, auth TEXT NOT NULL, device TEXT NOT NULL DEFAULT '', "
            "origin_url TEXT NOT NULL DEFAULT '', "
            "prefs TEXT NOT NULL DEFAULT '{\"needs_you\":true,\"finished\":true,\"failed\":true}', "
            "created_at TEXT DEFAULT (datetime('now')), last_ok_at TEXT, hlc TEXT)",
            "ALTER TABLE projects ADD COLUMN reasoning_effort TEXT DEFAULT ''",  # per-project thinking depth
            "ALTER TABLE projects ADD COLUMN desk_worker_model TEXT DEFAULT ''",  # '' = inherit Settings
            "ALTER TABLE projects ADD COLUMN desk_tester_model TEXT DEFAULT ''",  # '' = inherit Verification
            # The issue desk may start this project's stopped containers (and stops what it started).
            "ALTER TABLE projects ADD COLUMN desk_start_containers INTEGER DEFAULT 0",
            "ALTER TABLE queue_item ADD COLUMN reasoning_effort TEXT DEFAULT ''",  # per-task thinking depth
            "ALTER TABLE process ADD COLUMN kind TEXT DEFAULT 'local'",
            # A dev-environment row's stable identity: which service of the plan it IS. Matching on
            # the command text breaks the moment the command is re-rendered (or a row is adopted
            # without one), and a row nothing can match is a row nothing can stop.
            "ALTER TABLE process ADD COLUMN service TEXT DEFAULT ''",
            # Which sub-agent wrote this row, when one did. `sub_emit` forwards a sub-agent's events
            # to the parent's emit, so its final message lands as a plain assistant row on the
            # PARENT's session — and _build_history then rebuilt it into the orchestrator's prompt on
            # the next turn, undoing after the run the isolation delegate maintains during it.
            # tool_events has carried this column since delegations existed; messages had not.
            "ALTER TABLE messages ADD COLUMN delegation_id TEXT",
            # A sub-agent is one line in the conversation: what it was asked to do, how it ended,
            # and how long it took. Without these two columns the line can say neither the duration
            # nor WHERE in the thread it happened — a delegation with no seq sorts to the very end,
            # so every sub-agent would pile up below the last thing anybody said.
            "ALTER TABLE delegation ADD COLUMN finished_at TEXT",
            "ALTER TABLE delegation ADD COLUMN seq INTEGER",
            # `task` is the PROMPT the sub-agent was handed — orientation block, component frame,
            # body and acceptance, measured at 2,900 and 4,459 characters on real rows, all opening
            # with the same paragraph. A line in the conversation needs the leaf's own title.
            "ALTER TABLE delegation ADD COLUMN title TEXT DEFAULT ''",
            "ALTER TABLE delegation ADD COLUMN node_id TEXT DEFAULT ''",
            "ALTER TABLE delegation ADD COLUMN part TEXT DEFAULT ''",
            # The branch a writing sub-agent of a concurrent turn worked on (plan C2): where its
            # work is when it did not land. '' for every sub-agent that worked in the checkout.
            "ALTER TABLE delegation ADD COLUMN branch TEXT DEFAULT ''",
            # What kind of sub-agent this was ("research", "implement", "review", "design", "verify",
            # "second-opinion"; '' for a plain one) — events.py's DelegationStarted already carries
            # this live; without a column here a rehydrated session could not show it.
            "ALTER TABLE delegation ADD COLUMN playbook TEXT DEFAULT ''",
            # A second opinion's outcome — its verdict, label, review and the warning about its own
            # citations (second_opinion.review_outcome), as JSON. The conversation shows it ON the
            # report the review checked, and a reopened session has nothing else to read it from.
            # '' for every other sub-agent.
            "ALTER TABLE delegation ADD COLUMN review_json TEXT DEFAULT ''",
            # The `delegate` tool call that started this sub-agent ('' when nothing called it: a plan
            # task, the verifier, a second opinion). The conversation shows that call and this
            # sub-agent as ONE line; a reopened session needs the link as much as a live one.
            "ALTER TABLE delegation ADD COLUMN call_id TEXT DEFAULT ''",
            # A row compression folded into a summary (agent/compaction.py). It used to be DELETED,
            # so what the person had written vanished from the conversation as well as from the
            # model's prompt. Now it stays readable and only the prompt leaves it out.
            "ALTER TABLE messages ADD COLUMN folded INTEGER DEFAULT 0",
            # Reading a session now asks "which rows belong to this delegation" on every open and
            # once per delegation inside get_timeline. Unindexed that is a full scan per delegation:
            # measured at 2.2s for one real session's timeline and ~24s for the one-shot backfill.
            "CREATE INDEX IF NOT EXISTS idx_tool_events_delegation ON tool_events(delegation_id)",
            "CREATE INDEX IF NOT EXISTS idx_messages_delegation ON messages(delegation_id)",
            "CREATE INDEX IF NOT EXISTS idx_tool_events_session_seq ON tool_events(session_id, seq)",
            "CREATE INDEX IF NOT EXISTS idx_messages_session_seq ON messages(session_id, seq)",
            "CREATE INDEX IF NOT EXISTS idx_delegation_session ON delegation(session_id)",
            # Each turn's bill (agent/manifest.py) beside what it cost, so "what made that prompt
            # heavy" is a query. NULL on rows from before it, and on callers that pass none.
            "ALTER TABLE turn_metric ADD COLUMN bill TEXT",
            # Time to the first streamed token, inside gen_ms: before it the model READS the prompt,
            # after it it writes — so completion_tokens / (gen_ms - ttft_ms) is the writing speed.
            # NULL on older rows and on calls where no token was seen.
            "ALTER TABLE turn_metric ADD COLUMN ttft_ms INTEGER",
            # Open chats: one list across projects. A project can be hidden (the "No project" one),
            # a chat records who started it, and `listed_at` / `done_at` say whether it is in the
            # person's list or has been put away. Both stay NULL until something sets them.
            "ALTER TABLE projects ADD COLUMN hidden INTEGER DEFAULT 0",
            "ALTER TABLE sessions ADD COLUMN started_by TEXT DEFAULT 'glyph'",
            "ALTER TABLE sessions ADD COLUMN listed_at TEXT",
            "ALTER TABLE sessions ADD COLUMN done_at TEXT",
        ):
            try:
                await conn.execute(ddl)
            except Exception:  # column already exists
                pass
        # The ALTERs above commit on their own; the backfill and its flag commit together below, so
        # a crash between the two leaves no flag and the next connect sorts the chats again.
        if await cls._needs_open_chats_backfill(conn):
            await cls._backfill_open_chats(conn)
        await conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, 'done') ON CONFLICT(key) DO NOTHING",
            (cls.OPEN_CHATS_BACKFILL_FLAG,))
        await conn.execute(
            "INSERT OR IGNORE INTO projects (id, name, hidden) VALUES (?, 'No project', 1)",
            (config.NO_PROJECT_ID,))
        await conn.commit()
        db = cls(conn)
        await db.backfill_autonomy_levels()
        # A one-shot migration, flagged in `settings`. It used to run on EVERY connect(), which made
        # a project with no parts unreachable: delete the last part, restart, and backfill_parts
        # re-created one from the stale projects.root_dir mirror — with a new id, and in a multi-part
        # project possibly pointing at the wrong repository. A backfill that never stops running is
        # a standing rule, not a migration.
        if not await db.get_setting(cls.PARTS_BACKFILL_FLAG):
            await db.backfill_parts()
            await db.set_setting(cls.PARTS_BACKFILL_FLAG, "done")
        # Order matters: a run with no row of its own must get one BEFORE any thought is handed to
        # it, or the thought moves from visible to unreachable.
        if not await db.get_setting(cls.ORPHAN_DELEGATIONS_FLAG):
            await db.backfill_orphan_delegations()
            await db.set_setting(cls.ORPHAN_DELEGATIONS_FLAG, "done")
        if not await db.get_setting(cls.OUTCOMES_FLAG):
            await db.correct_outcomes_that_were_never_finished()
            await db.set_setting(cls.OUTCOMES_FLAG, "done")
        if not await db.get_setting(cls.THOUGHTS_BACKFILL_FLAG):
            await db.backfill_delegated_thoughts()
            await db.set_setting(cls.THOUGHTS_BACKFILL_FLAG, "done")
        return db

    @classmethod
    async def _needs_open_chats_backfill(cls, conn) -> bool:
        """Whether the existing chats still have to be sorted into open or done.

        Never once the flag is set. Without it, only while no chat carries a mark that the
        backfill or the code after it writes — `started_by = 'person'`, a `listed_at` or a
        `done_at`. The ALTER leaves every row at `'glyph'` / NULL / NULL, so that is both a database
        that never had the columns and one that crashed between the ALTER and the backfill's
        commit. A database the code before the flag already sorted has its person chats listed,
        so it is left as it is (and gets the flag): the person's done/reopen choices stand."""
        cur = await conn.execute("SELECT 1 FROM settings WHERE key = ?",
                                 (cls.OPEN_CHATS_BACKFILL_FLAG,))
        if await cur.fetchone():
            return False
        cur = await conn.execute(
            "SELECT 1 FROM sessions WHERE started_by = 'person' OR listed_at IS NOT NULL "
            "OR done_at IS NOT NULL LIMIT 1")
        return await cur.fetchone() is None

    @staticmethod
    async def _backfill_open_chats(conn) -> None:
        """Sort the chats that existed before open/done: Glyph-started ones stay unlisted (boot
        lists any that are waiting), the person's own are listed, and those untouched for 14 days
        start done."""
        prefixes = " OR ".join("title LIKE ? ESCAPE '\\'" for _ in config.GLYPH_TITLE_PREFIXES)
        likes = [p.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                 for p in config.GLYPH_TITLE_PREFIXES]
        await conn.execute(
            "UPDATE sessions SET started_by = CASE WHEN COALESCE(kind, 'normal') != 'normal' "
            f"OR proposal_id IS NOT NULL OR {prefixes} THEN 'glyph' ELSE 'person' END", likes)
        await conn.execute(
            "UPDATE sessions SET listed_at = created_at WHERE started_by = 'person'")
        await conn.execute(
            "UPDATE sessions SET done_at = updated_at "
            "WHERE started_by = 'person' AND updated_at < datetime('now', '-14 days')")

    # ---- projects ---------------------------------------------------------
    async def create_project(self, id: str, name: str, role: str = "", root_dir: str = "") -> None:
        await self.conn.execute(
            "INSERT OR IGNORE INTO projects (id, name, role, root_dir) VALUES (?, ?, ?, ?)",
            (id, name, role, root_dir),
        )
        await self.conn.commit()

    async def set_project_root_dir(self, id: str, root_dir: str) -> None:
        await self.conn.execute("UPDATE projects SET root_dir = ? WHERE id = ?", (root_dir, id))
        await self.conn.commit()

    async def set_project_reasoning_effort(self, project_id: str, value: str) -> None:
        await self.conn.execute(
            "UPDATE projects SET reasoning_effort = ? WHERE id = ?", (value or "", project_id))
        await self.conn.commit()

    async def set_project_desk_tester(self, project_id: str, ref: str) -> None:
        await self.conn.execute(
            "UPDATE projects SET desk_tester_model = ? WHERE id = ?", (ref or "", project_id))
        await self.conn.commit()

    async def set_project_desk_containers(self, project_id: str, allowed: bool) -> None:
        await self.conn.execute(
            "UPDATE projects SET desk_start_containers = ? WHERE id = ?", (1 if allowed else 0, project_id))
        await self.conn.commit()

    async def set_project_desk_worker(self, project_id: str, ref: str) -> None:
        await self.conn.execute(
            "UPDATE projects SET desk_worker_model = ? WHERE id = ?", (ref or "", project_id))
        await self.conn.commit()

    async def set_project_preview_url(self, id: str, preview_url: str) -> None:
        await self.conn.execute("UPDATE projects SET preview_url = ? WHERE id = ?", (preview_url, id))
        await self.conn.commit()

    async def set_project_goal(self, id: str, goal: str) -> None:
        await self.conn.execute("UPDATE projects SET goal = ? WHERE id = ?", (goal, id))
        await self.conn.commit()

    async def set_project_surfaces(self, id: str, surfaces: str) -> None:
        await self.conn.execute("UPDATE projects SET surfaces = ? WHERE id = ?", (surfaces, id))
        await self.conn.commit()

    async def list_projects(self, include_hidden: bool = False) -> list[dict]:
        where = "" if include_hidden else "WHERE COALESCE(p.hidden, 0) = 0 "
        cur = await self.conn.execute(
            "SELECT p.*, "
            "(SELECT COUNT(*) FROM sessions s WHERE s.project_id = p.id) AS session_count, "
            "(SELECT COUNT(*) FROM project_part pp WHERE pp.project_id = p.id) AS part_count "
            f"FROM projects p {where}ORDER BY p.created_at, p.rowid"
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_project(self, id: str) -> dict | None:
        cur = await self.conn.execute("SELECT * FROM projects WHERE id = ?", (id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def set_project_role(self, id: str, role: str) -> None:
        await self.conn.execute("UPDATE projects SET role = ? WHERE id = ?", (role, id))
        await self.conn.commit()

    # ---- parts ------------------------------------------------------------
    # A part is one repository of a multi-repo solution. `projects.root_dir` is kept as a MIRROR of
    # the default part and this layer is its only writer, so the improvement loop, the steward and
    # the GitHub bridge keep reading a value that is correct by construction.
    async def create_part(self, project_id: str, name: str, root_dir: str, *,
                          kind: str = "", repo_slug: str | None = None,
                          is_default: bool = False) -> str:
        pid = uuid.uuid4().hex
        root_dir = config.resolve_working_dir(root_dir)
        existing = await self.list_parts(project_id)
        first = not existing
        await self.conn.execute(
            "INSERT INTO project_part (id, project_id, name, root_dir, repo_slug, kind, is_default) "
            "VALUES (?, ?, ?, ?, ?, ?, 0)",
            (pid, project_id, name, root_dir, repo_slug, kind))
        await self.conn.commit()
        if is_default or first:          # the first part is the default until told otherwise
            await self.set_default_part(project_id, pid)
        return pid

    async def list_parts(self, project_id: str) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT * FROM project_part WHERE project_id = ? ORDER BY created_at, rowid",
            (project_id,))
        return [dict(r) for r in await cur.fetchall()]

    async def set_part_repo_slug(self, part_id: str, repo_slug: str) -> None:
        """Record which GitHub repository this part IS. Written by adoption, which reads the slug
        off the folder's own remote — never typed."""
        await self.conn.execute("UPDATE project_part SET repo_slug=? WHERE id=?",
                                (repo_slug, part_id))
        await self.conn.commit()

    async def get_part(self, part_id: str) -> dict | None:
        cur = await self.conn.execute("SELECT * FROM project_part WHERE id = ?", (part_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def patch_part(self, part_id: str, **fields) -> None:
        allowed = {k: v for k, v in fields.items()
                   if k in ("name", "root_dir", "repo_slug", "kind") and v is not None}
        if not allowed:
            return
        if "root_dir" in allowed:
            allowed["root_dir"] = config.resolve_working_dir(allowed["root_dir"])
        sets = ", ".join(f"{k} = ?" for k in allowed)
        await self.conn.execute(f"UPDATE project_part SET {sets} WHERE id = ?",
                                (*allowed.values(), part_id))
        await self.conn.commit()
        part = await self.get_part(part_id)
        if part and part["is_default"]:                  # keep the mirror true after a root change
            await self.set_project_root_dir(part["project_id"], part["root_dir"])

    async def delete_part(self, part_id: str) -> None:
        part = await self.get_part(part_id)
        await self.conn.execute("DELETE FROM project_part WHERE id = ?", (part_id,))
        await self.conn.commit()
        if not part or not part["is_default"]:
            return
        remaining = await self.list_parts(part["project_id"])
        if remaining:
            await self.set_default_part(part["project_id"], remaining[0]["id"])
        else:
            # Nothing left to mirror. Leaving projects.root_dir pointing at the removed part made
            # backfill_parts re-create it on the next connect() — delete, restart, and the part was
            # back with a new id, in a multi-part project possibly pointing at the wrong repository.
            await self.set_project_root_dir(part["project_id"], "")

    async def set_default_part(self, project_id: str, part_id: str) -> None:
        part = await self.get_part(part_id)
        if not part or part["project_id"] != project_id:  # a part_id from another project is a no-op
            return
        await self.conn.execute(
            "UPDATE project_part SET is_default = (id = ?) WHERE project_id = ?",
            (part_id, project_id))
        await self.conn.commit()
        await self.set_project_root_dir(project_id, part["root_dir"])

    async def resolve_part_dir(self, project_id: str, part_id: str | None) -> str:
        """The one resolver every new caller goes through. Explicit part wins; NULL on a project
        with parts means the default part; a project with no parts keeps its own root_dir."""
        if part_id:
            part = await self.get_part(part_id)
            if part and part["project_id"] == project_id:
                return part["root_dir"] or ""
        parts = await self.list_parts(project_id)
        for p in parts:
            if p["is_default"]:
                return p["root_dir"] or ""
        if parts:
            return parts[0]["root_dir"] or ""
        proj = await self.get_project(project_id)
        return (proj or {}).get("root_dir") or ""

    async def backfill_parts(self) -> None:
        """Every pre-parts project with a root becomes a solution of exactly one part, so a session
        created before and after this migration resolves to the same directory.

        Idempotent in itself, but connect() runs it ONCE ever, behind PARTS_BACKFILL_FLAG — see the
        comment there for why re-running it forever was the bug."""
        for proj in await self.list_projects():
            if not (proj.get("root_dir") or "").strip():
                continue
            if await self.list_parts(proj["id"]):
                continue
            await self.create_part(proj["id"], proj["name"], proj["root_dir"], is_default=True)

    async def create_session(self, id: str, project_id: str, title: str,
                             employee_id: str | None = None, kind: str = "normal",
                             parent_session_id: str | None = None, brief: str = "",
                             proposal_id: str | None = None, part_id: str | None = None,
                             started_by: str = "glyph", listed: bool = False) -> None:
        await self.conn.execute(
            "INSERT OR IGNORE INTO sessions "
            "(id, project_id, title, employee_id, kind, parent_session_id, brief, proposal_id, part_id, "
            "started_by, listed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CASE WHEN ? THEN datetime('now') END)",
            (id, project_id, title, employee_id, kind, parent_session_id, brief, proposal_id, part_id,
             started_by, int(listed)),
        )
        await self.conn.commit()

    async def get_session(self, id: str) -> dict | None:
        cur = await self.conn.execute("SELECT * FROM sessions WHERE id = ?", (id,))
        row = await cur.fetchone()
        if not row:
            return None
        return dict(row)

    async def get_session_proposal(self, session_id: str) -> str | None:
        cur = await self.conn.execute("SELECT proposal_id FROM sessions WHERE id = ?", (session_id,))
        row = await cur.fetchone()
        return (row["proposal_id"] if row else None) or None

    async def set_session_github(self, session_id: str, *, issue: int | None = None,
                                 action: str | None = None, pr_number: int | None = None,
                                 pr_url: str | None = None) -> None:
        """Partial update of a github run's issue link + PR outcome (only the given fields)."""
        sets, vals = [], []
        for col, val in (("github_issue", issue), ("github_action", action),
                         ("github_pr_number", pr_number), ("github_pr_url", pr_url)):
            if val is not None:
                sets.append(f"{col} = ?")
                vals.append(val)
        if not sets:
            return
        vals.append(session_id)
        await self.conn.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE id = ?", vals)
        await self.conn.commit()

    async def github_runs_for_project(self, project_id: str) -> dict[int, dict]:
        """Latest github run per issue# in a project → {issue: {session_id, status, action, pr}}.
        Powers the issue-board's per-issue state (and, later, a cross-repo activity view)."""
        # created_at is only second-precision, so two runs in the same second would tie — break
        # ties on rowid (monotonic with insertion) so the genuinely newest run wins.
        cur = await self.conn.execute(
            "SELECT github_issue, id, status, github_action, github_pr_number, github_pr_url, created_at "
            "FROM sessions WHERE project_id = ? AND github_issue IS NOT NULL "
            "ORDER BY github_issue, created_at DESC, rowid DESC",
            (project_id,),
        )
        latest: dict[int, dict] = {}
        for r in await cur.fetchall():
            issue = r["github_issue"]
            if issue in latest:  # rows are newest-first per issue → keep the first seen
                continue
            pr = ({"number": r["github_pr_number"], "url": r["github_pr_url"]}
                  if r["github_pr_url"] else None)
            latest[issue] = {"session_id": r["id"], "project_id": project_id,
                             "status": r["status"], "action": r["github_action"],
                             "pr": pr, "created_at": r["created_at"]}
        return latest

    async def list_sessions(self, project_id: str) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT * FROM sessions WHERE project_id = ? "
            "ORDER BY pinned DESC, updated_at DESC, rowid DESC",
            (project_id,),
        )
        return [dict(r) for r in await cur.fetchall()]

    _OPEN_CHAT_SELECT = (
        "SELECT s.*, p.name AS project_name, COALESCE(p.hidden, 0) AS project_hidden "
        "FROM sessions s JOIN projects p ON p.id = s.project_id ")

    async def list_open_sessions(self) -> list[dict]:
        """Every listed, not-done chat across all projects."""
        cur = await self.conn.execute(
            self._OPEN_CHAT_SELECT + "WHERE s.listed_at IS NOT NULL AND s.done_at IS NULL "
            "ORDER BY s.pinned DESC, s.updated_at DESC, s.rowid DESC")
        return [dict(r) for r in await cur.fetchall()]

    async def list_done_sessions(self, limit: int = 50, offset: int = 0) -> list[dict]:
        cur = await self.conn.execute(
            self._OPEN_CHAT_SELECT + "WHERE s.done_at IS NOT NULL "
            "ORDER BY s.done_at DESC, s.rowid DESC LIMIT ? OFFSET ?", (limit, offset))
        return [dict(r) for r in await cur.fetchall()]

    async def get_open_chat(self, session_id: str) -> dict | None:
        """One chat in the list-row shape, whatever its state."""
        cur = await self.conn.execute(self._OPEN_CHAT_SELECT + "WHERE s.id = ?", (session_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def set_session_done(self, session_id: str, done: bool) -> None:
        await self.conn.execute(
            "UPDATE sessions SET done_at = CASE WHEN ? THEN datetime('now') END WHERE id = ?",
            (int(done), session_id))
        await self.conn.commit()

    async def mark_listed(self, session_id: str) -> bool:
        """Put a chat in the list the first time it needs the person. A done chat stays done."""
        cur = await self.conn.execute(
            "UPDATE sessions SET listed_at = datetime('now') "
            "WHERE id = ? AND listed_at IS NULL AND done_at IS NULL", (session_id,))
        await self.conn.commit()
        return cur.rowcount > 0

    async def sessions_that_used_tools(self, project_id: str) -> set[str]:
        """Ids of this project's sessions that have run at least one tool — a session that never
        did anything (a brand-new one, a pure question) cannot own a repository's branch."""
        cur = await self.conn.execute(
            "SELECT DISTINCT t.session_id FROM tool_events t JOIN sessions s ON s.id = t.session_id "
            "WHERE s.project_id = ? "
            "UNION SELECT DISTINCT m.session_id FROM messages m JOIN sessions s ON s.id = m.session_id "
            "WHERE s.project_id = ? AND m.role = 'tool'",
            (project_id, project_id))
        return {r[0] for r in await cur.fetchall()}

    async def list_active_sessions(self) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT s.id, s.title, s.status, s.project_id, p.name AS project "
            "FROM sessions s JOIN projects p ON p.id = s.project_id "
            "WHERE s.status IN ('running', 'queued') "
            "ORDER BY CASE s.status WHEN 'running' THEN 0 ELSE 1 END, s.updated_at"
        )
        return [dict(r) for r in await cur.fetchall()]

    async def set_session_status(self, id: str, status: str) -> None:
        await self.conn.execute(
            "UPDATE sessions SET status = ?, updated_at = datetime('now') WHERE id = ?",
            (status, id),
        )
        await self.conn.commit()

    async def set_auto_approve(self, session_id: str, enabled: bool) -> None:
        await self.conn.execute(
            "UPDATE sessions SET auto_approve = ? WHERE id = ?",
            (int(enabled), session_id),
        )
        await self.conn.commit()

    async def set_plan_mode(self, session_id: str, enabled: bool) -> None:
        await self.conn.execute(
            "UPDATE sessions SET plan_mode = ? WHERE id = ?",
            (int(enabled), session_id),
        )
        await self.conn.commit()

    async def auto_approved_session_ids(self) -> set[str]:
        cur = await self.conn.execute(
            "SELECT id FROM sessions WHERE auto_approve = 1")
        return {r["id"] for r in await cur.fetchall()}

    async def set_unattended(self, session_id: str, enabled: bool) -> None:
        await self.conn.execute(
            "UPDATE sessions SET unattended = ? WHERE id = ?",
            (int(enabled), session_id),
        )
        await self.conn.commit()

    async def unattended_session_ids(self) -> set[str]:
        """Persisted so a restart mid-shift does not turn an unattended run back into one that
        stops to ask — the engine's in-memory set is rebuilt from this at boot."""
        cur = await self.conn.execute(
            "SELECT id FROM sessions WHERE unattended = 1")
        return {r["id"] for r in await cur.fetchall()}

    async def set_session_pinned(self, id: str, pinned: bool) -> None:
        await self.conn.execute(
            "UPDATE sessions SET pinned = ? WHERE id = ?", (int(pinned), id)
        )
        await self.conn.commit()

    async def set_session_category(self, id: str, category: str) -> None:
        await self.conn.execute(
            "UPDATE sessions SET category = ? WHERE id = ?", (category, id)
        )
        await self.conn.commit()

    async def set_session_working_dir(self, id: str, working_dir: str) -> None:
        await self.conn.execute(
            "UPDATE sessions SET working_dir = ? WHERE id = ?", (working_dir, id)
        )
        await self.conn.commit()

    async def set_session_title(self, id: str, title: str) -> None:
        await self.conn.execute(
            "UPDATE sessions SET title = ? WHERE id = ?", (title, id)
        )
        await self.conn.commit()

    async def set_session_model(self, id: str, ref: str) -> None:
        await self.conn.execute("UPDATE sessions SET model = ? WHERE id = ?", (ref, id))
        await self.conn.commit()

    async def set_session_worker_model(self, id: str, ref: str) -> None:
        await self.conn.execute("UPDATE sessions SET worker_model = ? WHERE id = ?", (ref, id))
        await self.conn.commit()

    async def set_session_worker_reasoning_effort(self, id: str, value: str) -> None:
        await self.conn.execute(
            "UPDATE sessions SET worker_reasoning_effort = ? WHERE id = ?", (value or "", id)
        )
        await self.conn.commit()

    async def set_session_brief(self, id: str, text: str) -> None:
        await self.conn.execute("UPDATE sessions SET brief = ? WHERE id = ?", (text, id))
        await self.conn.commit()

    async def delete_session(self, id: str, commit: bool = True) -> None:
        from glyph.persistence.screenshots import delete_session_screenshots
        delete_session_screenshots(id)  # drop the on-disk screenshots for this session
        from glyph.persistence.videos import delete_session_videos
        delete_session_videos(id)       # and the session's own copies of its videos
        await self.conn.execute("DELETE FROM tool_events WHERE session_id = ?", (id,))
        await self.conn.execute("DELETE FROM delegation WHERE session_id = ?", (id,))
        await self.conn.execute("DELETE FROM session_context WHERE session_id = ?", (id,))
        await self.conn.execute("DELETE FROM messages WHERE session_id = ?", (id,))
        await self.conn.execute("DELETE FROM queue_item WHERE session_id = ?", (id,))
        await self.conn.execute("DELETE FROM sessions WHERE id = ?", (id,))
        if commit:
            await self.conn.commit()

    async def delete_project(self, project_id: str) -> None:
        cur = await self.conn.execute("SELECT id FROM sessions WHERE project_id = ?", (project_id,))
        for row in await cur.fetchall():
            await self.delete_session(row["id"], commit=False)  # cascades messages/tool_events/queue_item/etc.
        # Cascade: process, project_vars, feature_toggle, crons, notification, project_part
        # Note: area and area_log also carry project_id but are intentionally excluded as dead/legacy
        # (no writers since chef-orchestration was removed).
        # `project_part` was missing and its absence was load-bearing: parts survived the delete, so
        # `_provisioned_mcp_configs_for` -> `_devenv_parts` -> `list_parts` still returned roots for
        # a project that no longer existed, `godot_servers` still found `project.godot` on disk (only
        # the app dir is removed, never the source tree), and the next run's `ensure_provisioned`
        # re-opened the Fennara subprocess. Closing the connection on delete without this would have
        # reaped an orphan that came straight back.
        for table in ("process", "project_vars", "feature_toggle", "crons", "notification",
                      "project_part"):
            await self.conn.execute(f"DELETE FROM {table} WHERE project_id = ?", (project_id,))
        await self.conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        await self.conn.commit()

    async def clear_project_learning(self, project_id: str) -> None:
        """Delete what Glyph LEARNED about a project, keeping the project itself.

        Deliberately NOT `delete_project`: that ends with `DELETE FROM projects`. A reset keeps the
        `projects` row, the `github_repos` link, the `project_part` rows (each `root_dir` is a
        checkout path the USER typed — without them the integration scan refuses to run at all) and
        `project_vars` (the `secret` column holds values the user entered).

        Sessions go one at a time through `delete_session` so its cascade — messages, tool_events,
        queue_item, the on-disk screenshots — runs for each. `delegation` rows, which
        `delete_session` leaves orphaned, are cleared here per session.

        `area` and `area_log` are excluded for the same reason `delete_project` excludes them:
        dead/legacy, no writers since chef-orchestration was removed.

        (2026-11-28: `GithubPoller` below is gone; the issue desk's `issue_desk` rows are slug-keyed and
        stay through a reset for the same reason — clearing them would re-investigate every open issue.)

        THE GITHUB WATERMARKS STAY, AND THAT IS A DECISION, NOT AN OVERSIGHT. `github_processed`,
        `github_watched` and `github_reviewed` are keyed by repo SLUG, so they sit outside both axes
        this function enumerates ("has a project_id", "hangs off a session") — and `purge_repo_state`,
        whose ordering this reset copies, clears exactly these three on top of the four cleared above.
        The difference that decides it: `purge_repo_state` also drops the repo LINK and the project,
        so re-adding the repo is a fresh, explicit choice by the user. A reset KEEPS the link, and
        `GithubPoller` goes on ticking against the same live tracker with nothing in between.
        Clearing `github_processed` on its own re-triages the whole open backlog at
        `MAX_PER_TICK` items a tick, commenting and opening PRs a second time on an `auto` repo.
        Clearing all three together is spared that only by the re-baseline in `GithubPoller.tick` —
        which builds its baseline from `mgr.list_issues`/`list_prs` and falls back to an EMPTY list
        when either call fails, then marks the repo watched anyway; one failed API call at that one
        tick and an established repo's entire backlog looks new. Since that same re-baseline means
        Glyph would not revisit those issues even if the rows WERE cleared, the risk buys nothing.
        The cost of keeping them, and the reason the reset dialog says so out loud: Glyph will still
        refuse to look at every issue it has already handled, while every session and notification
        that could explain why is gone.
        """
        # Crons first, and committed on their own: an orphaned schedule that fired mid-reset would
        # create a fresh session in the very project being wiped (see purge_repo_state's docstring).
        await self.conn.execute("DELETE FROM crons WHERE project_id = ?", (project_id,))
        await self.conn.commit()

        cur = await self.conn.execute("SELECT id FROM sessions WHERE project_id = ?", (project_id,))
        for row in await cur.fetchall():
            await self.conn.execute("DELETE FROM delegation WHERE session_id = ?", (row["id"],))
            await self.delete_session(row["id"], commit=False)
        for table in ("process", "feature_toggle", "notification", "queue_item",
                      "improve_config", "improve_autopilot", "project_steward", "project_gauntlet",
                      "project_journeys"):
            await self.conn.execute(f"DELETE FROM {table} WHERE project_id = ?", (project_id,))
        await self.conn.commit()

    async def get_message(self, id: str) -> dict | None:
        cur = await self.conn.execute("SELECT * FROM messages WHERE id = ?", (id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def update_message(self, id: str, *, content: str | None = None,
                             seq: int | None = None) -> None:
        sets, vals = [], []
        if content is not None:
            sets.append("content = ?"); vals.append(content)
        if seq is not None:
            sets.append("seq = ?"); vals.append(seq)
        if not sets:
            return
        vals.append(id)
        await self.conn.execute(f"UPDATE messages SET {', '.join(sets)} WHERE id = ?", vals)
        await self.conn.commit()

    async def next_seq(self, session_id: str) -> int:
        """Next monotonic timeline position for a session — shared across messages, tool_events
        and delegations so the three can be merged back into the exact order things happened.

        Delegations count: two sub-agents dispatched back to back, with nothing else persisted
        between them, would otherwise be handed the same position and land in arbitrary order.
        """
        cur = await self.conn.execute(
            "SELECT COALESCE(MAX(s), 0) + 1 FROM ("
            "  SELECT MAX(seq) s FROM messages WHERE session_id = ?"
            "  UNION ALL SELECT MAX(seq) s FROM tool_events WHERE session_id = ?"
            "  UNION ALL SELECT MAX(seq) s FROM delegation WHERE session_id = ?)",
            (session_id, session_id, session_id),
        )
        row = await cur.fetchone()
        return int(row[0]) if row and row[0] is not None else 1

    async def add_message(self, id: str, session_id: str, role: str,
                          content: str, tool_call_id: str | None = None,
                          tool_name: str | None = None,
                          reasoning: str | None = None, seq: int | None = None,
                          delegation_id: str | None = None, at: str | None = None) -> None:
        # `at` is when it HAPPENED. The column defaults to datetime('now'), which is the moment the
        # run was SAVED — a whole run is written in one loop after it ends, so every row of it
        # carried the same instant. None keeps the default, for the paths that never knew a time.
        await self.conn.execute(
            "INSERT INTO messages (id, session_id, role, content, tool_call_id, tool_name, "
            "reasoning, seq, delegation_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, datetime('now')))",
            (id, session_id, role, content, tool_call_id, tool_name, reasoning, seq,
             delegation_id, at),
        )
        await self.conn.commit()

    async def search_messages(self, query: str, limit: int = 30) -> list[dict]:
        if not query.strip():
            return []
        like = f"%{query}%"
        cur = await self.conn.execute(
            "SELECT m.session_id, m.content, s.title, s.project_id "
            "FROM messages m JOIN sessions s ON s.id = m.session_id "
            "WHERE m.role IN ('user', 'assistant') AND m.content LIKE ? "
            "ORDER BY m.rowid DESC LIMIT ?",
            (like, limit),
        )
        out = []
        for r in await cur.fetchall():
            out.append({
                "session_id": r["session_id"],
                "project_id": r["project_id"],
                "title": r["title"],
                "snippet": (r["content"] or "")[:180],
            })
        return out

    async def fold_messages(self, ids: list[str]) -> None:
        """Mark rows as folded into a summary: kept for the person, left out of the prompt."""
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            await self.conn.execute(
                f"UPDATE messages SET folded = 1 WHERE id IN ({','.join('?' * len(chunk))})", chunk)
        await self.conn.commit()

    async def delete_message(self, id: str) -> None:
        await self.conn.execute("DELETE FROM messages WHERE id = ?", (id,))
        await self.conn.commit()

    async def truncate_session_from(self, session_id: str, message_id: str) -> bool:
        """Delete the given message and everything after it in the session."""
        cur = await self.conn.execute(
            "SELECT rowid FROM messages WHERE id = ? AND session_id = ?",
            (message_id, session_id),
        )
        row = await cur.fetchone()
        if not row:
            return False
        await self.conn.execute(
            "DELETE FROM messages WHERE session_id = ? AND rowid >= ?",
            (session_id, row["rowid"]),
        )
        # Edit and Regenerate rewind here. The carried snapshot (agent/carried.py) holds what the
        # removed turns said and ran; kept, it would put them back in front of the model.
        await self.conn.execute("DELETE FROM session_context WHERE session_id = ?", (session_id,))
        await self.conn.commit()
        return True

    async def branch_session(self, src_id: str, message_id: str, new_id: str,
                             title: str) -> bool:
        """Create a new session copying messages up to and including message_id."""
        src = await self.get_session(src_id)
        if not src:
            return False
        cur = await self.conn.execute(
            "SELECT rowid FROM messages WHERE id = ? AND session_id = ?",
            (message_id, src_id),
        )
        row = await cur.fetchone()
        if not row:
            return False
        await self.create_session(new_id, src["project_id"], title,
                                  started_by="person", listed=True)
        cur2 = await self.conn.execute(
            "SELECT role, content, tool_call_id, tool_name, delegation_id, folded FROM messages "
            "WHERE session_id = ? AND rowid <= ? ORDER BY rowid",
            (src_id, row["rowid"]),
        )
        folded: list[str] = []
        for m in await cur2.fetchall():
            # Carry delegation_id through the copy — dropping it would silently un-mark a
            # sub-agent's message, reopening the leak _build_history otherwise excludes it from.
            new_mid = uuid.uuid4().hex
            await self.add_message(new_mid, new_id, m["role"], m["content"],
                                   m["tool_call_id"], m["tool_name"],
                                   delegation_id=m["delegation_id"])
            if m["folded"]:
                folded.append(new_mid)     # and a row folded into a summary stays folded
        if folded:
            await self.fold_messages(folded)
        return True

    async def get_messages(self, session_id: str) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT * FROM messages WHERE session_id = ? ORDER BY created_at, rowid",
            (session_id,),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def get_timeline(self, session_id: str) -> list[dict]:
        """The full session history for rehydration: messages, tool events and sub-agents merged
        into the exact order they happened (by seq, falling back to time/rowid for pre-seq rows).
        Each item carries a `kind` ('message' | 'tool' | 'delegation') so the UI can rebuild the
        rich view.

        A sub-agent appears as ITSELF — one row naming the task, the outcome and the duration — and
        its own steps and messages are left out. They are reachable through that row (the
        /delegations/{id}/events drill-in) and they are what made a reopened session unreadable:
        one real session held 7,004 delegated tool events against 2,569 from every main run in the
        database put together, and rehydration replayed all of them into the conversation with no
        visible owner. sub_emit forwards a sub-agent's final message to the parent's emit, so that
        message persists on the PARENT session too — replayed unfiltered, the orchestrator appears
        to have said what a sub-agent said.
        """
        msgs = await self.conn.execute(
            # A `note` is the exception: it is the run-health signal a person watches for — context
            # filling up, a loop caught, a retry — and filtering it by delegation hid exactly the
            # thing that tells you to look. There were 134 of them in a session with 7,004 delegated
            # tool events, so this is not the flood. The sub-agent's thread keeps its copy.
            # A note's delegation rides along: a second opinion's note is folded onto the report it
            # checked BY that id (the conversation shows it there, once), never by its words.
            "SELECT id, role, content, reasoning, seq, created_at AS at, delegation_id FROM messages "
            "WHERE session_id = ? AND (delegation_id IS NULL OR role = 'note') "
            "ORDER BY seq, created_at, rowid",
            (session_id,))
        tools = await self.conn.execute(
            "SELECT id, tool, args_json, result_json, ok, summary, ms, seq, has_screenshot, "
            "has_video, started_at AS at FROM tool_events WHERE session_id = ? AND delegation_id IS NULL "
            "ORDER BY seq, started_at, rowid", (session_id,))
        # A duration only exists once it finished; a running sub-agent is given none rather than an
        # invented one. Sub-agents of sub-agents stay inside their parent's thread.
        # Delegations that predate the seq column fall back to the position of their first step,
        # which is where they actually ran. Without it every one of them sorts below the last thing
        # anybody said, and an old session stacks its sub-agents at the bottom.
        dlgs = await self.conn.execute(
            "SELECT id, task, COALESCE(title, '') AS title, COALESCE(node_id, '') AS node_id, "
            # Which repository the sub-agent worked in. The thread line is the surface a person
            # actually reads, and an explicit column list is how a stored field ships complete in
            # the backend and unreachable from the UI.
            "  COALESCE(part, '') AS part, "
            # And the branch a concurrent turn's writer worked on: where its work is when it did
            # not land.
            "  COALESCE(branch, '') AS branch, "
            "  COALESCE(playbook, '') AS playbook, "
            "  COALESCE(review_json, '') AS review_json, "
            "  COALESCE(call_id, '') AS call_id, "
            "  status, result, created_at AS at, "
            # The FIRST STEP decides where the line goes, ahead of the stored seq. The row is
            # created before the sub-agent runs, so its own seq predates the orchestrator's sentence
            # explaining the delegation — which is only persisted when the run ends.
            "  CASE WHEN EXISTS (SELECT 1 FROM tool_events t2 "
            "                    WHERE t2.delegation_id = delegation.id AND t2.seq IS NOT NULL) "
            "       THEN 0 WHEN seq IS NOT NULL THEN 1 ELSE 2 END AS seq_rank, "
            "  COALESCE("
            "    (SELECT MIN(seq) FROM tool_events t WHERE t.delegation_id = delegation.id), "
            "    seq, "
            # Neither a position nor a single step: it failed before running anything. Its place is
            # after the last thing said before it started, not below everything ever said.
            "    (SELECT MAX(seq) FROM messages m WHERE m.session_id = delegation.session_id "
            "     AND m.created_at <= delegation.created_at)) AS seq, "
            # ROUND before CAST: julianday returns a float, and CAST truncates — 2h 15m 30s came
            # out one millisecond short. Milliseconds, so a reopened session reads "2h 15m" and not
            # "0s"; the unit is pinned by test_the_record_is_honest.
            "  CAST(ROUND((julianday(finished_at) - julianday(created_at)) * 86400000) AS INTEGER) AS ms "
            "FROM delegation WHERE session_id = ? AND parent_delegation_id IS NULL "
            "ORDER BY seq, created_at, rowid", (session_id,))
        items = [{"kind": "message", **dict(r)} for r in await msgs.fetchall()]
        items += [{"kind": "tool", **dict(r)} for r in await tools.fetchall()]
        items += [{"kind": "delegation", **dict(r)} for r in await dlgs.fetchall()]
        # seq is the authoritative order; rows persisted before seq existed get None → sort last
        # but keep their relative time order via the secondary key. A delegation shares its position
        # with its own first step and comes first: the line introduces the work, the step IS it.
        # A delegation's own rank comes from WHY it landed on that position: 0 before its first
        # step (the line introduces the work), 2 after the message it was derived from (it happened
        # later). Everything else is 1.
        items.sort(key=lambda x: (x.get("seq") is None, x.get("seq") or 0,
                                  x.get("seq_rank", 1), x.get("at") or ""))
        return items

    async def add_tool_event(self, id: str, session_id: str, tool: str,
                             args_json: str, result_json: str, ok: bool,
                             message_id: str | None = None,
                             delegation_id: str | None = None,
                             summary: str | None = None, ms: int | None = None,
                             seq: int | None = None, has_screenshot: bool = False,
                             has_video: bool = False,
                             at: str | None = None, finished: str | None = None) -> None:
        # `at` is when the step RAN. started_at/finished_at both default to datetime('now'), which
        # is the moment the run was saved — one loop for a whole run, so every step shared a clock.
        await self.conn.execute(
            "INSERT INTO tool_events (id, session_id, message_id, tool, args_json, "
            "result_json, ok, started_at, finished_at, delegation_id, summary, ms, seq, "
            "has_screenshot, has_video) VALUES (?, ?, ?, ?, ?, ?, ?, COALESCE(?, datetime('now')), "
            "COALESCE(?, ?, datetime('now')), ?, ?, ?, ?, ?, ?)",
            (id, session_id, message_id, tool, args_json, result_json, int(ok), at, finished, at,
             delegation_id, summary, ms, seq, int(has_screenshot), int(has_video)),
        )
        await self.conn.commit()

    async def list_screenshots(self, session_id: str) -> list[dict]:
        """Every screenshot taken in a session, in order, whoever took it.

        The gallery used to be rebuilt from the timeline's tool rows, which carried a sub-agent's as
        well. They are no longer there, and on the worst real session ALL 228 screenshots were taken
        by sub-agents — so the card stopped rendering entirely on reopen. One screenshot at a time is
        still reachable inside each sub-agent's thread; the view over all of them needs its own read.
        """
        cur = await self.conn.execute(
            "SELECT id, summary, delegation_id, seq, started_at AS at FROM tool_events "
            "WHERE session_id = ? AND has_screenshot = 1 ORDER BY seq, started_at, rowid",
            (session_id,))
        return [dict(r) for r in await cur.fetchall()]

    async def get_delegation_thread(self, delegation_id: str) -> list[dict]:
        """One sub-agent's own thread: everything it did and everything it said, in order.

        The main conversation carries the sub-agent as a single line, so this is where its detail
        has to be reachable — including its final report. That report is persisted on the PARENT
        session (sub_emit forwards it through the parent's emit) and marked with delegation_id,
        which is what both keeps it out of the orchestrator's rebuilt history and identifies it
        here. `delegation.result` holds a CAPPED copy of the same text; the message row is the
        whole of it.
        """
        tools = await self.conn.execute(
            "SELECT id, session_id, tool, args_json, result_json, ok, summary, ms, seq, "
            "       has_screenshot, has_video, started_at AS at "
            "FROM tool_events WHERE delegation_id = ? ORDER BY seq, started_at, rowid",
            (delegation_id,))
        msgs = await self.conn.execute(
            # Not `behaviour` rows: they are the loop's record of which rule spoke (JSON), not
            # something the sub-agent said, and the thread renders every message row as text.
            "SELECT id, session_id, role, content, reasoning, seq, created_at AS at FROM messages "
            "WHERE delegation_id = ? AND role != 'behaviour' ORDER BY seq, created_at, rowid",
            (delegation_id,))
        items = [{"kind": "tool", **dict(r)} for r in await tools.fetchall()]
        items += [{"kind": "message", **dict(r)} for r in await msgs.fetchall()]
        items.sort(key=lambda x: (x.get("seq") is None, x.get("seq") or 0, x.get("at") or ""))
        return items

    async def get_delegation_behaviours(self, delegation_id: str) -> list[dict]:
        """Which behaviours spoke in one sub-agent's run, first-spoken first: [{name, count, tokens}].

        The thread leaves the `behaviour` rows out (they are the loop's bookkeeping, not something
        the sub-agent said); this is where they are read instead."""
        cur = await self.conn.execute(
            "SELECT content FROM messages WHERE delegation_id = ? AND role = 'behaviour' "
            "ORDER BY seq, created_at, rowid", (delegation_id,))
        seen: dict[str, dict] = {}
        for (content,) in await cur.fetchall():
            try:
                row = json.loads(content or "")
                name, tokens = str(row["name"]), int(row.get("tokens") or 0)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            entry = seen.setdefault(name, {"name": name, "count": 0, "tokens": 0})
            entry["count"] += 1
            entry["tokens"] += tokens
        return list(seen.values())

    async def list_tool_events_for_delegation(self, delegation_id: str) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT * FROM tool_events WHERE delegation_id=? ORDER BY rowid",
            (delegation_id,))
        return [dict(r) for r in await cur.fetchall()]

    async def get_tool_event(self, id: str) -> dict | None:
        cur = await self.conn.execute("SELECT * FROM tool_events WHERE id = ?", (id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def get_tool_events_by_ids(self, session_id: str, ids: list[str]) -> dict[str, dict]:
        """This session's tool events with these ids, by id. Another session's never come back."""
        out: dict[str, dict] = {}
        ids = list(dict.fromkeys(ids))
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            cur = await self.conn.execute(
                f"SELECT * FROM tool_events WHERE session_id = ? AND id IN ({','.join('?' * len(chunk))})",
                (session_id, *chunk))
            out.update({r["id"]: dict(r) for r in await cur.fetchall()})
        return out

    async def get_tool_events_of(self, session_id: str, tool: str) -> list[dict]:
        """This session's rows of one tool, in order — the few columns a fact derived from them reads."""
        cur = await self.conn.execute(
            "SELECT id, tool, args_json, result_json, ok, delegation_id FROM tool_events "
            "WHERE session_id = ? AND tool = ? ORDER BY started_at, rowid",
            (session_id, tool),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_tool_events(self, session_id: str) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT * FROM tool_events WHERE session_id = ? ORDER BY started_at, rowid",
            (session_id,),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]

    # ---- crons ------------------------------------------------------------
    async def create_cron(self, id: str, project_id: str, task_text: str,
                          interval_seconds: int, next_run: float, *, words: str = "",
                          schedule_json: str = "", work: str = "task", source: str = "") -> None:
        await self.conn.execute(
            "INSERT INTO crons (id, project_id, task_text, interval_seconds, next_run, words, "
            "schedule_json, work, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (id, project_id, task_text, interval_seconds, next_run, words, schedule_json, work, source),
        )
        await self.conn.commit()

    async def get_cron(self, id: str) -> dict | None:
        cur = await self.conn.execute("SELECT * FROM crons WHERE id = ?", (id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def list_crons(self, project_id: str | None = None) -> list[dict]:
        if project_id is None:
            cur = await self.conn.execute("SELECT * FROM crons ORDER BY created_at, rowid")
        else:
            cur = await self.conn.execute(
                "SELECT * FROM crons WHERE project_id = ? ORDER BY created_at, rowid",
                (project_id,),
            )
        return [dict(r) for r in await cur.fetchall()]

    async def list_enabled_crons(self) -> list[dict]:
        cur = await self.conn.execute("SELECT * FROM crons WHERE enabled = 1")
        return [dict(r) for r in await cur.fetchall()]

    async def set_cron_enabled(self, id: str, enabled: bool) -> None:
        await self.conn.execute(
            "UPDATE crons SET enabled = ? WHERE id = ?", (int(enabled), id)
        )
        await self.conn.commit()

    async def delete_cron(self, id: str) -> None:
        await self.conn.execute("DELETE FROM crons WHERE id = ?", (id,))
        await self.conn.commit()

    async def update_cron_after_fire(self, id: str, last_run: float, next_run: float) -> None:
        await self.conn.execute(
            "UPDATE crons SET last_run = ?, next_run = ? WHERE id = ?",
            (last_run, next_run, id),
        )
        await self.conn.commit()

    # ---- settings (key/value) --------------------------------------------
    async def get_setting(self, key: str) -> str | None:
        cur = await self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = await cur.fetchone()
        return row["value"] if row else None

    async def set_setting(self, key: str, value: str) -> None:
        await self.conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await self.conn.commit()

    async def get_settings(self) -> dict:
        cur = await self.conn.execute("SELECT key, value FROM settings")
        return {r["key"]: r["value"] for r in await cur.fetchall()}

    # ---- push subscriptions (Web Push devices) ----------------------------
    _PUSH_COLS = "id, endpoint, p256dh, auth, device, origin_url, prefs, created_at, last_ok_at"

    @staticmethod
    def _push_row(row) -> dict:
        d = dict(row)
        try:
            d["prefs"] = json.loads(d.get("prefs") or "{}")
        except ValueError:
            d["prefs"] = {}
        return d

    async def add_push_subscription(self, id: str, endpoint: str, p256dh: str, auth: str,
                                    device: str = "", origin_url: str = "") -> dict:
        # Upsert by endpoint: a browser that re-subscribes gets a fresh key pair on the SAME endpoint,
        # and a second row for it would push every notification twice.
        await self.conn.execute(
            "INSERT INTO push_subscription (id, endpoint, p256dh, auth, device, origin_url) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(endpoint) DO UPDATE SET p256dh = excluded.p256dh, "
            "auth = excluded.auth, device = excluded.device, origin_url = excluded.origin_url",
            (id, endpoint, p256dh, auth, device, origin_url))
        await self.conn.commit()
        cur = await self.conn.execute(
            f"SELECT {self._PUSH_COLS} FROM push_subscription WHERE endpoint = ?", (endpoint,))
        return self._push_row(await cur.fetchone())

    async def get_push_subscription(self, id: str) -> dict | None:
        cur = await self.conn.execute(
            f"SELECT {self._PUSH_COLS} FROM push_subscription WHERE id = ?", (id,))
        row = await cur.fetchone()
        return self._push_row(row) if row else None

    async def list_push_subscriptions(self) -> list[dict]:
        cur = await self.conn.execute(
            f"SELECT {self._PUSH_COLS} FROM push_subscription ORDER BY created_at, id")
        return [self._push_row(r) for r in await cur.fetchall()]

    async def update_push_subscription(self, id: str, device: str | None = None,
                                       prefs: dict | None = None) -> bool:
        cur = await self.conn.execute("SELECT prefs FROM push_subscription WHERE id = ?", (id,))
        row = await cur.fetchone()
        if not row:
            return False
        if device is not None:
            await self.conn.execute("UPDATE push_subscription SET device = ? WHERE id = ?", (device, id))
        if prefs is not None:
            merged = {**self._push_row({"prefs": row["prefs"]})["prefs"], **prefs}
            await self.conn.execute("UPDATE push_subscription SET prefs = ? WHERE id = ?",
                                    (json.dumps(merged), id))
        await self.conn.commit()
        return True

    async def delete_push_subscription(self, id: str) -> None:
        await self.conn.execute("DELETE FROM push_subscription WHERE id = ?", (id,))
        await self.conn.commit()

    async def touch_push_subscription(self, id: str) -> None:
        await self.conn.execute(
            "UPDATE push_subscription SET last_ok_at = datetime('now') WHERE id = ?", (id,))
        await self.conn.commit()

    # ---- project variables / secrets -------------------------------------
    async def set_project_var(self, project_id: str, key: str, value: str,
                              secret: bool = False) -> None:
        await self.conn.execute(
            "INSERT INTO project_vars (project_id, key, value, secret) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(project_id, key) DO UPDATE SET value = excluded.value, "
            "secret = excluded.secret",
            (project_id, key, value, int(secret)),
        )
        await self.conn.commit()

    async def list_project_vars(self, project_id: str) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT key, value, secret FROM project_vars WHERE project_id = ? ORDER BY key",
            (project_id,),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_project_env(self, project_id: str) -> dict:
        return {v["key"]: v["value"] for v in await self.list_project_vars(project_id)}

    # ---- feature toggles (per-project enable/disable of built-ins) --------
    async def set_toggle(self, project_id: str, kind: str, name: str, enabled: bool) -> None:
        if enabled:
            await self.conn.execute(
                "DELETE FROM feature_toggle WHERE project_id=? AND kind=? AND name=?",
                (project_id, kind, name),
            )
        else:
            await self.conn.execute(
                "INSERT INTO feature_toggle (project_id, kind, name, enabled) VALUES (?,?,?,0) "
                "ON CONFLICT(project_id, kind, name) DO UPDATE SET enabled=0",
                (project_id, kind, name),
            )
        await self.conn.commit()

    async def get_disabled(self, project_id: str) -> dict:
        cur = await self.conn.execute(
            "SELECT kind, name FROM feature_toggle WHERE project_id=? AND enabled=0",
            (project_id,),
        )
        out = {"skill": set(), "tool": set()}
        for r in await cur.fetchall():
            out.setdefault(r["kind"], set()).add(r["name"])
        return out

    async def delete_project_var(self, project_id: str, key: str) -> None:
        await self.conn.execute(
            "DELETE FROM project_vars WHERE project_id = ? AND key = ?", (project_id, key)
        )
        await self.conn.commit()

    async def correct_outcomes_that_were_never_finished(self) -> int:
        """Rows already written `done` for a run that neither finished nor failed.

        `ok = not errored` called every run that did not raise a success, so a run the user STOPPED
        (its last message is the stop sentinel) and one that hit its context budget (the SPLIT
        sentinel) were both recorded done. 28 such rows exist on a real database, five of them in a
        session that still exists — and the tick is now the only thing on screen for each of them.
        """
        cur = await self.conn.execute(
            # Only what a sentinel makes certain. An EMPTY result is ambiguous — the orphan repair
            # invents rows without one — and reading it as "never finished" overruled the verdict
            # that repair had just read out of the run's own message: 41 verifications that passed
            # came back out as stopped. The live path decides the empty case at write time, where
            # it knows whether anything was captured.
            "UPDATE delegation SET status='stopped' WHERE status='done' AND ("
            "  result LIKE '⏹%' OR result LIKE ?)",
            (f"{_SPLIT_SENTINEL}%",))
        await self.conn.commit()
        return cur.rowcount or 0

    async def settle_orphan_delegations(self) -> int:
        """Settle sub-agents left claiming to run by a process that is no longer here.

        `settle_running_delegations` only ever names the session of a run that is ending, so a row
        stranded by a crash or a restart is never reached: its session is finished, and no future
        run tail will name it. 29 such rows exist on a real database, each reading "working…" for
        ever with an opened row re-polling every five seconds. This is the same repair
        `mark_orphan_processes_exited` and `mark_orphan_sessions_stopped` already do on connect for
        the two sibling cases.
        """
        # `landing`: a plan leaf that finished on its branch and was waiting to land (parallel C3).
        cur = await self.conn.execute(
            "SELECT DISTINCT session_id FROM delegation WHERE status IN ('running', 'landing')")
        sessions = [r["session_id"] for r in await cur.fetchall()]
        n = 0
        for sid in sessions:
            n += await self.settle_running_delegations(sid)
        return n

    async def settle_running_delegations(self, session_id: str) -> int:
        """Close out sub-agents the end of a run left claiming to be running.

        A killed run, a server restart or a dropped socket leaves `status='running'` for ever: the
        conversation reads "working…" with no end, and a row left open re-polls this session's
        events every five seconds indefinitely. `stopped` is its own status for the same reason the
        plan executor gives a stranded step one — `done` and `error` both say something that is not
        true. Called from the run tail every path shares.
        """
        # No invented duration, of any kind. Stamping `now` on a row stranded weeks ago read
        # "stopped · 699h 20m" for a sub-agent that ran for minutes — and summing its steps instead
        # answers a different question: a sub-agent spends most of its time waiting on the model,
        # so tool time is not run time, and "4m 7s" for forty minutes is as wrong as 699 hours.
        # Nobody recorded when it stopped, so the line shows no duration. Each step in its thread
        # still shows its own.
        cur = await self.conn.execute(
            "UPDATE delegation SET status='stopped', finished_at=NULL "
            "WHERE session_id = ? AND status IN ('running', 'landing')", (session_id,))
        await self.conn.commit()
        return cur.rowcount or 0

    async def backfill_orphan_delegations(self) -> int:
        """Give a row to every sub-agent run that has work in this database and no row of its own.

        The verifier stamps its events with a synthetic `verify-<uuid>` id and deliberately creates
        no `delegation` row (engine.py, `_make_verifier`). That was harmless while the timeline
        carried every row regardless; it stopped being harmless the moment a delegated row was
        shown THROUGH its delegation, because a run with no row has nothing to click. Measured on a
        real database: 2,659 verifier tool events and 62 verdicts across ~60 ids — the evidence for
        whether each task actually passed.

        So the run gets its row: named for what it was, positioned at its first step, and finished
        at its last, which is exactly what the conversation needs to show one line for it.
        """
        cur = await self.conn.execute(
            "SELECT session_id, delegation_id AS id, MIN(seq) AS seq, MIN(started_at) AS started, "
            "       MAX(COALESCE(finished_at, started_at)) AS finished "
            "FROM tool_events WHERE delegation_id IS NOT NULL "
            "  AND delegation_id NOT IN (SELECT id FROM delegation) "
            "GROUP BY session_id, delegation_id")
        orphans = [dict(r) for r in await cur.fetchall()]
        cur = await self.conn.execute(
            "SELECT session_id, delegation_id AS id, MIN(seq) AS seq, MIN(created_at) AS started, "
            "       MAX(created_at) AS finished "
            "FROM messages WHERE delegation_id IS NOT NULL "
            "  AND delegation_id NOT IN (SELECT id FROM delegation) "
            "GROUP BY session_id, delegation_id")
        seen = {(o["session_id"], o["id"]) for o in orphans}
        orphans += [dict(r) for r in await cur.fetchall()
                    if (r["session_id"], r["id"]) not in seen]
        from glyph.agent.verification import parse_verdict
        for o in orphans:
            # A verify- id IS the verification run; anything else is a sub-agent whose row was lost.
            verify = str(o["id"]).startswith("verify-")
            # What it CONCLUDED, read from its own verdict — never assumed. On a real database 24 of
            # 65 verification runs had not passed (18 AFVIST, 6 stopped by the user), and a
            # hardcoded "done" puts a green tick on work the verifier explicitly refused, once and
            # permanently. Where there is no verdict to read, "stopped" says we do not know rather
            # than claiming either answer.
            cur = await self.conn.execute(
                "SELECT content FROM messages WHERE delegation_id = ? AND role = 'assistant' "
                "ORDER BY seq DESC, rowid DESC LIMIT 1", (o["id"],))
            last = await cur.fetchone()
            text = (last["content"] if last else "") or ""
            if not text.strip():
                status = "stopped"
            elif verify:
                approved, _ = parse_verdict(text)
                # parse_verdict is fail-safe: anything that is not a clear APPROVED (or the retired
                # GODKENDT spelling) reads as not approved. A run that never reached a verdict at
                # all (⏹ Stopped by user) did not fail — it stopped.
                status = "done" if approved else (
                    "error" if any(w in text.upper() for w in
                                   ("REJECTED", "APPROVED", "AFVIST", "GODKENDT")) else "stopped")
            else:
                status = "done"
            # No duration. started_at and finished_at on tool_events are both stamped when the run
            # is PERSISTED, in one loop, so their span is zero — "0ms" for a verification that took
            # minutes. Summing the steps instead would answer a different question: a run spends
            # most of its time waiting on the model, so tool time is not run time. Nobody recorded
            # when this one finished, and the line says so by showing nothing.
            finished = None
            await self.conn.execute(
                "INSERT OR IGNORE INTO delegation (id, session_id, task, title, status, result, "
                "seq, created_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (o["id"], o["session_id"],
                 "Verification" if verify else "Sub-agent",
                 "Verification" if verify else "Sub-agent",
                 # The verdict goes ON the row: it is what the drill-in shows, and for a run whose
                 # steps were never written it is the only record that exists.
                 # Not truncated: the verdict is the LAST line of a verification's report, so a cap
                 # cuts off the one word that says what it concluded.
                 status, text.strip(), o["seq"], o["started"], finished))
        await self.conn.commit()
        return len(orphans)

    async def backfill_delegated_thoughts(self) -> int:
        """Give thought rows written before the mark existed the delegation they belong to.

        `_persist` wrote the tool event and the assistant message with their delegation and the
        `thought` row — flushed from the very same tool_call_start event — without one. One real
        session carries 2,582 such rows against 144 marked messages, and reopening it replays every
        one of them into the conversation as the orchestrator's own thinking.

        The rule is deliberately narrower than "the next row's delegation". The orchestrator's own
        thought — the sentence in which it says WHY it is delegating — is flushed at its `delegate`
        tool_call_start, and that tool's RESULT is not written until the whole sub-agent has
        finished. So the row at N+1 there is the sub-agent's FIRST event, and the wider rule hands
        the orchestrator's words to the sub-agent. Measured on a real database: it claimed 3,217
        rows, at least 10 of them wrong, and misattribution cannot be seen after the fact.

        A thought is claimed only when the row at N+1 CONTINUES a delegation that already had a row
        before it — which the orchestrator's pre-delegate thought never does — and only when that
        delegation has a row of its own to open (run backfill_orphan_delegations first, or the
        thought moves from visible to unreachable). On the same database that marks 3,122 instead
        of 3,217: it declines about 95 sub-agents' opening thought, which stay in the conversation.
        Leaving a row visible is the safe direction; claiming it wrongly is not.
        """
        cur = await self.conn.execute(
            "UPDATE messages SET delegation_id = ("
            "  SELECT t.delegation_id FROM tool_events t "
            "  WHERE t.session_id = messages.session_id AND t.seq = messages.seq + 1) "
            "WHERE role = 'thought' AND delegation_id IS NULL AND seq IS NOT NULL "
            "  AND EXISTS (SELECT 1 FROM tool_events t2 "
            "              WHERE t2.session_id = messages.session_id AND t2.seq = messages.seq + 1 "
            "                AND t2.delegation_id IS NOT NULL "
            "                AND t2.delegation_id IN (SELECT id FROM delegation) "
            "                AND EXISTS (SELECT 1 FROM tool_events p "
            "                            WHERE p.session_id = t2.session_id "
            "                              AND p.delegation_id = t2.delegation_id "
            "                              AND p.seq < t2.seq))")
        await self.conn.commit()
        return cur.rowcount or 0

    # ---- delegations ------------------------------------------------------
    async def add_delegation(self, id: str, session_id: str, employee_id: str | None,
                             task: str, parent_delegation_id: str | None = None,
                             seq: int | None = None, title: str = "", node_id: str = "",
                             part: str = "", playbook: str = "", review_json: str = "",
                             call_id: str = "") -> None:
        await self.conn.execute(
            "INSERT INTO delegation (id, session_id, employee_id, parent_delegation_id, task, seq, "
            "title, node_id, part, playbook, review_json, call_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (id, session_id, employee_id, parent_delegation_id, task, seq, title, node_id or "",
             part or "", playbook or "", review_json or "", call_id or ""))
        await self.conn.commit()

    async def list_delegations(self, session_id: str) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT * FROM delegation WHERE session_id=? ORDER BY created_at, rowid", (session_id,))
        return [dict(r) for r in await cur.fetchall()]

    async def get_delegation(self, id: str) -> dict | None:
        cur = await self.conn.execute("SELECT * FROM delegation WHERE id=?", (id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def set_delegation_branch(self, id: str, branch: str) -> None:
        await self.conn.execute("UPDATE delegation SET branch=? WHERE id=?", (branch or "", id))
        await self.conn.commit()

    async def note_kept_branch(self, id: str, branch: str) -> bool:
        """A boot sweep found `branch` still holding this sub-agent's work: say so on its row, once,
        without touching its status or its (unknown) end time. False when there is no such row."""
        cur = await self.conn.execute("SELECT result FROM delegation WHERE id=?", (id,))
        row = await cur.fetchone()
        if row is None:
            return False
        text = row["result"] or ""
        if branch not in text:
            text = (f"{text} " if text else "") + f"The work is on branch {branch}."
        await self.conn.execute("UPDATE delegation SET branch=?, result=? WHERE id=?",
                                (branch, text, id))
        await self.conn.commit()
        return True

    async def set_delegation_result(self, id: str, status: str, result: str = "",
                                    review_json: str | None = None) -> None:
        # finished_at is what makes the duration readable after a reload; the live view measures it
        # from the events, and a reopened session has no events to measure.
        # `review_json`: a second opinion's outcome; left as it was when not given.
        await self.conn.execute(
            "UPDATE delegation SET status=?, result=?, finished_at=datetime('now'), "
            "review_json=COALESCE(?, review_json) WHERE id=?",
            (status, result, review_json, id))
        await self.conn.commit()

    async def set_delegation_partial(self, id: str, result: str) -> None:
        """What a run that is still going has so far (a document verification's ledger, saved as it
        grows): the result only — status and finish time stay as they are."""
        await self.conn.execute("UPDATE delegation SET result=? WHERE id=?", (result, id))
        await self.conn.commit()

    # ---- queue items -------------------------------------------------------
    async def add_queue_item(self, session_id: str, project_id: str, think: bool,
                             deep_research: bool, depth: str,
                             employee_id=None, area_id=None, verify: bool = True,
                             force_skill: str | None = None,
                             run_mode: str = "normal",
                             attachments: list[str] | None = None,
                             reasoning_effort: str = "") -> None:
        cur = await self.conn.execute("SELECT COALESCE(MAX(position), -1) + 1 AS p FROM queue_item")
        pos = (await cur.fetchone())["p"]
        await self.conn.execute(
            "INSERT OR REPLACE INTO queue_item "
            "(session_id, project_id, think, deep_research, depth, position, employee_id, area_id, verify, force_skill, run_mode, attachments, reasoning_effort) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (session_id, project_id, int(think), int(deep_research), depth, pos,
             employee_id, area_id, int(verify), force_skill, run_mode,
             json.dumps(attachments) if attachments else None, reasoning_effort or ""),
        )
        await self.conn.commit()

    async def list_queue_items(self) -> list[dict]:
        cur = await self.conn.execute("SELECT * FROM queue_item ORDER BY position, created_at")
        return [dict(r) for r in await cur.fetchall()]

    async def add_interjection(self, id: str, session_id: str, text: str) -> None:
        await self.conn.execute(
            "INSERT OR REPLACE INTO interjection (id, session_id, text) VALUES (?, ?, ?)",
            (id, session_id, text))
        await self.conn.commit()

    async def delete_interjection(self, id: str) -> None:
        await self.conn.execute("DELETE FROM interjection WHERE id = ?", (id,))
        await self.conn.commit()

    async def list_interjections(self) -> list[dict]:
        """Every message still waiting for an answer, oldest first."""
        cur = await self.conn.execute(
            "SELECT id, session_id, text, created_at FROM interjection ORDER BY created_at, rowid")
        return [dict(r) for r in await cur.fetchall()]

    async def delete_queue_item(self, session_id: str) -> None:
        await self.conn.execute("DELETE FROM queue_item WHERE session_id = ?", (session_id,))
        await self.conn.commit()

    async def set_queue_positions(self, pairs: list[tuple[str, int]]) -> None:
        for sid, pos in pairs:
            await self.conn.execute(
                "UPDATE queue_item SET position = ? WHERE session_id = ?", (pos, sid))
        await self.conn.commit()

    async def reset_running_sessions(self) -> None:
        await self.conn.execute(
            "UPDATE sessions SET status='error', updated_at=datetime('now') WHERE status='running'")
        await self.conn.commit()

    # ---- github repos -------------------------------------------------
    async def add_github_repo(self, slug: str, url: str, local_path: str,
                              default_branch: str, push_policy: str = "gated_pr",
                              project_id: str | None = None,
                              autonomy_level: str = "propose") -> None:
        await self.conn.execute(
            "INSERT OR REPLACE INTO github_repos "
            "(slug, url, local_path, default_branch, push_policy, autonomy_level, project_id) "
            "VALUES (?,?,?,?,?,?,?)",
            (slug, url, local_path, default_branch, push_policy, autonomy_level, project_id),
        )
        await self.conn.commit()

    async def backfill_autonomy_levels(self) -> None:
        # Map legacy push_policy → autonomy_level for rows created before the column existed
        # (autonomy_level IS NULL). Idempotent: once set, rows are skipped on later connects.
        await self.conn.execute(
            "UPDATE github_repos SET autonomy_level = "
            "CASE WHEN push_policy IN ('pr','direct') THEN 'auto' ELSE 'propose' END "
            "WHERE autonomy_level IS NULL")
        await self.conn.commit()

    async def set_github_repo_autonomy(self, slug: str, level: str) -> None:
        await self.conn.execute(
            "UPDATE github_repos SET autonomy_level = ? WHERE slug = ?", (level, slug))
        await self.conn.commit()

    # ---- the issue desk -------------------------------------------------------
    async def set_desk(self, slug: str, *, mode: str, scope: str, branch: str, project_id: str,
                       hunt: bool = False) -> None:
        await self.conn.execute(
            "UPDATE github_repos SET desk_mode = ?, desk_scope = ?, desk_branch = ?, desk_project_id = ?, "
            "desk_hunt = ?, desk_failures = 0 WHERE slug = ?",     # choosing the setting releases the brake
            (mode, scope, branch or "", project_id or "", int(bool(hunt) and mode == "fix"), slug))
        await self.conn.commit()

    async def count_desk_failure(self, slug: str, *, failed: bool = True) -> None:
        """One more fix given up in a row, or (`failed=False`) one that made it: the count starts again."""
        await self.conn.execute("UPDATE github_repos SET desk_failures = " +
                                ("COALESCE(desk_failures, 0) + 1" if failed else "0") + " WHERE slug = ?", (slug,))
        await self.conn.commit()

    async def list_desk_repos(self) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT * FROM github_repos WHERE desk_mode IN ('investigate', 'fix') ORDER BY slug")
        return [dict(r) for r in await cur.fetchall()]

    async def get_desk_issue(self, slug: str, number: int) -> dict | None:
        cur = await self.conn.execute(
            "SELECT * FROM issue_desk WHERE slug = ? AND number = ?", (slug, number))
        row = await cur.fetchone()
        return dict(row) if row else None

    _DESK_FIELDS = ("state", "round", "last_comment_id", "session_id", "fix_round", "pr_number",
                    "fix_sha", "go_login", "go_categories", "reason", "stopped_why")

    async def put_desk_issue(self, slug: str, number: int, **fields) -> None:
        bad = set(fields) - set(self._DESK_FIELDS)
        if bad:
            raise ValueError(f"unknown issue_desk field(s): {sorted(bad)}")
        import time as _time
        await self.conn.execute(
            "INSERT INTO issue_desk (slug, number, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(slug, number) DO NOTHING", (slug, number, _time.time()))
        if fields:
            sets = ", ".join(f"{k} = ?" for k in fields)
            await self.conn.execute(
                f"UPDATE issue_desk SET {sets}, updated_at = ? WHERE slug = ? AND number = ?",
                (*fields.values(), _time.time(), slug, number))
        await self.conn.commit()

    _DESK_FACTS = ("title", "opened_at", "found", "found_in", "merged_at", "added", "deleted")

    async def note_desk_issue(self, slug: str, number: int, **facts) -> None:
        """Facts about an issue the desk holds. Not a step in its work, so `updated_at` stays."""
        bad = set(facts) - set(self._DESK_FACTS)
        if bad:
            raise ValueError(f"unknown issue_desk fact(s): {sorted(bad)}")
        await self.conn.execute(
            f"UPDATE issue_desk SET {', '.join(f'{k} = ?' for k in facts)} WHERE slug = ? AND number = ?",
            (*facts.values(), slug, number))
        await self.conn.commit()

    async def list_desk_runs(self, project_id: str, kinds: list[str]) -> list[dict]:
        """The project's sessions of these kinds, oldest first, with when each reported and last spoke."""
        cur = await self.conn.execute(
            "SELECT s.id, s.kind, s.title, s.status, s.working_dir, s.created_at, s.updated_at, "
            "(SELECT MAX(started_at) FROM tool_events e WHERE e.session_id = s.id AND e.ok = 1 "
            " AND e.tool LIKE 'report\\_%' ESCAPE '\\') AS reported_at, "
            "(SELECT MAX(created_at) FROM messages m WHERE m.session_id = s.id) AS last_at "
            f"FROM sessions s WHERE s.project_id = ? AND s.kind IN ({','.join('?' * len(kinds))}) "
            "ORDER BY s.created_at, s.rowid", (project_id, *kinds))
        return [dict(r) for r in await cur.fetchall()]

    async def desk_reports(self, session_ids: list[str]) -> dict[str, dict]:
        """Each session's report as its tool accepted it, from the last call that succeeded."""
        out: dict[str, dict] = {}
        for i in range(0, len(session_ids), 500):
            chunk = session_ids[i:i + 500]
            cur = await self.conn.execute(
                "SELECT session_id, result_json FROM tool_events WHERE ok = 1 AND tool LIKE 'report\\_%' ESCAPE '\\' "
                f"AND session_id IN ({','.join('?' * len(chunk))}) ORDER BY started_at, rowid", chunk)
            for r in await cur.fetchall():
                try:
                    report = json.loads(r["result_json"] or "{}").get("report")
                except (ValueError, AttributeError):
                    continue
                if isinstance(report, dict):
                    out[r["session_id"]] = report
        return out

    async def list_desk_issues(self, slug: str, state: str | None = None) -> list[dict]:
        if state is None:
            cur = await self.conn.execute(
                "SELECT * FROM issue_desk WHERE slug = ? ORDER BY number", (slug,))
        else:
            cur = await self.conn.execute(
                "SELECT * FROM issue_desk WHERE slug = ? AND state = ? ORDER BY number", (slug, state))
        return [dict(r) for r in await cur.fetchall()]

    # ---- the issue desk: deploys and hunts (steps 4–5) -------------------------------
    async def put_desk_deploy(self, *, id: str, project_id: str, folder: str, command: str, beta_url: str,
                              fingerprint: str, parts: list[str], confirmed_at: float,
                              state: str = "ok") -> None:
        import json as _json
        await self.conn.execute(
            "INSERT INTO desk_deploy (id, project_id, folder, command, beta_url, fingerprint, parts, state, "
            "confirmed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
            "folder = excluded.folder, command = excluded.command, beta_url = excluded.beta_url, "
            "fingerprint = excluded.fingerprint, parts = excluded.parts, state = excluded.state, "
            "confirmed_at = excluded.confirmed_at",
            (id, project_id, folder, command, beta_url, fingerprint, _json.dumps(list(parts or [])), state,
             confirmed_at))
        await self.conn.commit()

    async def list_desk_deploys(self, project_id: str) -> list[dict]:
        import json as _json
        cur = await self.conn.execute(
            "SELECT * FROM desk_deploy WHERE project_id = ? ORDER BY confirmed_at", (project_id,))
        out = []
        for r in await cur.fetchall():
            d = dict(r)
            try:
                d["parts"] = list(_json.loads(d.get("parts") or "[]"))
            except ValueError:
                d["parts"] = []
            out.append(d)
        return out

    async def delete_desk_deploy(self, id: str) -> None:
        await self.conn.execute("DELETE FROM desk_deploy WHERE id = ?", (id,))
        await self.conn.commit()

    async def set_desk_deploy_state(self, id: str, state: str) -> None:
        await self.conn.execute("UPDATE desk_deploy SET state = ? WHERE id = ?", (state, id))
        await self.conn.commit()

    async def add_deploy_run(self, *, id: str, deploy_id: str, started_at: float, commits: dict,
                             issues: list, state: str = "running") -> None:
        import json as _json
        await self.conn.execute(
            "INSERT INTO desk_deploy_run (id, deploy_id, started_at, commits, issues, state) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (id, deploy_id, started_at, _json.dumps(commits or {}), _json.dumps(issues or []), state))
        await self.conn.commit()

    _DEPLOY_RUN_FIELDS = ("ended_at", "exit_code", "tail", "state")

    async def finish_deploy_run(self, id: str, **fields) -> None:
        bad = set(fields) - set(self._DEPLOY_RUN_FIELDS)
        if bad:
            raise ValueError(f"unknown desk_deploy_run field(s): {sorted(bad)}")
        if fields:
            sets = ", ".join(f"{k} = ?" for k in fields)
            await self.conn.execute(f"UPDATE desk_deploy_run SET {sets} WHERE id = ?", (*fields.values(), id))
            await self.conn.commit()

    async def list_deploy_runs(self, deploy_id: str | None = None, state: str | None = None) -> list[dict]:
        import json as _json
        where, args = [], []
        if deploy_id is not None:
            where.append("deploy_id = ?"); args.append(deploy_id)
        if state is not None:
            where.append("state = ?"); args.append(state)
        sql = "SELECT * FROM desk_deploy_run" + (" WHERE " + " AND ".join(where) if where else "")
        cur = await self.conn.execute(sql + " ORDER BY started_at", tuple(args))
        out = []
        for r in await cur.fetchall():
            d = dict(r)
            for k, empty in (("commits", {}), ("issues", [])):
                try:
                    d[k] = _json.loads(d.get(k) or "null") or empty
                except ValueError:
                    d[k] = empty
            out.append(d)
        return out

    async def put_desk_hunt(self, slug: str, part: str, last_at: float, result: str) -> None:
        await self.conn.execute(
            "INSERT INTO desk_hunt (slug, part, last_at, result) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(slug, part) DO UPDATE SET last_at = excluded.last_at, result = excluded.result",
            (slug, part, last_at, result))
        await self.conn.commit()

    async def list_desk_hunts(self, slug: str) -> list[dict]:
        cur = await self.conn.execute("SELECT * FROM desk_hunt WHERE slug = ? ORDER BY part", (slug,))
        return [dict(r) for r in await cur.fetchall()]

    async def get_desk_setup(self, slug: str) -> dict | None:
        cur = await self.conn.execute("SELECT * FROM desk_setup WHERE slug = ?", (slug,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def put_desk_setup(self, slug: str, **fields) -> None:
        """Create the row or change only the fields given."""
        bad = set(fields) - {"state", "recipe", "proof", "why", "fingerprint", "session_id", "at"}
        if bad:
            raise ValueError(f"desk_setup has no {sorted(bad)}")
        await self.conn.execute("INSERT OR IGNORE INTO desk_setup (slug) VALUES (?)", (slug,))
        for k, v in fields.items():
            await self.conn.execute(f"UPDATE desk_setup SET {k} = ? WHERE slug = ?", (v, slug))
        await self.conn.commit()

    async def desk_instance_id(self) -> str:
        """This Glyph's id on GitHub claims — made once, kept. Several Glyphs may watch one repo."""
        have = await self.get_setting("desk_instance_id")
        if have:
            return have
        import uuid as _uuid
        made = _uuid.uuid4().hex
        await self.set_setting("desk_instance_id", made)
        return made

    async def set_github_default_branch(self, slug: str, branch: str) -> None:
        await self.conn.execute("UPDATE github_repos SET default_branch = ? WHERE slug = ?", (branch, slug))
        await self.conn.commit()

    async def set_github_repo_project(self, slug: str, project_id: str) -> None:
        await self.conn.execute(
            "UPDATE github_repos SET project_id = ? WHERE slug = ?", (project_id, slug))
        await self.conn.commit()

    # ---- autonomous watcher: dedup + baseline watermark ----
    async def is_github_issue_processed(self, slug: str, number: int) -> bool:
        cur = await self.conn.execute(
            "SELECT 1 FROM github_processed WHERE slug = ? AND number = ?", (slug, number))
        return (await cur.fetchone()) is not None

    async def mark_github_issue_processed(self, slug: str, number: int) -> None:
        await self.conn.execute(
            "INSERT OR IGNORE INTO github_processed (slug, number) VALUES (?, ?)", (slug, number))
        await self.conn.commit()

    async def is_repo_watched(self, slug: str) -> bool:
        cur = await self.conn.execute("SELECT 1 FROM github_watched WHERE slug = ?", (slug,))
        return (await cur.fetchone()) is not None

    async def mark_repo_watched(self, slug: str) -> None:
        await self.conn.execute(
            "INSERT OR IGNORE INTO github_watched (slug) VALUES (?)", (slug,))
        await self.conn.commit()

    async def get_github_reviewed(self, slug: str) -> float | None:
        cur = await self.conn.execute("SELECT at FROM github_reviewed WHERE slug = ?", (slug,))
        row = await cur.fetchone()
        return row["at"] if row else None

    async def set_github_reviewed(self, slug: str, at: float) -> None:
        await self.conn.execute(
            "INSERT OR REPLACE INTO github_reviewed (slug, at) VALUES (?, ?)", (slug, at))
        await self.conn.commit()

    async def get_github_repo(self, slug: str) -> dict | None:
        cur = await self.conn.execute("SELECT * FROM github_repos WHERE slug = ?", (slug,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def list_github_repos(self) -> list[dict]:
        cur = await self.conn.execute("SELECT * FROM github_repos ORDER BY added_at, slug")
        return [dict(r) for r in await cur.fetchall()]

    async def set_github_repo_policy(self, slug: str, push_policy: str) -> None:
        await self.conn.execute(
            "UPDATE github_repos SET push_policy = ? WHERE slug = ?", (push_policy, slug))
        await self.conn.commit()

    async def set_github_repo_synced(self, slug: str, when: str) -> None:
        await self.conn.execute(
            "UPDATE github_repos SET last_synced_at = ? WHERE slug = ?", (when, slug))
        await self.conn.commit()

    async def remove_github_repo(self, slug: str) -> None:
        await self.conn.execute("DELETE FROM github_repos WHERE slug = ?", (slug,))
        await self.conn.commit()

    async def purge_repo_state(self, slug: str, project_id: str) -> None:
        """Forget everything Glyph LEARNED about a repo, so re-adding it genuinely starts over.

        A repo's project id is derived from its slug (`github__<slug>`), so removing the repo row alone
        left the whole board, the learned outcomes, the autopilot/steward state and the issue watermarks
        behind — and re-adding the same repo resurrected them. This clears the DB side; the caller
        removes the project's data directory. The local clone is deliberately KEPT (it may hold
        uncommitted work).

        The project itself goes through `delete_project`, NOT a bare row delete: that cascade also
        removes the project's crons — orphaned schedules would otherwise keep firing agent runs against
        a project that no longer exists — along with its sessions, processes and notifications."""
        for sql, params in (
            ("DELETE FROM github_processed WHERE slug = ?", (slug,)),
            ("DELETE FROM github_watched WHERE slug = ?", (slug,)),
            ("DELETE FROM github_watched WHERE slug = ?", (f"desk:{slug}",)),
            ("DELETE FROM issue_desk WHERE slug = ?", (slug,)),
            ("DELETE FROM desk_hunt WHERE slug = ?", (slug,)),
            ("DELETE FROM desk_setup WHERE slug = ?", (slug,)),
            ("DELETE FROM github_reviewed WHERE slug = ?", (slug,)),
            ("DELETE FROM improve_autopilot WHERE project_id = ?", (project_id,)),
            ("DELETE FROM improve_config WHERE project_id = ?", (project_id,)),
            ("DELETE FROM project_steward WHERE project_id = ?", (project_id,)),
            ("DELETE FROM project_gauntlet WHERE project_id = ?", (project_id,)),
            ("DELETE FROM project_journeys WHERE project_id = ?", (project_id,)),
        ):
            await self.conn.execute(sql, params)
        await self.conn.commit()
        await self.delete_project(project_id)          # cascades sessions/crons/notifications/…

    # ---- notifications (inbox) --------------------------------------------
    async def add_notification(self, id, project_id, kind, title, body="",
                               session_id=None, area_id=None, source=""):
        await self.conn.execute(
            "INSERT INTO notification (id, project_id, kind, title, body, session_id, area_id, source) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (id, project_id, kind, title, body, session_id, area_id, source))
        await self.conn.commit()

    async def list_notifications(self, limit=100):
        cur = await self.conn.execute(
            "SELECT * FROM notification ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,))
        return [dict(r) for r in await cur.fetchall()]

    async def unread_count(self):
        cur = await self.conn.execute("SELECT COUNT(*) AS n FROM notification WHERE read=0")
        return (await cur.fetchone())["n"]

    async def mark_notification_read(self, id):
        await self.conn.execute("UPDATE notification SET read=1 WHERE id=?", (id,))
        await self.conn.commit()

    async def mark_all_notifications_read(self):
        await self.conn.execute("UPDATE notification SET read=1 WHERE read=0")
        await self.conn.commit()

    async def delete_notification(self, id):
        await self.conn.execute("DELETE FROM notification WHERE id=?", (id,))
        await self.conn.commit()

    # ---- processes ---------------------------------------------------------
    async def add_process(self, id, project_id, session_id, command, cwd, pid, log_path,
                          kind: str = "local", service: str = "") -> None:
        await self.conn.execute(
            "INSERT INTO process (id, project_id, session_id, command, cwd, pid, log_path, kind, service) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (id, project_id, session_id, command, cwd, pid, log_path, kind, service),
        )
        await self.conn.commit()

    async def set_process_status(self, id, status, exit_code=None) -> None:
        ended = "datetime('now')" if status != "running" else "ended_at"
        await self.conn.execute(
            f"UPDATE process SET status = ?, exit_code = ?, ended_at = {ended} WHERE id = ?",
            (status, exit_code, id),
        )
        await self.conn.commit()

    async def get_process(self, id) -> dict | None:
        cur = await self.conn.execute("SELECT * FROM process WHERE id = ?", (id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def list_processes(self, history_limit: int = 50) -> dict:
        run = await self.conn.execute(
            "SELECT * FROM process WHERE status = 'running' ORDER BY started_at, rowid")
        hist = await self.conn.execute(
            "SELECT * FROM process WHERE status != 'running' "
            "ORDER BY ended_at DESC, rowid DESC LIMIT ?", (history_limit,))
        return {"running": [dict(r) for r in await run.fetchall()],
                "history": [dict(r) for r in await hist.fetchall()]}

    async def delete_process(self, id) -> None:
        await self.conn.execute("DELETE FROM process WHERE id = ?", (id,))
        await self.conn.commit()

    #: Rows that are SUPPOSED to outlive a Glyph restart — a tmux session and its detached compose
    #: containers keep running while the server is down, which is the entire point of using them.
    #: Sweeping them as orphans and then re-adopting a coarse replacement loses the service identity
    #: that `environment_status` and `stop_environment` match on, so a live environment reads
    #: "stopped" and can never be stopped. Reconciliation for these is `adopt_sessions`' job: it asks
    #: tmux and docker what is actually up, instead of assuming everything died with us.
    OUTLIVING_KINDS = ("tmux", "compose")

    async def mark_orphan_sessions_stopped(self) -> int:
        """A session still marked `running` at startup belongs to a run that died with the server.

        Nothing else clears it: the queue is empty, no worker holds it, and the row goes on saying
        `running` forever while the UI shows it as active work. Observed as a session sitting
        "running" for two and a half hours across a restart, with zero tool calls, read as a hung
        run — it was dead and still claiming otherwise.

        The sibling `mark_orphan_processes_exited` has done this for processes since the beginning,
        with the same reasoning in its own comment. Only `running` is touched, so finished and idle
        sessions are left exactly as they are, and a second startup changes nothing."""
        cur = await self.conn.execute(
            "UPDATE sessions SET status = 'error' WHERE status = 'running'")
        await self.conn.commit()
        return cur.rowcount

    async def mark_orphan_processes_exited(self) -> int:
        marks = ",".join("?" * len(self.OUTLIVING_KINDS))
        cur = await self.conn.execute(
            "UPDATE process SET status = 'exited', ended_at = datetime('now') "
            f"WHERE status = 'running' AND COALESCE(kind, 'local') NOT IN ({marks})",
            self.OUTLIVING_KINDS)
        await self.conn.commit()
        return cur.rowcount

    # ---- session tokens (network-access auth) --------------------------------
    async def add_session_token(self, token: str, username: str, exp: int) -> None:
        await self.conn.execute(
            "INSERT INTO session_token (token, username, exp) VALUES (?, ?, ?)",
            (token, username, exp),
        )
        await self.conn.commit()

    async def list_session_tokens(self) -> list[dict]:
        cur = await self.conn.execute("SELECT * FROM session_token ORDER BY created_at, rowid")
        return [dict(r) for r in await cur.fetchall()]

    async def delete_session_token(self, token: str) -> None:
        await self.conn.execute("DELETE FROM session_token WHERE token = ?", (token,))
        await self.conn.commit()

    # ---- context calibration (per-model char→token ratio) --------------------
    async def get_ctx_calib(self) -> dict[str, float]:
        """Return all persisted model→factor entries as a plain dict."""
        # `ctx_calib_measured`, not `ctx_calib`: every factor in the old table was learned before streams
        # asked for usage, i.e. from Glyph's own char/4 fallback — Glyph measured against itself
        # (0.65 on oMLX where the server's counts say ~1.2). A new table rather than a one-shot wipe,
        # because an older checkout running against this database still writes the old one.
        cur = await self.conn.execute("SELECT model, factor FROM ctx_calib_measured")
        return {r["model"]: r["factor"] for r in await cur.fetchall()}

    async def set_ctx_calib(self, model: str, factor: float) -> None:
        """Upsert the calibration factor for *model*."""
        await self.conn.execute(
            "INSERT INTO ctx_calib_measured (model, factor) VALUES (?, ?) "
            "ON CONFLICT(model) DO UPDATE SET factor = excluded.factor",
            (model, factor),
        )
        await self.conn.commit()

    # ---- per-model-call metrics ---------------------------------------------
    async def log_prompt(self, prompt_id: str, session_id: str, kind: str, label: str,
                         delegation_id: str | None = None) -> None:
        """Record that a person was asked something. NEVER pass the answer — see `prompt_log`."""
        await self.conn.execute(
            "INSERT OR REPLACE INTO prompt_log (id, session_id, kind, label, delegation_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (prompt_id, session_id, kind, label, delegation_id))
        await self.conn.commit()

    async def settle_prompt(self, prompt_id: str, outcome: str) -> None:
        """How a prompt ended. Silent about an id it does not know: the caller settles whatever it
        asked, and a prompt from before this table existed must not break the run that answers it."""
        await self.conn.execute(
            "UPDATE prompt_log SET outcome = ?, settled_at = datetime('now') WHERE id = ?",
            (outcome, prompt_id))
        await self.conn.commit()

    async def prompts_for(self, session_id: str, limit: int = 2000) -> list[dict]:
        """Every question put to a person in this session, oldest first."""
        cur = await self.conn.execute(
            "SELECT * FROM prompt_log WHERE session_id = ? ORDER BY rowid LIMIT ?",
            (session_id, limit))
        return [dict(r) for r in await cur.fetchall()]

    async def add_turn_metric(self, *, session_id: str, delegation_id: str | None, model: str,
                              context_limit: int, estimate: int, calib: float,
                              prompt_tokens: int | None, completion_tokens: int,
                              wait_ms: int, gen_ms: int,
                              bill: list[dict] | None = None,
                              ttft_ms: int | None = None) -> None:
        """Record one model call. Keyword-only: eleven positional numbers in a row is how two of
        them end up swapped in a way no test would notice."""
        import uuid as _uuid
        await self.conn.execute(
            "INSERT INTO turn_metric (id, session_id, delegation_id, model, context_limit, "
            "estimate, calib, prompt_tokens, completion_tokens, wait_ms, gen_ms, bill, ttft_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (_uuid.uuid4().hex, session_id, delegation_id, model, context_limit, estimate,
             calib, prompt_tokens, completion_tokens, wait_ms, gen_ms,
             json.dumps(bill) if bill is not None else None, ttft_ms),
        )
        await self.conn.commit()

    async def set_session_context(self, session_id: str, body: dict, *, answered_user_id: str | None,
                                  covers_seq: int) -> None:
        """Replace the session's carried snapshot (agent/carried.py)."""
        await self.conn.execute(
            "INSERT INTO session_context (session_id, body, answered_user_id, covers_seq, updated_at) "
            "VALUES (?, ?, ?, ?, datetime('now')) ON CONFLICT(session_id) DO UPDATE SET "
            "body = excluded.body, answered_user_id = excluded.answered_user_id, "
            "covers_seq = excluded.covers_seq, updated_at = excluded.updated_at",
            (session_id, json.dumps(body, ensure_ascii=False), answered_user_id, int(covers_seq or 0)))
        await self.conn.commit()

    async def delete_session_context(self, session_id: str) -> None:
        """Forget the carried snapshot: the next history is rebuilt from the rows that remain."""
        await self.conn.execute("DELETE FROM session_context WHERE session_id = ?", (session_id,))
        await self.conn.commit()

    async def get_session_context(self, session_id: str) -> dict | None:
        """`{"body", "answered_user_id", "covers_seq", "updated_at"}`, or None when none was saved."""
        cur = await self.conn.execute(
            "SELECT body, answered_user_id, covers_seq, updated_at FROM session_context WHERE session_id = ?",
            (session_id,))
        row = await cur.fetchone()
        if row is None:
            return None
        return {"body": json.loads(row["body"]), "answered_user_id": row["answered_user_id"],
                "covers_seq": int(row["covers_seq"] or 0), "updated_at": row["updated_at"]}

    async def get_turn_metrics(self, session_id: str, limit: int = 2000) -> list[dict]:
        """Every model call in a session, oldest first. The id is a uuid4 hex, so ordering is by
        rowid — insertion order, which is the order the calls happened in."""
        cur = await self.conn.execute(
            "SELECT * FROM turn_metric WHERE session_id = ? ORDER BY rowid LIMIT ?",
            (session_id, limit))
        out = []
        for r in await cur.fetchall():
            row = dict(r)
            # `bill` is stored as JSON text; a reader gets the list back (or None: no bill, or a
            # row too damaged to read — never a string a caller would have to know to parse).
            try:
                row["bill"] = json.loads(row["bill"]) if row.get("bill") else None
            except (TypeError, ValueError):
                row["bill"] = None
            out.append(row)
        return out

    # ---- mcp secrets (token store for MCP server auth) -----------------------
    async def set_mcp_secret(self, token_ref: str, value: str) -> None:
        await self.conn.execute(
            "INSERT INTO mcp_secret (token_ref, value) VALUES (?, ?) "
            "ON CONFLICT(token_ref) DO UPDATE SET value = excluded.value",
            (token_ref, value),
        )
        await self.conn.commit()

    async def get_mcp_secret(self, token_ref: str) -> str | None:
        cur = await self.conn.execute(
            "SELECT value FROM mcp_secret WHERE token_ref = ?", (token_ref,))
        row = await cur.fetchone()
        return row["value"] if row else None

    async def delete_mcp_secret(self, token_ref: str) -> None:
        await self.conn.execute(
            "DELETE FROM mcp_secret WHERE token_ref = ?", (token_ref,))
        await self.conn.commit()

    # ---- improve loop: per-category autonomy config --------------------------
    async def get_improve_config(self, project_id: str) -> dict:
        from glyph.config import IMPROVE_CATEGORIES

        cur = await self.conn.execute(
            "SELECT category, level FROM improve_config WHERE project_id = ?", (project_id,))
        stored = {r["category"]: r["level"] for r in await cur.fetchall()}
        # Defaults for everything the board shows, then EVERY stored row on top. The old version
        # kept its own nine-name list and dropped any level stored outside it, so five of the
        # board's pills took the click and sprang back — including `health`, which a person sets to
        # `manual` to stop Glyph touching it, and which "Fix all" then dispatched anyway.
        cfg = {c: "propose" for c in IMPROVE_CATEGORIES}
        cfg.update(stored)
        return cfg

    async def set_improve_autonomy(self, project_id: str, category: str, level: str) -> None:
        await self.conn.execute(
            "INSERT INTO improve_config (project_id, category, level) VALUES (?, ?, ?) "
            "ON CONFLICT(project_id, category) DO UPDATE SET level = excluded.level",
            (project_id, category, level))
        await self.conn.commit()

    # ---- improve autopilot ------------------------------------------------
    async def get_autopilot(self, project_id: str) -> dict:
        cur = await self.conn.execute(
            "SELECT state, fixed, failed, branch, current_id, last_error, categories, delivery, "
            "work_branch "
            "FROM improve_autopilot "
            "WHERE project_id = ?", (project_id,))
        row = await cur.fetchone()
        if not row:
            return {"state": "off", "fixed": 0, "failed": 0, "branch": "", "current_id": None,
                    "last_error": "", "categories": None, "delivery": "branch", "work_branch": ""}
        d = dict(row)
        d["delivery"] = d.get("delivery") or "branch"
        # Tri-state: NULL/'' (never configured) → None = "all enabled" default; a stored JSON list is the
        # explicit set (including [] = "none", so unchecking everything really means run nothing).
        raw = d.get("categories")
        try:
            d["categories"] = json.loads(raw) if raw else None
        except (ValueError, TypeError):
            d["categories"] = None
        return d

    async def set_autopilot(self, project_id: str, **fields) -> None:
        """Upsert the given columns for a project's autopilot row. `categories` accepts a list (stored as
        JSON). Always stamps updated_at."""
        if "categories" in fields and not isinstance(fields["categories"], str):
            fields["categories"] = json.dumps(list(fields["categories"] or []))
        allowed = {"state", "fixed", "failed", "branch", "current_id", "last_error", "categories",
                   "delivery", "work_branch"}
        cols = {k: v for k, v in fields.items() if k in allowed}
        await self.conn.execute(
            "INSERT INTO improve_autopilot (project_id) VALUES (?) ON CONFLICT(project_id) DO NOTHING",
            (project_id,))
        if cols:
            sets = ", ".join(f"{k} = ?" for k in cols) + ", updated_at = datetime('now')"
            await self.conn.execute(
                f"UPDATE improve_autopilot SET {sets} WHERE project_id = ?",
                (*cols.values(), project_id))
        await self.conn.commit()

    async def reset_running_autopilots(self) -> None:
        """On startup no controller task is alive, so any row left 'running'/'idle' is stale → 'paused'.
        Autonomous work never silently resumes across a restart; the user presses play again."""
        await self.conn.execute(
            "UPDATE improve_autopilot SET state = 'paused' WHERE state IN ('running', 'idle')")
        await self.conn.commit()

    # --- steward: durable per-project ownership charter + cadence ---
    async def get_steward(self, project_id: str) -> dict:
        cur = await self.conn.execute(
            "SELECT enabled, cadence, charter, last_shift_at, next_shift_at FROM project_steward "
            "WHERE project_id = ?", (project_id,))
        row = await cur.fetchone()
        if not row:
            return {"enabled": False, "cadence": "off", "charter": "", "last_shift_at": 0, "next_shift_at": 0}
        d = dict(row)
        d["enabled"] = bool(d["enabled"])
        return d

    _GAUNTLET_COLS = ("enabled", "reference_kind", "reference_value", "tier", "max_rounds",
                      "reference_note")

    async def get_gauntlet(self, project_id: str) -> dict:
        cur = await self.conn.execute(
            f"SELECT {', '.join(self._GAUNTLET_COLS)} FROM project_gauntlet WHERE project_id = ?",
            (project_id,))
        row = await cur.fetchone()
        if not row:
            return {"enabled": False, "reference_kind": "", "reference_value": "", "tier": "",
                    "max_rounds": 3, "reference_note": ""}
        d = dict(row)
        d["enabled"] = bool(d["enabled"])
        d["max_rounds"] = int(d["max_rounds"] or 3)
        return d

    async def set_gauntlet(self, project_id: str, **fields) -> None:
        cols = {k: (int(v) if k in ("enabled", "max_rounds") else v)
                for k, v in fields.items() if k in self._GAUNTLET_COLS}
        await self.conn.execute(
            "INSERT INTO project_gauntlet (project_id) VALUES (?) ON CONFLICT(project_id) DO NOTHING",
            (project_id,))
        if cols:
            sets = ", ".join(f"{k} = ?" for k in cols)
            await self.conn.execute(
                f"UPDATE project_gauntlet SET {sets} WHERE project_id = ?", (*cols.values(), project_id))
        await self.conn.commit()

    # "enabled" used to gate the autonomous shift's own journey run — the switch Task 8 removes,
    # because no project could ever discover it in time to turn it on. The column stays in the
    # table (an unused default-0 `INTEGER`, harmless) so no migration has to reach back and drop
    # it; this tuple, and every reader below, simply stop naming it.
    _JOURNEY_COLS = ("surface_name", "account")

    async def get_journeys(self, project_id: str) -> dict:
        cur = await self.conn.execute(
            f"SELECT {', '.join(self._JOURNEY_COLS)} FROM project_journeys WHERE project_id = ?",
            (project_id,))
        row = await cur.fetchone()
        if not row:
            return {"surface_name": "", "account": ""}
        return dict(row)

    async def set_journeys(self, project_id: str, **fields) -> None:
        cols = {k: v for k, v in fields.items() if k in self._JOURNEY_COLS}
        await self.conn.execute(
            "INSERT INTO project_journeys (project_id) VALUES (?) ON CONFLICT(project_id) DO NOTHING",
            (project_id,))
        if cols:
            sets = ", ".join(f"{k} = ?" for k in cols)
            await self.conn.execute(
                f"UPDATE project_journeys SET {sets} WHERE project_id = ?", (*cols.values(), project_id))
        await self.conn.commit()

    async def set_steward(self, project_id: str, **fields) -> None:
        allowed = {"enabled", "cadence", "charter", "last_shift_at", "next_shift_at"}
        cols = {k: (int(v) if k == "enabled" else v) for k, v in fields.items() if k in allowed}
        await self.conn.execute(
            "INSERT INTO project_steward (project_id) VALUES (?) ON CONFLICT(project_id) DO NOTHING",
            (project_id,))
        if cols:
            sets = ", ".join(f"{k} = ?" for k in cols)
            await self.conn.execute(
                f"UPDATE project_steward SET {sets} WHERE project_id = ?", (*cols.values(), project_id))
        await self.conn.commit()

    async def list_enabled_stewards(self) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT project_id, cadence, charter, last_shift_at, next_shift_at FROM project_steward "
            "WHERE enabled = 1")
        return [dict(r) for r in await cur.fetchall()]

    async def close(self) -> None:
        await self.conn.close()
