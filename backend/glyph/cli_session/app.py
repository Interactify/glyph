"""The inline session: `glyph` with no arguments (spec §4).

It is a client of the running Glyph server, like the web app: REST to send a message and stop a
turn, `/ws` for the events. It runs inline in the terminal, never full-screen, so scrollback stays.

- The PROJECT is the one whose root, or one of whose parts, holds the cwd. The deepest match wins,
  and a part match sends the session into that part. `-p` names a project explicitly and wins over
  the cwd. With neither, one project is used as it is, and several are offered as an inline choice.
- The SESSION is created by the first message, and titled by it. Opening `glyph` and leaving leaves
  no empty session behind. `--resume` and `/resume` continue an earlier one; `/new` starts another.
- The SCREEN has one owner at a time. The header is painted before anything else is imported. It
  goes to scrollback before the first prompt, so rich's Live and prompt_toolkit never share the
  cursor. While a turn runs, the Renderer owns the screen: a Live region holds the streaming block
  and the working line, spinners turn on a ~10 Hz tick, and no prompt is shown. When the turn ends,
  the Live region goes and the `›` prompt returns with the status line under it.
- KEYS: Enter sends, Alt+Enter / Shift+Enter / Ctrl+J start a new line. Esc, or Ctrl+C once, stops
  a running turn through the server's stop endpoint; a second Ctrl+C leaves. At the prompt, Ctrl+C
  twice or Ctrl+D on an empty line leaves. Keys typed during a turn wait for the next prompt.
  Ctrl+O prints the last tool call in full (`/expand <n>`: the n-th most recent): at the prompt
  above it, with what was typed left as it was; during a turn above the live region.
- COMMANDS are the registry in commands.py: a line `/<name> [argument words]` runs one, and the
  prompt completes both the names and each command's argument.
- A PIPE (stdin or stdout not a terminal) gets plain lines: one message per input line, each sent
  when the last turn is over, no colour and no Live.
- EVENTS of other sessions are dropped where they arrive: this terminal shows its own session, and
  holds nothing of anyone else's while the prompt waits.

An event that arrives while the prompt has the screen waits until the prompt is done. The exception
is a run of this session that starts elsewhere (the web app, a plan's next round), or a question it
asks: it takes the screen from the prompt, and whatever was half typed comes back with the prompt.

QUESTIONS the agent asks (clarify, approval, password — prompts.py) are answered inline while the
turn runs. A question takes the screen from the Live region: the working line pauses under it, and
the events that arrive meanwhile wait until it is answered. Several are asked one after the other.
A question goes away without an answer when it is withdrawn, answered elsewhere (the web app; the
server's pending list is polled while it waits), or when its run ends. Esc or Ctrl+C on a question
stops the run, as they do during the turn. On resume, and when the event stream comes back, the
session's pending questions are fetched, so one asked while the CLI was closed is still shown.

BLOCKED TASKS (a plan task's decision card, `/plan` in plan.py) are not questions: nothing awaits
them — the run records the block and goes on (server._apply_task_decision). So a card never takes
the screen. It is said as one warn line, `! <task> is blocked — /plan blocked to answer`, wherever
it arrives (during a run, which keeps streaming; at the prompt; on resume), once per card until the
server resolves it. `/plan blocked` opens the open cards from the server's pending list and asks
them one after the other; Esc there only closes a card (nothing is stopped).

BRANCH CARDS (a sub-agent's branch that did not land — `branch_conflict`, branches.py) follow the
same rule: nothing awaits them (agent/approval.py), so one is said as one warn line,
`! Landing conflict: <task> — /branches to answer`, wherever it arrives, once until the server
resolves it (`branch_conflict_resolved`). `/branches` asks the open ones.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable

from rich.console import Console
from rich.text import Text

from glyph.cli_session import commands, prompts
from glyph.cli_session.commands import COMMANDS
from glyph.cli_session.header import HeaderInfo, header_info, plan_progress, strip_credentials
from glyph.cli_session.prompts import BLOCKED, CONFLICT, PROMPT_EVENTS, Answer, Ask, Chooser
from glyph.cli_session.render import Renderer
from glyph.cli_session.theme import load_theme, theme_ids

if TYPE_CHECKING:
    import asyncio

# The commands that work, in commands.py's registry: only those appear in completion and /help.
KEYS = (
    ("enter", "send"),
    ("alt+enter · shift+enter", "new line"),
    ("esc · ctrl+c", "stop a running turn"),
    ("ctrl+o", "the last tool call in full"),
    ("ctrl+c twice · ctrl+d", "leave"),
    ("?", "this help, on an empty prompt"),
)
# Everything the loop says, in one place (the chrome is English; the agent answers in the
# person's own language).
SAY = {
    "unreachable": "Backend not reachable at {base}. Start it with:  glyph serve",
    "no_projects": "There are no projects yet. Create one in the app, or:  glyph projects new NAME",
    "unknown_project": "No project named {name!r}. Projects: {names}",
    "pick_project": "No project holds this folder. Which one?",
    "new_project_here": "New project for this folder — {name}  (recommended)",
    "created_project": "new project · {name}  ({root})",
    "project_failed": "Could not create the project: {error}",
    "pass_project": "No project holds this folder. Pass one with  -p NAME  (projects: {names})",
    "unknown_session": "No session {ref!r} in {project}.",
    "pick_session": "Resume which session?",
    "resumed": "Resumed · {title}",
    "new": "New session · {title}",
    "no_sessions": "No sessions in {project} yet.",
    "stopping": "Stopping…",
    "to_plan": "Sent to the running plan — it will pick it up at its next step.",
    "unqueuing": "Taking it out of the queue…",
    "unqueued": "Taken out of the queue — it will not run.",
    "started": "It has already started — press Esc again to stop it.",
    "stop_sent": "Stop requested.",
    "nothing_to_stop": "No session yet — nothing to stop.",
    "again": "Press Ctrl+C again to exit.",
    "unknown_command": "Unknown command {name} — /help lists what there is.",
    "no_theme": "No theme named {name}. Themes: {ids}",
    "theme": "Theme · {name}",
    "no_stream": "No event stream from the server — the message was not sent.",
    "stream_lost": "Lost the server's event stream — reconnecting…",
    "stream_back": "Reconnected.",
    "failed": "{what} failed: {error}",
    "maybe_sent": ("No clear answer from the server: {error}. It may have taken the message — look "
                   "for a reply here before you send it again."),
    "resume_hint": "Resume this session with:  glyph --resume {sid}",
    "project": "project · {name}",
    "gone": "no longer asked",
    "elsewhere": "answered elsewhere",
    "no_password_here": "A password is asked for — answer it in a terminal (glyph) or the app.",
    "answering": "Answering",
    "stream_cannot": "The event stream cannot start: {error}",
    "stream_failed": "The server's event stream failed: {error}",
    "event_failed": "Showing a {type} event failed: {error}",
    "no_calls": "No tool calls yet",
    "no_call": "No tool call {n} — /expand 1–{k}",
    "expand_usage": "/expand takes a number: 1 is the most recent call",
    "no_plan": "No plan in this session.",
    "plan_usage": "/plan {usage}",
    "plan_started": "Plan started",
    "plan_queued": "This plan is already queued to run",
    "run_anyway": "The plan review found problems. Continue planning, or run the plan anyway?",
    "continuing": "Continuing the build",
    "review_clean": "Plan review · no problems",
    "no_blocked": "No task is waiting for a decision.",
    "blocked_notice": "{title} is blocked — /plan blocked to answer",
    # a branch card (branches.py), in the web's words (Actions.tsx, store/conflicts.ts)
    "conflict_notice": "{title}: {what} — /branches to answer",
    "no_conflicts": "No sub-agent branch is waiting for an answer.",
    "branch_still_open": "still open — /branches",
    "still_open": "still open — /plan blocked",
    "breaking_down": "Breaking down {title}…",
    "broken_down": "{title} broken down into {n} tasks",
    "card_broken_down": "{title} broken down",
    "split_nothing": "{title} was not broken down — no subtasks were made",
    "reset_done": "{title} is back in line",
    "pick_reset": "Put which task back in line?",
    "pick_split": "Break down which task?",
    "nothing_to_reset": "No task to reset — only a blocked, done or running one can be.",
    "nothing_to_split": "No task to break down — only a todo or blocked one without subtasks can be.",
    "no_task": "No task {n} — /plan lists 1–{k}",
    "list_first": "/plan first — its numbers pick the task",
    "cannot_reset": "{title} cannot be reset: it is {status} (only blocked, done or in progress)",
    "cannot_split": "{title} cannot be broken down: only a todo or blocked task without "
                    "subtasks can be",
    "improve_usage": "/improve {usage}",
    "no_proposals": "No proposals yet",
    "all_landed": "Everything on this board has landed — /improve all",
    "all_set_aside": "Nothing is waiting for you — {n} set aside — /improve all",
    "improve_hidden": "{hidden} — /improve all",
    "improve_first": "/improve first — its numbers pick the proposal",
    "reading_board": "Reading the board…",
    # the board's own controls (improve_actions.py, autopilot.py), in the web's words
    "swept_row": "Swept  {piles} — /improve clear <category> [part]",
    "scanning": "Scanning…",
    "no_category": "No category {name} — {names}",
    "sweep_usage": "/improve sweep [category] [part] — {names}",
    "clear_usage": "/improve clear <category> [part] — {names}",
    "nothing_to_sweep": "Nothing on the board to sweep — only a bugfix or security pile can be",
    "sweep_which": "Sweep which pile?",
    "autopilot_usage": "/autopilot {usage}",
    "ship_usage": "/autopilot ship on|off",
    "pause_first": "pause autopilot first",
    "no_ap_branch": "The autopilot has no branch yet — nothing to {what}",
    "ap_github_only": "Only a GitHub project can ship per fix",
    "ap_use_pr": "This is a GitHub project — /autopilot pr opens its branch as a PR",
    "ap_use_merge": "This is not a GitHub project — /autopilot merge merges its branch",
    "commit_message": "Commit message",
    "task_gone": "{title} is no longer waiting",
    "no_proposal": "No proposal {n} — /improve lists 1–{k}",
    "off_the_board": "{title} is no longer on the board",
    "decide": "What should happen to it?",
    "why": "Why? (optional)",
    "dismissed": "{title} · dismissed",
    "set_aside": "{title} · set aside (not now)",
    "needs_manual": "Needs a human: {error}",
    "started_fix": "Fix started",
    "started_plan": "Planning",
    "started_plan_already": "The plan",
    "started_explore": "Investigating",
    "session_started": "{what} · session {sid}",
    "open_session": "Open that session?",
    "opened": "Opened · {title}",
    # /model and /servers (models.py)
    "inherits": "inherits {model}",
    "one_model": " · one model for everything",
    "inherits_main": "inherits the main model",
    "no_role": "No role {role} — {roles}",
    "asking_models": "Asking {names} for their models…",
    "asking_model": "Asking {names} for its models…",
    "no_answer": "{name} did not answer within {s} s",
    "no_answer_at_all": "no answer",
    "one_model_only": "One model runs every role — turn off “Use one model for everything” in "
                      "the app's Settings to choose one",
    "pick_model": "Which model should {role} use?",
    "type_model": "Model name (a model on another server: <server id>::<model>)",
    "setting_model": "Setting the {role} model",
    "model_set": "{role} · {model}",
    "key": "key {mask}",
    "no_key": "no key",
    "servers_in_app": "/servers add, edit <name>, remove <name>, test <name> — keys are typed "
                      "masked and never shown.",
    "servers_usage": "/servers {usage}",
    # adding, editing and removing a server (servers.py), in the Settings card's words
    # (SettingsPanel.tsx:575-600, 199-217; store/settings.ts:316)
    "server_name": "Server name",
    "server_name_hint": "Name, e.g. Mac Studio",
    "server_address": "Address (OpenAI-compatible /v1)",
    "server_address_hint": "http://192.168.1.20:8000/v1",
    "server_key": "API key (optional)",
    "server_base_url": "Base URL (OpenAI-compatible /v1)",
    "server_key_primary": "API key (optional — local servers ignore it)",
    "field_base_url": "Base URL · {value}",
    "key_needed": "Type the new key — or Esc to cancel; nothing is saved without it",
    "not_saved": "Nothing was changed on {name}",
    "server_parallel": "Parallel calls",
    "server_parallel_hint": "How many requests this server takes at once — 1 for LM Studio/Ollama; "
                            "vLLM: its MAX_NUM_SEQS",
    "parallel_range": "Parallel calls is a whole number from 1 to 16",
    "key_in_terminal": "A key is typed in a terminal (glyph) or the app — none was sent",
    "adding_server": "Adding the server",
    "changing_server": "Changing {name}",
    "removing_server": "Removing {name}",
    "added_server": "Added · {name}",
    "changed_server": "Saved · {name}",
    "removed_server": "Removed · {name}",
    "models_found": "{name} · {n} models found",
    "edit_what": "Change what on {name}?",
    "field_name": "Name · {value}",
    "field_address": "Address · {value}",
    "field_key": "API key · {value}",
    "field_parallel": "Parallel calls · {value}",
    "key_stored": "stored",
    "key_none": "none",
    "key_what": "A key is stored.",
    "key_was_for": "The stored key was saved for {host}.",
    "remove_q": "Remove server {name}?",
    "roles_on_it": "{roles} {verb} on it and will move to the primary",
    "primary_stays": "The primary server cannot be removed — its address and key are the "
                     "connection",
    "edit_usage": "/servers edit <name> — {ids}",
    "remove_usage": "/servers remove <name> — {ids}",
    "test_usage": "/servers test <name> — {ids}",
    "no_server": "No server {name} — {ids}",
    "server_ok": "{name} · ok · {n} model{s}",
    "slots": "{n} slot{s}",
    "keep_inheriting": "Keep inheriting {model}",
    "reading_servers": "Reading the servers…",
    # session actions, the session's switches, the next message's toggles (commands.py)
    "no_session": "No session yet — send a message first.",
    "rename_usage": "/rename <title>",
    "renamed": "Renamed · {title}",
    "pinned": "Pinned · {title}",
    "unpinned": "Unpinned · {title}",
    # the web's confirm, verbatim (ProjectSidebar.tsx:178-179)
    "delete_q": "Delete \"{title}\"? The session and its history will be permanently "
                "removed.",
    "deleted": "Deleted · {title}",
    "no_session_open": "No session open — the next message starts a new one.",
    "pick_any_project": "Which project?",
    "on_off_usage": "{name} on|off",
    # the composer toggles' own words (ConversationPane.tsx:594-613)
    "approve_on": "Approve all · on — python/shell runs without asking in this session",
    "approve_off": "Approve all · off — risky calls require approval",
    "plan_on": "Plan mode · on — the agent writes a task tree first and asks before it starts",
    "plan_off": "Plan mode · off — the agent acts directly",
    "think_usage": "/think <level> — inherit, {levels}",
    "think_set": "Messages in this session think at {level}",
    "think_inherit": "Messages in this session inherit their thinking level",
    "verify_on": "Work in this session is verified independently before it is done",
    "verify_off": "Work in this session is marked done without independent verification",
    "research_usage": "/research <question>",
    "not_a_choice": "Not a choice — nothing was chosen, and that line is read as itself.",
}
DEPTH = "grundig"           # deep research depth, the composer default (ConversationPane.tsx:149)
HELP_COLUMN = 24            # /help's usage column; a longer usage takes a line of its own
TICK_SECONDS = 0.1          # spinners and held-back tokens, while a turn runs
FLUSH_SECONDS = 0.05        # a lone ESC is an ESC once nothing follows it this soon
CONNECT_SECONDS = 5.0       # how long a send waits for the event stream
RESUME_TAIL = 4             # the conversation lines shown on resume
POLL_SECONDS = 2.0          # how often a waiting question checks it was not answered elsewhere
STOP_GRACE_SECONDS = 3.0    # leaving waits this long for a stop already on its way
_ACTIVE = ("queued", "running")


# ---- options, paths, first paint ------------------------------------------------------------
@dataclass(frozen=True)
class Options:
    project: str | None = None
    resume: str | None = None
    theme: str | None = None


def parse_args(argv: list[str]) -> Options:
    p = argparse.ArgumentParser(prog="glyph", description="The inline Glyph session.")
    p.add_argument("-p", "--project", help="the project (id or name) — default: the one holding "
                                             "this folder")
    p.add_argument("--resume", metavar="SESSION", help="continue a session (id or id prefix)")
    p.add_argument("--theme", help="a theme id (default: the app's theme)")
    a = p.parse_args(argv)
    return Options(project=a.project, resume=a.resume, theme=a.theme)


def history_path() -> Path:
    """The prompt's history, in the person's config dir (never ~/.glyph, which is the server's)."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "glyph" / "history"


def first_paint(console: Console, options: Options) -> Renderer:
    """The header, before the network, prompt and asyncio stacks are imported (spec §4: first
    paint < 150 ms). It paints `…` until the server answers."""
    renderer = Renderer(console, theme=load_theme(options.theme))
    renderer.show_header(HeaderInfo())
    return renderer


def slash_completions(text: str, *, app: Any = None,
                      themes_dir: Path | None = None) -> list[tuple[str, str]]:
    """(completion, help) for what has been typed: command names at the start of the line, then
    the command's own values for the word being typed (commands.py). Without an app (a test, a
    caller outside the loop) the completers see only `themes_dir`."""
    if app is None:
        from types import SimpleNamespace

        app = SimpleNamespace(themes_dir=themes_dir)
    return COMMANDS.completions(app, text)


# ---- the server -------------------------------------------------------------------------------
class Api:
    """The few REST calls the session makes. `transport` is for tests (httpx.MockTransport)."""

    def __init__(self, base: str, *, transport: Any = None, timeout: float = 15.0) -> None:
        import httpx

        self.base = base
        self._c = httpx.AsyncClient(base_url=base, transport=transport, timeout=timeout)

    async def get(self, path: str, *, timeout: float | None = None) -> Any:
        kw: dict = {"timeout": timeout} if timeout is not None else {}
        r = await self._c.get(path, **kw)
        r.raise_for_status()
        return r.json()

    async def put(self, path: str, body: dict) -> Any:
        r = await self._c.put(path, json=body)
        r.raise_for_status()
        return r.json()

    async def patch(self, path: str, body: dict) -> Any:
        r = await self._c.patch(path, json=body)
        r.raise_for_status()
        return r.json()

    async def delete(self, path: str) -> Any:
        r = await self._c.delete(path)
        r.raise_for_status()
        try:
            return r.json()
        except ValueError:
            return None

    async def post(self, path: str, body: dict | None = None, *,
                   timeout: float | None = None, accept: tuple[int, ...] = ()) -> Any:
        """POST, raising on a non-2xx answer — except a status in `accept`, whose JSON body is
        returned as an answer (a branch card's busy 409 carries what to say)."""
        kw: dict = {"timeout": timeout} if timeout is not None else {}
        r = await self._c.post(path, json=body, **kw) if body is not None \
            else await self._c.post(path, **kw)
        if r.status_code not in accept:
            r.raise_for_status()
        try:
            return r.json()
        except ValueError:
            return None

    async def aclose(self) -> None:
        await self._c.aclose()


def ws_events(url: str) -> Callable[[], Any]:
    """The server's `/ws` stream as an async context manager of decoded events."""
    @asynccontextmanager
    async def connect() -> AsyncIterator[AsyncIterator[dict]]:
        from websockets.asyncio.client import connect as ws_connect

        async with ws_connect(url, max_size=None) as ws:
            async def events() -> AsyncIterator[dict]:
                async for raw in ws:
                    try:
                        ev = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(ev, dict):
                        yield ev
            yield events()
    return connect


def _contains(root: str, path: str) -> bool:
    return bool(root) and (path == root or path.startswith(root.rstrip(os.sep) + os.sep))


def _real(p: str | None) -> str:
    return os.path.realpath(os.path.expanduser(p)) if p else ""


def _one_line(s: str, n: int = 60) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


# ---- the loop ----------------------------------------------------------------------------------
class SessionApp:
    SAY = SAY                          # for the commands in their own modules (plan.py)

    def __init__(self, *, renderer: Renderer, api: Api, connect: Callable[[], Any],
                 options: Options, cwd: str, history: Path | None, interactive: bool,
                 pt_input: Any = None, pt_output: Any = None, lines: Any = None,
                 themes_dir: Path | None = None) -> None:
        self.renderer = renderer
        self.console = renderer.console
        self.api = api
        self.connect = connect
        self.options = options
        self.cwd = _real(cwd)
        self.history = history
        self.interactive = interactive
        self.themes_dir = themes_dir
        self._pt_input = pt_input
        self._pt_output = pt_output
        self._lines = lines
        self.mode = "startup"          # startup | prompt | idle | turn | asking
        self.choosing = False
        self.project: dict | None = None
        self.part_id: str | None = None
        self.session_id: str | None = None
        self.title = ""
        self._projects: list[dict] = []
        self._parts: dict[str, list[dict]] = {}
        self._settings: dict = {}
        # server id → (running, queued) model calls, as the server reports them (GET
        # /api/model-servers/load, then each `llm_queue` event); None = an older server that
        # does not report them — the meters then count this session's own sub-agents
        self._load: dict[str, tuple[int, int]] | None = None
        self._load_seq = 0             # llm_queue events applied: a read older than one is dropped
        self._backlog: list[dict] = []
        self._tasks: set = set()
        self._connected = None         # asyncio.Event, made inside the loop
        self._turn_done = None
        self._stopping = False
        self._quit = False
        self._prompt = None            # the PromptSession, once made
        self._draft = ""               # what was half typed when a run took the screen
        self._flush_handle = None
        self._stream_lost = False
        self._follow = False           # the session was resumed mid-run: follow it as a turn
        self._startup_ticker = None
        self._asks: list[dict] = []    # the agent's questions still to ask, in order
        self._asked: set[str] = set()  # every question id seen (a live event and /pending agree)
        self._asker = None             # the task asking them
        self._can_ask = False          # the turn's key reader is attached (the widget goes on top)
        self._asking_id = ""
        self._asking_type = ""         # a blocked card is not awaited: the run's end leaves it
        # blocked cards said and not yet resolved (id → its session): said once
        self._blocked_said: dict[str, str] = {}
        # branch cards said and not yet resolved (id → its session): said once, as blocked cards
        self._conflict_said: dict[str, str] = {}
        self._chooser: Chooser | None = None
        self._picker: Chooser | None = None    # a list the person opened (`_choose`)
        self._refused = False          # the last question was refused (Esc), not taken away
        self._plan_rows: list = []     # the last `/plan` listing: its numbers pick a task
        self._plan_rows_session: str | None = None
        self._improve_rows: list = []  # the last `/improve` listing: its numbers pick a proposal
        self._improve_rows_project: str | None = None
        self._improve_github = False   # the last board read's `github` (completion: merge or pr)
        # The session's record as the server last served it (a row of GET …/sessions, or a
        # switch's own answer): the ONE place the status line's approve-all / plan-mode come from.
        self._record: dict = {}
        # The composer's choices per session (`/think`, `/verify`), as the web keeps them
        # (redesign store/composer.ts `bySession`): session id → the tasks POST's own fields,
        # "" before a session exists. They stick until changed; a choice made in one session never
        # rides into another, and going back to a session finds its choices where they were.
        self._choices: dict[str, dict] = {}
        self._frozen = ("", "")        # the live region as it was when the question came
        self._plain_lines = None       # a pipe's input lines (an answer is the next one)
        self._pushed_back: list = []   # a line a pipe's choice did not take: read next, as itself
        self._stop_task = None         # the stop POST, which leaving lets finish
        # A turn ends only on evidence about its OWN run. `_turn_id` names the turn. `_turn_live`:
        # the server has accepted its message (or it follows a run already going), so a status
        # read from now on is about this run. `_turn_seen_run`: this run showed itself on the
        # stream (queued / running / run_started) — before that, an end is the previous run's tail.
        self._turn_id = 0
        self._turn_live = False
        self._turn_seen_run = False
        self._presend = False          # replaying events that predate this turn's message
        # Accepted but waiting in the server's queue behind a run in progress: no `queued` event
        # comes for it (engine._enqueue_reserved), only `running` / run_started when it is taken.
        self._queued = False
        self._turn_running = False     # this turn's run has started (running / run_started)
        self._event_errors: set[str] = set()   # each rendering failure is said once

    # ---- run ---------------------------------------------------------------------------------
    async def run(self) -> int:
        import asyncio

        self._connected = asyncio.Event()
        self._startup_ticker = self._spawn(self._tick_while_starting())
        try:
            code = await self._startup()
            if code or self._quit:
                return code
            if self.interactive:
                await self._prompt_loop()
            else:
                await self._plain_loop()
            return 0
        finally:
            stop = self._stop_task
            if stop is not None and not stop.done():
                # ^C^C in one read: the first asked the server to stop; leaving must not cancel it
                await asyncio.wait({stop}, timeout=STOP_GRACE_SECONDS)
            for t in list(self._tasks):
                t.cancel()
            self.renderer.close()
            if self.interactive and self.session_id and self.mode != "startup":
                self.console.print(Text(SAY["resume_hint"].format(sid=self.session_id[:8]),
                                        style=self.renderer.theme.style("dim")))
            await self.api.aclose()

    def _spawn(self, coro) -> "asyncio.Task":
        import asyncio

        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _tick_while_starting(self) -> None:
        import asyncio

        while True:                    # the wordmark's colour steps while the server answers
            await asyncio.sleep(TICK_SECONDS)
            self.renderer.tick()

    # ---- startup -------------------------------------------------------------------------------
    async def _startup(self) -> int:
        import asyncio
        import httpx

        try:
            self._settings, self._projects, _ = await asyncio.gather(
                self.api.get("/api/settings"), self.api.get("/api/projects"),
                self._refresh_load())
        except httpx.TransportError:
            return self._fail(SAY["unreachable"].format(base=self.api.base), 1)
        except httpx.HTTPError as e:
            return self._fail(SAY["failed"].format(what="Reading the server", error=e), 1)
        self._settings = self._settings if isinstance(self._settings, dict) else {}
        self._projects = [p for p in self._projects or [] if isinstance(p, dict) and p.get("id")]

        async def parts(pid: str) -> list[dict]:
            try:
                return (await self.api.get(f"/api/projects/{pid}/parts")).get("parts") or []
            except (httpx.HTTPError, AttributeError):
                return []
        found = await asyncio.gather(*(parts(p["id"]) for p in self._projects))
        self._parts = {p["id"]: rows for p, rows in zip(self._projects, found)}

        ui_theme = self._settings.get("ui_theme")
        if not self.options.theme and isinstance(ui_theme, str) and ui_theme in \
                theme_ids(self.themes_dir):
            self.renderer.set_theme(load_theme(ui_theme, themes_dir=self.themes_dir))

        self._spawn(self._read_events())

        if self.options.project:
            project = self._named_project(self.options.project)
            if project is None:
                names = ", ".join(p.get("name", p["id"]) for p in self._projects)
                return self._fail(SAY["unknown_project"].format(name=self.options.project,
                                                                names=names), 2)
            self._use_project(project, None)
        else:
            # A folder no project holds is asked about below — even with one project, or none: that
            # one project is somewhere else, and "this folder is a new project" is the likelier truth.
            project, part = self._project_for_cwd()
            if project is not None:
                self._use_project(project, part)

        if self.options.resume:
            code = await self._resume_flag(self.options.resume)
            if code:
                return code
        if self.project is not None:
            self._update_header()
        self._startup_ticker.cancel()       # the wordmark's colour cycle ends here
        self.renderer.commit_header()       # scrollback, before any prompt takes the screen

        if self.project is None:            # no project holds the cwd
            names = ", ".join(p.get("name", p["id"]) for p in self._projects)
            if not self.interactive:
                return self._fail(SAY["pass_project"].format(names=names) if self._projects
                                  else SAY["no_projects"], 2)
            here = os.path.realpath(self.cwd)
            new_name = os.path.basename(here) or here
            # The first choice — and the recommended one — is the folder the person is standing in.
            i = await self._choose(SAY["pick_project"],
                                   [SAY["new_project_here"].format(name=new_name)]
                                   + [p.get("name") or p["id"] for p in self._projects])
            if i is None:                   # refused: there is nothing to open, so leave
                self._quit = True
                return 0
            if i == 0:
                # server.create_project — the same request the app's "New project" makes.
                try:
                    created = await self.api.post("/api/projects", {
                        "name": new_name, "role": "", "root_dir": here})
                except Exception as exc:  # noqa: BLE001 — said, not raised: the session can't open
                    return self._fail(SAY["project_failed"].format(error=exc), 1)
                self._projects.append(created)
                self._use_project(created, None)
                self._note(SAY["created_project"].format(name=new_name, root=here))
            else:
                self._use_project(self._projects[i - 1], None)
                self._note(SAY["project"].format(
                    name=self.project.get("name") or self.project["id"]))
            self._update_header()
        if self.session_id:
            await self._show_resumed()
        self.mode = "idle"
        return 0

    def _fail(self, message: str, code: int) -> int:
        self.renderer.close()
        print(strip_credentials(message), file=sys.stderr)
        return code

    def _named_project(self, ref: str) -> dict | None:
        ref_l = ref.casefold()
        for p in self._projects:
            if p["id"] == ref or str(p.get("name") or "").casefold() == ref_l:
                return p
        prefixed = [p for p in self._projects if p["id"].startswith(ref)]
        return prefixed[0] if len(prefixed) == 1 else None

    def _project_for_cwd(self) -> tuple[dict | None, str | None]:
        """The project (and part) whose folder holds the cwd; the deepest folder wins."""
        best: tuple[int, dict | None, str | None] = (-1, None, None)
        for p in self._projects:
            candidates = [(_real(p.get("root_dir")), None)]
            candidates += [(_real(part.get("root_dir")), part.get("id"))
                           for part in self._parts.get(p["id"], [])]
            for root, part_id in candidates:
                if _contains(root, self.cwd) and len(root) > best[0]:
                    best = (len(root), p, part_id)
        return best[1], best[2]

    def _use_project(self, project: dict, part_id: str | None) -> None:
        self.project, self.part_id = project, part_id

    def _update_header(self) -> None:
        pid = self.project["id"] if self.project else ""
        self.renderer.update_header(header_info(self._settings, self.project,
                                                self._parts.get(pid, [])))

    async def _refresh_settings(self) -> dict:
        """Read `GET /api/settings` again into the ONE cache the header, the status line's slot
        meter, `/model` and `/servers` all read — so none of them fetches its own copy."""
        fresh = await self.api.get("/api/settings")
        if isinstance(fresh, dict):
            if bool(fresh.get("verify_before_done")) != bool(
                    self._settings.get("verify_before_done")):
                # The Settings default changed: it wins everywhere again, as the web's composer
                # follows it (redesign store/composer.ts followVerifyDefault).
                for chosen in self._choices.values():
                    chosen.pop("verify", None)
            self._settings = fresh
            self._update_header()
            self._show_marks()
        return self._settings

    async def _refresh_load(self) -> dict[str, tuple[int, int]] | None:
        """Read each server's in-flight model calls (`GET /api/model-servers/load`). An older
        server has no such route (404), and any failure leaves the counts unknown (None): the
        meters then show what B2 showed, never a count the server did not give. Never raises."""
        import httpx

        seen = self._load_seq
        try:
            data = await self.api.get("/api/model-servers/load")
            rows = data.get("servers") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                raise ValueError("no servers")
            load: dict[str, tuple[int, int]] | None = {
                str(r["id"]): (int(r.get("running") or 0), int(r.get("queued") or 0))
                for r in rows if isinstance(r, dict) and r.get("id")}
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            load = None
        if self._load_seq != seen:
            # an `llm_queue` event came while this read was on its way: it is the newer word
            return self._load
        self._load = load
        self.renderer.set_load(self._load)
        return self._load

    def _apply_llm_queue(self, calls: Any) -> None:
        """A server-wide `llm_queue` event: every in-flight model call, each naming its server.
        The counts are rebuilt from it — a server with no call in it is (0, 0). An older server's
        event names no server: it changes nothing. Nothing is said; a meter moves."""
        if not isinstance(calls, list) or not all(isinstance(c, dict) and "server" in c
                                                  for c in calls):
            return
        if not calls and self._load is None:
            return                  # nothing in it says the server reports a load at all
        load: dict[str, list[int]] = {sid: [0, 0] for sid in self._load or {}}
        for c in calls:
            n = load.setdefault(str(c.get("server") or ""), [0, 0])
            n[0 if c.get("state") == "running" else 1] += 1
        self._load = {sid: (r, q) for sid, (r, q) in load.items()}
        self._load_seq += 1
        self.renderer.set_load(self._load)
        prompt = self._prompt
        if prompt is not None and getattr(prompt, "app", None) is not None \
                and prompt.app.is_running:
            prompt.app.invalidate()             # the status line under the prompt redraws

    @asynccontextmanager
    async def _busy(self, text: str) -> AsyncIterator[None]:
        """A spinner line under the scrollback while a command waits on something slow (a
        server's model list); gone before anything else takes the screen. A pipe gets nothing."""
        if not self.interactive:
            yield
            return
        self.renderer.set_busy(text)
        ticker = self._spawn(self._tick_while_working())
        try:
            yield
        finally:
            ticker.cancel()
            self.renderer.set_busy(None)

    # ---- sessions ------------------------------------------------------------------------------
    async def _sessions(self, pid: str) -> list[dict]:
        rows = await self.api.get(f"/api/projects/{pid}/sessions")
        rows = [s for s in rows or [] if isinstance(s, dict) and s.get("id")]
        if self.session_id and self.project and pid == self.project["id"]:
            # every read of the list is a fresh read of this session's record: a switch turned
            # on in the web app shows here at the next one
            mine = next((r for r in rows if r["id"] == self.session_id), None)
            if mine is not None:
                self._record = dict(mine)
                self._show_marks()
        return rows

    def _show_marks(self) -> None:
        """The status line's pills, from the record and the armed fields — never kept apart."""
        self.renderer.set_switches(bool(self._record.get("auto_approve")),
                                   bool(self._record.get("plan_mode")))
        self.renderer.set_choices(self._choices.get(self.session_id or "", {}))

    def _leave_session(self) -> None:
        """No session open (the one open was deleted, or another project was chosen): the next
        message starts a new one."""
        self.session_id = None
        self.title = ""
        self._record = {}
        self._choices.pop("", None)      # no session open: nothing chosen for the next one yet
        self._follow = False
        self.renderer.switch_session(None)
        self._show_marks()

    @staticmethod
    def _match_session(rows: list[dict], ref: str, *, by_number: bool = True) -> dict | None:
        """A session by its number in `/sessions` (1 = the latest), its id, or a unique prefix."""
        if by_number and ref.isdigit() and len(ref) < 4 and 1 <= int(ref) <= len(rows):
            return rows[int(ref) - 1]
        exact = [s for s in rows if s["id"] == ref]
        if exact:
            return exact[0]
        prefixed = [s for s in rows if s["id"].startswith(ref)]
        return prefixed[0] if len(prefixed) == 1 else None

    async def _resume_flag(self, ref: str) -> int:
        """`--resume`: the session in this project, else in whichever project has it."""
        import asyncio
        import httpx

        order = ([self.project] if self.project else []) + \
            [p for p in self._projects if p is not self.project]
        try:
            found = await asyncio.gather(*(self._sessions(p["id"]) for p in order))
        except httpx.HTTPError as e:
            return self._fail(SAY["failed"].format(what="Listing sessions", error=e), 1)
        for project, rows in zip(order, found):
            hit = self._match_session(rows, ref, by_number=False)
            if hit is not None:
                if project is not self.project:
                    self._use_project(project, None)
                self._switch(hit)
                return 0
        name = self.project.get("name") if self.project else "any project"
        return self._fail(SAY["unknown_session"].format(ref=ref, project=name), 2)

    def _switch(self, session: dict) -> None:
        self.session_id = session["id"]
        self.title = str(session.get("title") or "")
        self._follow = session.get("status") in _ACTIVE
        self._record = dict(session)
        self.renderer.switch_session(self.session_id)
        self._show_marks()
        self._spawn(self._fetch_plan(self.session_id))
        self._spawn(self._fetch_pending(self.session_id))

    async def _show_resumed(self) -> None:
        """The tail of the conversation being resumed — the person's words, the answers and the
        run's own failures (an `error` row, said as the live run_error said it), never the other
        UI-only rows (thought/note/learned) or a sub-agent's."""
        import httpx

        self._note(SAY["resumed"].format(title=self.title or self.session_id[:8]))
        try:
            rows = await self.api.get(f"/api/sessions/{self.session_id}/messages")
        except httpx.HTTPError:
            return
        said = [m for m in rows or [] if isinstance(m, dict) and m.get("role") in
                ("user", "assistant", "error") and not m.get("delegation_id")
                and str(m.get("content") or "").strip()]
        for m in said[-RESUME_TAIL:]:
            if m["role"] == "user":
                self.renderer.user(str(m["content"]))
            elif m["role"] == "error":
                self.renderer.failure(str(m["content"]))   # the line only: no run is ending now
            else:
                self.renderer.handle({"type": "assistant_message_complete",
                                      "content": str(m["content"])})
        self.renderer.close()

    async def _fetch_plan(self, sid: str) -> None:
        try:
            data = await self.api.get(f"/api/sessions/{sid}/blueprint")
        except Exception:        # the status line's plan is a nicety; a failed read leaves it out
            return
        if sid == self.session_id and isinstance(data, dict):
            from glyph.cli_session.plan import plan_holds

            nodes = [n for n in data.get("nodes") or [] if isinstance(n, dict)]
            record = data.get("plan") if isinstance(data.get("plan"), dict) else {}
            self.renderer.set_plan(*plan_progress(nodes), holds=plan_holds(nodes, 0, record))

    async def _fetch_pending(self, sid: str) -> None:
        """The session's questions still waiting — asked while the CLI was closed, or while the
        event stream was down. They arrive as the events they were."""
        try:
            data = await self.api.get(f"/api/sessions/{sid}/pending")
        except Exception:        # an older server, or a blip: live events still bring new ones
            return
        pending = [p for p in (data or {}).get("pending") or [] if isinstance(p, dict)] \
            if isinstance(data, dict) else []
        # A blocked or branch card of this session said earlier and no longer pending was resolved
        # while this terminal did not see it (the stream was down, another session was open): the
        # same id raised again is a new card, and is said.
        for kind, said in ((BLOCKED, self._blocked_said), (CONFLICT, self._conflict_said)):
            still = {str(p.get("id") or "") for p in pending if p.get("type") == kind}
            for cid, owner in list(said.items()):
                if owner == sid and cid not in still:
                    said.pop(cid, None)
        for p in pending:
            if p.get("type") in (*PROMPT_EVENTS, BLOCKED, CONFLICT) and sid == self.session_id:
                self._receive({**p, "session_id": p.get("session_id") or sid})

    # ---- events ---------------------------------------------------------------------------------
    async def _read_events(self) -> None:
        """The `/ws` stream, reconnected with a growing pause when the CONNECTION fails. Anything
        else is said plainly and is never "reconnecting": a refused handshake (said once, then
        retried quietly — the server may come back right), a stream that cannot start at all (an
        import that fails: said, and not retried), and an event that fails to render (said once;
        the stream goes on, so the events after it still arrive)."""
        import asyncio

        try:
            from websockets.exceptions import ConnectionClosed, WebSocketException
            closed: tuple = (ConnectionClosed,)
            protocol: tuple = (WebSocketException,)
        except ImportError:
            closed = protocol = ()
        lost = (OSError, EOFError, asyncio.TimeoutError, *closed)
        delay = 0.5
        said = ""
        while True:
            entered = False
            try:
                async with self.connect() as stream:
                    entered = True
                    self._connected.set()
                    delay, said = 0.5, ""
                    if self._stream_lost:
                        self._stream_lost = False
                        self._receive({"type": "notice", "message": SAY["stream_back"],
                                       "_local": True})
                        # the calls that ended (or a server that restarted) while the stream was
                        # down sent events nobody read: the meters must not go on showing them
                        self._spawn(self._refresh_load())
                        if self.session_id:
                            # a question asked, or the run's end, while the stream was down
                            self._spawn(self._fetch_pending(self.session_id))
                            self._spawn(self._check_status(self.session_id))
                    async for ev in stream:
                        self._receive(ev)
            except asyncio.CancelledError:
                raise
            except lost:
                pass
            except Exception as e:
                self._connected.clear()
                if not entered and not isinstance(e, protocol):
                    # the connect itself cannot work (an import that fails): say so, stop
                    self._error(SAY["stream_cannot"].format(error=f"{type(e).__name__}: {e}"))
                    return
                # a refused handshake, or a failure after a good connect: said once, retried
                if str(e) != said:
                    said = str(e)
                    self._error(SAY["stream_failed"].format(error=e))
                await asyncio.sleep(delay)
                delay = min(delay * 2, 10.0)
                continue
            self._connected.clear()
            if not self._stream_lost:
                self._stream_lost = True
                self._arrive({"type": "notice", "message": SAY["stream_lost"], "_local": True})
            await asyncio.sleep(delay)
            delay = min(delay * 2, 10.0)

    def _receive(self, ev: dict) -> None:
        try:
            self._arrive(ev)
        except Exception as e:
            key = f"{ev.get('type')}: {e}"
            if key not in self._event_errors:
                self._event_errors.add(key)
                self._error(SAY["event_failed"].format(type=ev.get("type"), error=e))

    async def _check_status(self, sid: str) -> None:
        """The server's word on whether the session still runs. Its end event can be lost (the
        stream was down; a stop on a run that had already ended emits nothing), and a turn that
        waits only on events would then wait for ever.

        The answer belongs to the turn that asked, and only to one whose message the server had
        already accepted when it asked. With no such turn there is nothing to end (a reconnect
        at the idle prompt), and a status read before the message was accepted is the previous
        run's (the server writes `queued` inside the POST): it must never end the next turn."""
        turn = self._turn_id
        if not self._turn_live or self._turn_done is None or self._turn_done.is_set():
            return
        try:
            rows = await self._sessions(self.project["id"])
        except Exception:
            return
        if turn != self._turn_id or self._turn_done is None or self._turn_done.is_set():
            return
        row = next((r for r in rows if r["id"] == sid), None)
        status = row.get("status") if row is not None else "missing"
        if status not in _ACTIVE:
            self._receive({"type": "session_status", "session_id": sid, "status": status,
                           "_checked": True})

    def _ours(self, ev: dict) -> bool:
        return bool(self.session_id) and ev.get("session_id") == self.session_id

    def _starts_our_run(self, ev: dict) -> bool:
        """A run of this session starting, or asking the person something: either takes the
        screen from the prompt."""
        if not self._ours(ev):
            return False
        t = ev.get("type")
        return (t == "run_started" and not ev.get("delegation_id")) or t in PROMPT_EVENTS

    def _ends_our_run(self, ev: dict) -> bool:
        if not self._ours(ev) or ev.get("delegation_id"):
            return False
        t = ev.get("type")
        return t in ("run_finished", "run_error") or (
            t == "session_status" and ev.get("status") not in _ACTIVE)

    def _arrive(self, ev: dict) -> None:
        if ev.get("type") == "llm_queue":
            # server-wide, and never a line: the meters move, at once, whoever has the screen
            self._apply_llm_queue(ev.get("calls"))
            return
        sid = ev.get("session_id")
        if (sid and sid != self.session_id) or (not sid and not ev.get("_local")):
            return      # another session's, or a server-wide broadcast: not this terminal's
        if self.mode == "turn" or (not self.interactive and self.mode != "startup"):
            self._dispatch(ev)
            return
        self._backlog.append(ev)        # the prompt, the startup or a question has the screen
        if self.mode == "prompt" and (self._starts_our_run(ev) or self._blocked_at_prompt(ev)
                                      or self._conflict_at_prompt(ev)):
            self._take_screen_from_prompt()
        elif self.mode == "asking":
            if ev.get("type") in ("prompt_withdrawn", "blocked_task_resolved",
                                  "branch_conflict_resolved") \
                    and ev.get("id") == self._asking_id:
                self._withdraw(SAY["gone"])
            elif self._ends_our_run(ev) and self._asking_type not in (BLOCKED, CONFLICT):
                # a card is not awaited: the run ending leaves its question standing
                self._withdraw(SAY["gone"])

    def _blocked_at_prompt(self, ev: dict) -> bool:
        """A blocked card for this session that will be said: above the prompt at once, not at
        the next Enter. One already said is said again only when it was resolved in between — a
        resolution still waiting in the backlog, ahead of it, counts."""
        if ev.get("type") != BLOCKED or not self._ours(ev):
            return False
        bid = str(ev.get("id") or "")
        return bid not in self._blocked_said or any(
            e.get("type") == "blocked_task_resolved" and e.get("id") == bid
            for e in self._backlog)

    def _conflict_at_prompt(self, ev: dict) -> bool:
        """A branch card for this session that will be said: above the prompt at once, as a
        blocked card is (`_blocked_at_prompt`)."""
        if ev.get("type") != CONFLICT or not self._ours(ev):
            return False
        cid = str(ev.get("id") or "")
        return cid not in self._conflict_said or any(
            e.get("type") == "branch_conflict_resolved" and e.get("id") == cid
            for e in self._backlog)

    def _dispatch(self, ev: dict) -> None:
        t = ev.get("type")
        if t == _SAID:                  # a line of the loop's own that waited for the screen
            self._print_line(ev["message"], ev["kind"])
            return
        if t == CONFLICT:
            if self._ours(ev):
                self._conflict_arrived(ev)
            return
        if t == "branch_conflict_resolved":
            # answered (here, in the app, or by a retry that landed): the same card raised again
            # is said again
            self._conflict_said.pop(str(ev.get("id") or ""), None)
            return
        if t in PROMPT_EVENTS:
            if self._ours(ev):
                self._enqueue(ev)
            return
        if t == BLOCKED:
            if self._ours(ev):
                self._blocked_arrived(ev)
            return
        if t in ("prompt_withdrawn", "blocked_task_resolved"):
            self._asks = [a for a in self._asks if a.get("id") != ev.get("id")]
            if t == "blocked_task_resolved":
                # resolved: the same task blocking again comes back under this id, and is said
                self._blocked_said.pop(str(ev.get("id") or ""), None)
            return
        ours = self._ours(ev) and not ev.get("delegation_id")
        try:
            self.renderer.handle(ev)
        finally:
            # An end ends the turn even when it could not be drawn: a turn stranded on a
            # rendering error would wait for ever.
            if ours and (t in ("run_finished", "run_error") or (
                    t == "session_status" and ev.get("status") not in _ACTIVE)):
                self._turn_ends(ev)
            elif ours and not self._presend and (t == "run_started" or (
                    t == "session_status" and ev.get("status") in _ACTIVE)):
                self._turn_seen_run = True
                if t == "run_started" or ev.get("status") == "running":
                    self._turn_running = True
                    if self._queued:
                        self._queued = False
                        self.renderer.set_queued(False)
        if not ours:
            return
        if t == "blueprint_updated":
            self._spawn(self._fetch_plan(self.session_id))
        elif t == "session_renamed":
            self.title = str(ev.get("title") or self.title)

    def _turn_ends(self, ev: dict) -> None:
        """The run's end (an end event, or a status that is no longer queued or running). It ends
        the turn only when it is about this turn's run: on the stream, only once this run has
        shown itself (the server says `queued` for every message it accepts; what is replayed
        from before the message was sent never counts as that) — an end before that is the
        previous run's tail, however late it arrives. A status this turn read after its message
        was accepted (`_check_status`) is about this run by construction."""
        if self._turn_done is None:
            return
        if not (self._turn_seen_run or ev.get("_checked")):
            return
        try:
            if ev.get("type") == "session_status" and self.renderer.working:
                # A task stopped while queued, or a run whose end event was lost, ends only in
                # its status. The renderer must not go on showing it as working.
                self.renderer.handle({"type": "run_finished", "session_id": self.session_id})
        finally:
            self._end_turn()

    def _end_turn(self) -> None:
        if self._turn_done is not None:
            self._turn_done.set()

    def _drain(self) -> bool:
        """Show what arrived while the prompt had the screen. True when a run of this session
        started in it — the loop then follows that run as a turn."""
        backlog, self._backlog = self._backlog, []
        if self._follow:
            # Resumed while it runs: its run_started went by before we came. The session's status
            # says it is working, so the working line says so too.
            self._follow = False
            self._backlog = [{"type": "run_started", "session_id": self.session_id,
                              "task": self.title}] + backlog
            return True
        started = any(self._starts_our_run(ev) for ev in backlog)
        if started:
            self._backlog = backlog          # the turn replays them, run_started included
            return True
        for ev in backlog:
            self._dispatch(ev)
        self.renderer.close()                # nothing may stay live under the prompt
        return False

    # ---- a turn ---------------------------------------------------------------------------------
    async def _turn(self, text: str | None, fields: dict | None = None) -> None:
        """One turn: `text` sent (with `fields` on its request — `/research`'s deep research), or
        a run already going followed (`text` None)."""
        import asyncio

        self.mode = "turn"
        self._turn_done = asyncio.Event()
        self._turn_id += 1
        # A turn that follows a run (started elsewhere, or resumed mid-run) is live at once; a new
        # message's turn is live only when the server has accepted it.
        self._turn_live = self._turn_seen_run = self._turn_running = text is None
        self._queued = False
        self._stopping = False
        backlog, self._backlog = self._backlog, []
        self._presend = text is not None       # what came before the message cannot end its turn
        try:
            for ev in backlog:
                self._receive(ev)
        finally:
            self._presend = False
        keys = ExitStack()
        ticker = None
        try:
            if text is not None and not await self._send(text, fields):
                return
            ticker = self._spawn(self._tick_while_working())
            if self.interactive:
                self._attach_keys(keys)
            # Only now: a widget that attached to the keys BEFORE the turn's reader would have
            # them taken from under it.
            self._can_ask = True
            self._ask_next()
            await self._turn_done.wait()
        finally:
            self._can_ask = False
            await self._done_asking()
            keys.close()
            if self._flush_handle is not None:
                self._flush_handle.cancel()
                self._flush_handle = None
            if ticker is not None:
                ticker.cancel()
            self._turn_done = None
            self._turn_live = self._turn_seen_run = self._turn_running = False
            if self._queued:
                self._queued = False
                self.renderer.set_queued(False)
            self.mode = "idle"               # the prompt loop's _drain takes the Live region away

    async def _tick_while_working(self) -> None:
        import asyncio

        while True:
            await asyncio.sleep(TICK_SECONDS)
            self.renderer.tick()

    def _message_body(self, text: str, fields: dict | None = None) -> dict:
        """A message as the web composer sends it (api.ts enqueueTask, from ConversationPane's
        submit): the session's think level ("" = inherit), deep research off (a caller's `fields`
        turn it on for one message: `/research`), the default depth, verify as chosen here — else
        the Settings default `verify_before_done` (ConversationPane.tsx:125, 152) — and no
        attachments."""
        chosen = self._choices.get(self.session_id or "", {})
        verify = chosen["verify"] if "verify" in chosen else \
            bool(self._settings.get("verify_before_done", False))
        return {"text": text, "reasoning_effort": chosen.get("reasoning_effort", ""),
                "deep_research": False, "depth": DEPTH, "verify": verify, "attachments": [],
                **(fields or {})}

    async def _send(self, text: str, fields: dict | None = None) -> bool:
        """POST the message, with the session's choices on it as the web composer sends them
        (`_message_body`), and the caller's `fields` (`/research`'s deep research) on this one."""
        import asyncio
        import httpx

        self.renderer.user(text)

        def failed(message: str) -> bool:
            self._error(message)
            self._draft = text                 # the next prompt starts with what was typed
            return False

        created_sid: str | None = None
        created_choices: dict | None = None

        async def rollback() -> None:
            """Remove a session created for a message the server did not accept.

            Forget it locally even if the cleanup request cannot reach the server: the next
            message must never silently adopt an empty conversation from the failed send.
            """
            if created_sid is None:
                return
            try:
                await self.api.delete(f"/api/sessions/{created_sid}")
            except Exception:  # noqa: BLE001 — cleanup is best-effort; local rollback is not
                pass
            self._choices.pop(created_sid, None)
            if self.session_id == created_sid:
                self._leave_session()
                if created_choices:
                    # The choice was made before any conversation existed; put it back for the
                    # replacement session rather than losing it with the failed one.
                    self._choices[""] = created_choices
                    self._show_marks()

        # The stream first: a session is created only for a message that can go out, so a
        # failed send leaves no empty session behind.
        try:
            async with asyncio.timeout(CONNECT_SECONDS):  # not wait_for: 3.11 can drop a cancel
                await self._connected.wait()
        except TimeoutError:
            return failed(SAY["no_stream"])
        if self.session_id is None:
            body: dict = {"title": _one_line(text)}
            if self.part_id:
                body["part_id"] = self.part_id
            try:
                row = await self.api.post(f"/api/projects/{self.project['id']}/sessions", body)
            except httpx.HTTPError as e:
                return failed(SAY["failed"].format(what="Creating the session", error=e))
            if not isinstance(row, dict) or not row.get("id"):
                return failed(SAY["failed"].format(what="Creating the session",
                                                   error=_refusal(row) or "no session came back"))
            # what was chosen before the first message is this session's: it is the same choice
            created_sid = row["id"]
            created_choices = self._choices.pop("", {})
            self._choices[created_sid] = created_choices
            self._switch(row)
        body = self._message_body(text, fields)
        try:
            answer = await self.api.post(f"/api/sessions/{self.session_id}/tasks", body)
        except httpx.HTTPError as e:
            if not _never_taken(e):    # its run may be going: the conversation stays
                return failed(SAY["maybe_sent"].format(error=e or type(e).__name__))
            await rollback()
            return failed(SAY["failed"].format(what="Sending", error=e))
        refused = _refusal(answer)
        if refused:           # 200 {"ok": false}: nothing will run, so no turn waits on it
            await rollback()
            return failed(SAY["failed"].format(what="Sending", error=refused))
        if isinstance(answer, dict) and answer.get("answered_during_run") is True:
            # A running PLAN keeps it for its next task boundary (engine.say_to_running_plan):
            # no run of its own and no event, ever — so no turn waits on it, and nothing to stop.
            self._note(SAY["to_plan"])
            return False
        self._turn_live = True               # a status read from now on is about this message's run
        if not self._turn_running:
            # Accepted, not started: behind a run in progress it shows nothing until it is taken.
            self._queued = True
            self.renderer.set_queued(True)
        return True

    # ---- the agent's questions -------------------------------------------------------------------
    def _enqueue(self, ev: dict) -> None:
        qid = str(ev.get("id") or "")
        if not qid or qid in self._asked:
            return
        self._asked.add(qid)
        if ev.get("type") == "password_requested" and not self.interactive:
            # a pipe never reads a password: it says so where the question came, in order
            self.renderer.say([Text(ln) for ln in prompts.plain_lines(prompts.password_ask(ev))]
                              + [Text(SAY["no_password_here"])], "notice")
            return
        self._asks.append(ev)
        self._ask_next()

    def _blocked_arrived(self, ev: dict) -> None:
        """A plan task blocked. Nothing awaits its card, so it never takes the screen: one warn
        line, wherever it comes (a followed run streams on under it), once per card until the
        server resolves it — the stream and a re-read /pending bring the same one. `/plan blocked`
        opens it."""
        bid = str(ev.get("id") or "")
        if not bid or bid == self._asking_id or bid in self._blocked_said:
            return
        self._blocked_said[bid] = str(ev.get("session_id") or self.session_id or "")
        self._say(SAY["blocked_notice"].format(title=ev.get("title") or ev.get("task_id")), "warn")

    def _conflict_arrived(self, ev: dict) -> None:
        """A sub-agent's branch did not land. Nothing awaits its card, so it never takes the
        screen: one warn line with the web's title, once per card until the server resolves it.
        `/branches` answers it."""
        cid = str(ev.get("id") or "")
        if not cid or cid == self._asking_id or cid in self._conflict_said:
            return
        self._conflict_said[cid] = str(ev.get("session_id") or self.session_id or "")
        self._say(SAY["conflict_notice"].format(title=prompts.conflict_title(ev),
                                                what=ev.get("task") or ev.get("branch") or ""),
                  "warn")

    def _drop_asks(self) -> None:
        """Nothing more is asked in this turn."""
        self._asks = []

    def _ask_next(self) -> None:
        """Start asking, when there is something to ask and a turn to ask it in."""
        if not self._asks or not self._can_ask or self._turn_done is None \
                or self._turn_done.is_set():
            return
        if self._asker is None or self._asker.done():
            self._asker = self._spawn(self._ask_all())

    async def _ask_all(self) -> None:
        while self._asks and self._turn_done is not None and not self._turn_done.is_set():
            ev = self._asks.pop(0)
            if self.interactive:
                await self._ask_inline(ev)
            else:
                await self._ask(ev)
        if self._turn_done is None or self._turn_done.is_set() or self._stopping:
            self._drop_asks()

    async def _done_asking(self) -> None:
        """The turn is over: nothing more is asked in it. A pipe's asker may be waiting for a line
        that never comes; an inline one has finished by now (the turn ends only between
        questions — a run that ends while one is up withdraws it first)."""
        import asyncio

        self._drop_asks()
        asker, self._asker = self._asker, None
        if asker is None or asker.done():
            return
        chooser = self._chooser
        if not self.interactive or (chooser is not None and not chooser.withdrawable):
            asker.cancel()          # a pipe's read, or what to do instead as the app shuts down
        else:
            self._withdraw(SAY["gone"])
        await asyncio.wait({asker})

    async def _ask_inline(self, ev: dict) -> None:
        if self._flush_handle is not None:         # the turn's key reader lets go of the keys
            self._flush_handle.cancel()
            self._flush_handle = None
        self.mode = "asking"
        self._asking_id = str(ev.get("id") or "")
        self._asking_type = str(ev.get("type") or "")
        self._frozen = self.renderer.pause()
        try:
            await self._ask(ev)
        finally:
            self._asking_id = self._asking_type = ""
            self._chooser = None
            self.renderer.resume()
            self.mode = "turn"
            backlog, self._backlog = self._backlog, []
            for later in backlog:                   # what arrived while it asked, in order
                self._dispatch(later)

    async def _ask(self, ev: dict) -> None:
        t, qid = ev.get("type"), str(ev.get("id") or "")
        if t == "clarify_requested":
            asks = prompts.clarify_asks(ev)
            answers: list[Answer] = []
            for ask in asks:
                a = await self._answer_of(ask)
                if a is None:
                    return
                answers.append(a)
            await self._reply(f"/api/clarify/{qid}",
                              {"answer": prompts.clarify_answer(ev, asks, answers)})
        elif t == "approval_requested":
            a = await self._answer_of(prompts.approval_ask(ev))
            if a is None:
                return
            yes = a.index == 0
            await self._reply(f"/api/approvals/{qid}", {"approved": yes})
            if yes:
                return
            instead = a.text
            if not instead and self.interactive:    # denied first; then what to do instead
                b = await self._answer_of(prompts.instead_ask(), withdrawable=False)
                instead = b.text if b is not None else ""
            if instead:
                self.renderer.user(instead)
                await self._reply(f"/api/sessions/{self.session_id}/tasks",
                                  self._message_body(instead))
        elif t == "app_access_requested":
            a = await self._answer_of(prompts.app_access_ask(ev))
            if a is not None:
                await self._reply(f"/api/approvals/{qid}", {"approved": a.index == 0})
        elif t == "password_requested":             # inline only (see _enqueue)
            a = await self._answer_of(prompts.password_ask(ev))
            if a is not None:
                await self._reply(f"/api/passwords/{qid}", {"password": a.text})

    async def _split(self, node: dict) -> None:
        """`/plan split`: POST …/tasks/{node}/decompose (engine.decompose_node) — a model call, so
        it goes on behind the prompt and says how it went."""
        title = str(node.get("title") or node["id"])
        self._note(SAY["breaking_down"].format(title=title))
        work = self._decompose(f"/api/sessions/{self.session_id}/tasks/{node['id']}/decompose",
                               None, None, title)
        if self.interactive:
            self._spawn(work)
        else:
            await work

    async def _decompose(self, path: str, body: dict | None, done: str | None,
                         title: str) -> None:
        import httpx

        from glyph.cli_session.plan import DECOMPOSE_SECONDS

        what = SAY["breaking_down"].format(title=title).rstrip("…")
        try:
            answer = await self.api.post(path, body, timeout=DECOMPOSE_SECONDS)
        except httpx.HTTPError as e:
            self._error(SAY["failed"].format(what=what, error=e))
            return
        refused = _refusal(answer)
        if refused:
            self._error(SAY["failed"].format(what=what, error=refused))
            return
        n = answer.get("children") if isinstance(answer, dict) else None
        if n == 0 and not isinstance(n, bool):
            # the server said yes and made nothing: never read as "broken down"
            self._say(SAY["split_nothing"].format(title=title), "warn")
            return
        self._note(done or (SAY["broken_down"].format(title=title, n=n) if n
                            else SAY["card_broken_down"].format(title=title)))

    async def _blocked_command(self) -> None:
        """`/plan blocked`: the session's open cards, re-read from the server's pending list (the
        one resume and a reconnect read questions from), asked one after the other. Esc on one
        leaves it and the rest open."""
        if not self.session_id:
            self._note(SAY["no_plan"])
            return
        sid = self.session_id
        data = await self.api.get(f"/api/sessions/{sid}/pending")
        # The server scopes the list to the session (approvals.pending(session_id)); the check on
        # each card's own session is the web's too (BlueprintPanel.tsx:285) — two trees share ids.
        cards = [p for p in (data or {}).get("pending") or [] if isinstance(p, dict)
                 and p.get("type") == BLOCKED and (p.get("session_id") or sid) == sid
                 and p.get("id")] if isinstance(data, dict) else []
        if not cards:
            self._note(SAY["no_blocked"])
            return
        for ev in cards:
            if self.interactive:
                self.mode = "asking"
            self._asking_id, self._asking_type = str(ev["id"]), BLOCKED
            self._frozen = ("", "")
            try:
                ask = prompts.blocked_ask(ev)
                a = await self._answer_of(ask, stops=False)
            finally:
                self._asking_id = self._asking_type = ""
                if self.mode == "asking":
                    self.mode = "idle"
            if a is None or a.index is None:
                if self._refused or not self.interactive:
                    return          # Esc (or a pipe's input ended): the rest stay open too
                continue            # this one went (decided elsewhere): the next
            await self._post_blocked(ev, a)

    async def _post_blocked(self, ev: dict, a: Answer) -> None:
        """The card's decision. Break down is a model call inside the POST: it goes on behind
        (a pipe waits for it — its end must not cancel it) and says how it went."""
        action = prompts.BLOCKED_ACTIONS[a.index]
        path, body = f"/api/blocked-tasks/{ev.get('id')}", {"action": action, "details": ""}
        title = str(ev.get("title") or ev.get("task_id") or "")
        if action != "decompose":
            await self._reply(path, body)
            return
        self._note(SAY["breaking_down"].format(title=title))
        work = self._decompose(path, body, SAY["card_broken_down"].format(title=title), title)
        if self.interactive:
            self._spawn(work)
        else:
            await work

    async def _answer_of(self, ask: Ask, *, withdrawable: bool = True, stops: bool = True,
                         still_open: str = "") -> Answer | None:
        """One Ask put to the person, and its line in scrollback. None = no answer: it went away
        (withdrawn, answered elsewhere, the run ended) or the person refused it — Esc/Ctrl+C on an
        agent's question stops the run. With `stops=False` (a blocked card, which nothing awaits)
        refusing only closes it, and scrollback says it is still open."""
        self._refused = False
        if not self.interactive:
            return await self._answer_from_pipe(ask)
        chooser = Chooser(ask, self.renderer.theme, input=self._input(), output=self._pt_output,
                          above=self._frozen[0], below=self._frozen[1], withdrawable=withdrawable)
        self._chooser = chooser
        poll = self._spawn(self._poll_pending(self._asking_id, chooser)) \
            if withdrawable and self.session_id else None
        try:
            a = await chooser.run()
        finally:
            if poll is not None:
                poll.cancel()
            self._chooser = None
        if a is not None:
            self._asked_line(ask, prompts.answer_text(ask, a))
            return a
        self._refused = not chooser.gone
        if chooser.gone:
            self._asked_line(ask, chooser.gone, gone=True)
        elif not stops:
            self._asked_line(ask, still_open or SAY["still_open"], gone=True)
        elif withdrawable:                              # refused: stop, as Esc does in the turn
            self._drop_asks()
            self._interrupt(ctrl_c=chooser.key == "c-c")
        return None

    async def _answer_from_pipe(self, ask: Ask, *, choice: bool = False) -> Answer | None:
        """The next input line as the answer. With `choice` (a list the person opened: `_choose`)
        only an option's number answers it: any other line is not taken — it is said so, and the
        line goes back to be read as what it is (a message, a command)."""
        self.renderer.say([Text(ln) for ln in prompts.plain_lines(ask)], "notice")
        if self._plain_lines is None:
            return None
        line = self._pushed_back.pop(0) if self._pushed_back else await self._plain_lines.get()
        if line is None:                               # the input ended: leave it for the loop
            self._plain_lines.put_nowait(None)
            return None
        a = prompts.read_line(ask, line)
        if choice and line.strip() and (a.index is None or a.index == ask.text_option
                                        or not 0 <= a.index < len(ask.options)):
            self._pushed_back.append(line)
            self._note(SAY["not_a_choice"])
            return None
        self._asked_line(ask, prompts.answer_text(ask, a))
        return a

    def _withdraw(self, why: str) -> None:
        chooser = self._chooser
        if chooser is not None and chooser.withdrawable:
            chooser.withdraw(why)

    async def _poll_pending(self, qid: str, chooser: Chooser) -> None:
        """A question answered in the web app sends no event: while it waits, look."""
        import asyncio

        while True:
            await asyncio.sleep(POLL_SECONDS)
            try:
                data = await self.api.get(f"/api/sessions/{self.session_id}/pending")
                ids = {p.get("id") for p in data.get("pending") or [] if isinstance(p, dict)}
            except Exception:
                continue
            if qid not in ids:
                if self._chooser is chooser:
                    self._withdraw(SAY["elsewhere"])
                return

    async def _reply(self, path: str, body: dict) -> None:
        import httpx

        try:
            answer = await self.api.post(path, body)
        except httpx.HTTPError as e:
            self._error(SAY["failed"].format(what=SAY["answering"], error=e))
            return
        refused = _refusal(answer)
        if refused:
            self._error(SAY["failed"].format(what=SAY["answering"], error=refused))
        elif isinstance(answer, dict) and answer.get("answered_during_run") is True:
            self._note(SAY["to_plan"])

    def _asked_line(self, ask: Ask, answer: str, *, gone: bool = False) -> None:
        dim = self.renderer.theme.style("dim")
        # an answer may be an address: never echoed with the credentials it carried
        answer = strip_credentials(answer)
        line = Text("? ", style=self.renderer.theme.style("warn"))
        line.append(_one_line(ask.label or ask.plain_question, 100))
        if gone:
            line.append(f" · {answer}", style=dim)
        else:
            line.append("  ")
            line.append(answer, style=dim if ask.password else
                        self.renderer.theme.style("accent"))
        self.renderer.say([line], "info")

    # ---- keys during a turn ---------------------------------------------------------------------
    def _attach_keys(self, stack: ExitStack) -> None:
        inp = self._input()
        stack.enter_context(inp.raw_mode())
        stack.enter_context(inp.attach(self._on_input))

    def _on_input(self) -> None:
        import asyncio

        inp = self._input()
        self._keys(inp.read_keys())
        if self._flush_handle is not None:
            self._flush_handle.cancel()
        # A lone ESC might begin a longer sequence; it is an ESC once nothing else follows.
        self._flush_handle = asyncio.get_running_loop().call_later(
            FLUSH_SECONDS, lambda: self._keys(inp.flush_keys()))

    def _keys(self, presses: list) -> None:
        from prompt_toolkit.input.typeahead import store_typeahead
        from prompt_toolkit.keys import Keys

        keep = []
        for kp in presses:
            if kp.key in (Keys.Escape, Keys.ControlC):
                self._interrupt(ctrl_c=kp.key == Keys.ControlC)
            elif kp.key == Keys.ControlO:      # the last call in full, above the live region
                self._expand(1)
            elif kp.key not in (Keys.CPRResponse, Keys.ControlM, Keys.ControlJ):
                # Enter is never kept: nothing typed during a turn sends itself at the next
                # prompt — least of all the tail of a password whose box has just closed.
                keep.append(kp)
        if keep:                               # typed ahead: the next prompt starts with it
            store_typeahead(self._input(), keep)

    def _interrupt(self, *, ctrl_c: bool) -> None:
        if self._turn_done is None:
            return
        if self._stopping:
            if ctrl_c:                         # the second Ctrl+C leaves
                self._quit = True
                self._end_turn()
            elif self.session_id:              # a second Esc: is it still running at all?
                self._spawn(self._check_status(self.session_id))
            return
        self._stopping = True
        if self._queued:
            # Nothing of it runs yet: take it out of the queue, and stop nothing that is running.
            self._note(SAY["unqueuing"])
            self._stop_task = self._spawn(self._unqueue(self._turn_id))
            return
        self._note(SAY["stopping"])
        self._stop_task = self._spawn(self._stop())

    async def _unqueue(self, turn: int) -> None:
        """`POST /api/queue/remove` (engine.remove): drops the session's WAITING item and answers
        whether there was one. None means it has just been taken, so it runs now — say so, and let
        the next Esc stop it like any run."""
        import httpx

        try:
            answer = await self.api.post("/api/queue/remove", {"session_id": self.session_id})
        except httpx.HTTPError as e:
            self._error(SAY["failed"].format(what="Taking it out of the queue", error=e))
            if turn == self._turn_id:
                self._stopping = False
            return
        if turn != self._turn_id or self._turn_done is None:
            return
        self._queued = False
        self.renderer.set_queued(False)
        if isinstance(answer, dict) and answer.get("ok"):
            self._note(SAY["unqueued"])
            self._end_turn()
        else:
            self._note(SAY["started"])
            self._stopping = False

    async def _stop(self) -> None:
        import httpx

        sid = self.session_id
        try:
            await self.api.post(f"/api/sessions/{sid}/stop")
        except httpx.HTTPError as e:
            self._error(SAY["failed"].format(what="Stopping", error=e))
            return
        # A stop on a run that has already ended emits nothing: ask the server what it is now.
        await self._check_status(sid)

    # ---- the prompt ------------------------------------------------------------------------------
    def _input(self):
        if self._pt_input is None:
            from prompt_toolkit.input import create_input

            self._pt_input = create_input()
        return self._pt_input

    def _make_prompt(self):
        from prompt_toolkit import PromptSession
        from prompt_toolkit.application import run_in_terminal
        from prompt_toolkit.completion import Completer, Completion
        from prompt_toolkit.filters import Condition
        from prompt_toolkit.formatted_text import ANSI
        from prompt_toolkit.history import FileHistory, InMemoryHistory
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.styles import Style

        _shift_enter_is_alt_enter()
        app = self

        class Slash(Completer):
            def get_completions(self, document, complete_event):
                typed = document.text_before_cursor
                stem = commands.current_word(typed)      # a name, or the argument's word
                for value, meta in slash_completions(typed, app=app):
                    yield Completion(value, start_position=-len(stem), display_meta=meta)

        kb = KeyBindings()

        @kb.add("escape", "enter")
        @kb.add("c-j")
        def _newline(event):
            event.current_buffer.insert_text("\n")

        empty = Condition(lambda: not app._prompt.default_buffer.text)

        @kb.add("?", filter=empty)
        def _shortcuts(event):
            run_in_terminal(app._help)

        @kb.add("c-o")      # over emacs's operate-and-get-next, which would send the line
        def _expand_last(event):
            run_in_terminal(lambda: app._expand(1))

        history: Any = InMemoryHistory()
        if self.history is not None:
            try:
                self.history.parent.mkdir(parents=True, exist_ok=True)
                history = FileHistory(str(self.history))
            except OSError:
                pass
        accent = self.renderer.theme.colors.get("accent", "")
        return PromptSession(
            message=lambda: [(f"fg:{app.renderer.theme.colors.get('accent', accent)} bold", "›"),
                             ("", " ")],
            multiline=False,
            prompt_continuation=lambda width, line, wrap: " " * width,
            history=history,
            completer=Slash(),
            complete_while_typing=True,
            key_bindings=kb,
            bottom_toolbar=lambda: ANSI(app.renderer.status_ansi()),
            style=Style.from_dict({"bottom-toolbar": "noreverse", "bottom-toolbar.text": ""}),
            erase_when_done=True,              # the renderer echoes the line, styled like the rest
            input=self._input(),
            output=self._pt_output,
        )

    def _prompt_started(self) -> None:
        """The prompt is running now. Something that arrived between `mode = "prompt"` and this
        moment found no prompt to take the screen from: a run of this session, a question, a line
        of the loop's own. It takes it now rather than at the next Enter."""
        if any(self._starts_our_run(ev) or ev.get("type") == _SAID or self._blocked_at_prompt(ev)
               or self._conflict_at_prompt(ev) for ev in self._backlog):
            self._take_screen_from_prompt()

    def _take_screen_from_prompt(self) -> None:
        """Exit the prompt, keeping what was half typed. Once only: a second claim that arrives
        while the prompt is already on its way out (a run's start, then its question) must not
        exit it again — prompt_toolkit raises on that."""
        session = self._prompt
        if session is None:
            return
        app = session.app
        if not app.is_running or app.future is None or app.future.done():
            return
        self._draft = session.default_buffer.text
        app.exit(result=_TAKEN)

    async def _prompt_loop(self) -> None:
        self._prompt = self._make_prompt()
        interrupts = 0
        while not self._quit:
            if self._drain():
                await self._turn(None)
                continue
            self.mode = "prompt"
            draft, self._draft = self._draft, ""
            try:
                text = await self._prompt.prompt_async(default=draft,
                                                       pre_run=self._prompt_started)
            except KeyboardInterrupt:
                interrupts += 1
                self.mode = "idle"
                if interrupts >= 2:
                    return
                self._note(SAY["again"])
                continue
            except EOFError:
                return
            finally:
                if self.mode == "prompt":
                    self.mode = "idle"
            if text is _TAKEN:
                continue
            interrupts = 0
            if not await self._handle(text):
                return

    async def _plain_loop(self) -> None:
        import asyncio

        loop = asyncio.get_running_loop()
        lines: asyncio.Queue = asyncio.Queue()
        self._plain_lines = lines          # an agent's question takes the next line as its answer
        source = self._lines if self._lines is not None else sys.stdin

        def read() -> None:           # a daemon thread: leaving never waits on a blocked read
            try:
                for line in iter(source.readline, ""):
                    loop.call_soon_threadsafe(lines.put_nowait, line)
            finally:
                loop.call_soon_threadsafe(lines.put_nowait, None)

        threading.Thread(target=read, daemon=True, name="glyph-stdin").start()
        while not self._quit:
            line = self._pushed_back.pop(0) if self._pushed_back else await lines.get()
            if line is None:
                return
            if not await self._handle(line.rstrip("\r\n")):
                return

    async def _handle(self, text: str) -> bool:
        """One line from the person. False = leave."""
        if not text.strip():
            return True
        parsed = commands.parse(text)
        if parsed is not None:
            name, arg = parsed
            command = COMMANDS.get(name)
            if command is None:
                self._error(SAY["unknown_command"].format(name=name))
                return True
            return await self._command(command, arg)
        await self._turn(text)
        return not self._quit

    # ---- commands ---------------------------------------------------------------------------------
    async def _command(self, command: commands.Command, arg: str) -> bool:
        """Run one registered command. False = leave."""
        import inspect

        import httpx

        try:
            result = command.run(self, arg)
            if inspect.isawaitable(result):
                result = await result
        except httpx.HTTPError as e:
            self._error(SAY["failed"].format(what=command.name, error=e))
            return True
        return result is not False

    def _help(self) -> None:
        dim, accent = self.renderer.theme.style("dim"), self.renderer.theme.style("accent")
        usage = {name: f"{name} {c.args_help}".rstrip() for name, c in COMMANDS.items()}
        # The column fits the usual usage; a longer one (`/plan`'s) takes a line of its own, so
        # one long argument list never pushes every help text off an 80-column terminal.
        width = min(HELP_COLUMN, max(len(u) for u in usage.values()))
        lines = []
        for name, command in COMMANDS.items():
            if len(usage[name]) > width:
                lines.append(Text(usage[name], style=accent))
                line = Text(" " * (width + 2))
            else:
                line = Text(usage[name].ljust(width + 2), style=accent)
            line.append(command.help, style=dim)
            lines.append(line)
        lines.append(Text(""))
        kw = max(len(k) for k, _ in KEYS)
        for key, what in KEYS:
            line = Text(key.ljust(kw + 2))
            line.append(what, style=dim)
            lines.append(line)
        self.renderer.say(lines, "info")

    async def _list_sessions(self) -> list[dict]:
        rows = await self._sessions(self.project["id"])
        if not rows:
            self._note(SAY["no_sessions"].format(project=self.project.get("name", "")))
            return rows
        dim = self.renderer.theme.style("dim")
        width = len(str(len(rows)))
        status_w = max(len(str(s.get("status") or "")) for s in rows)
        lines = []
        for i, s in enumerate(rows, 1):
            current = s["id"] == self.session_id
            line = Text(f"{str(i).rjust(width)}  {s['id'][:8]}  ", style=dim)
            line.append(str(s.get("status") or "").ljust(status_w) + "  ", style=dim)
            line.append(str(s.get("title") or ""),
                        style=self.renderer.theme.style("accent") if current else None)
            lines.append(line)
        self.renderer.say(lines, "info")
        return rows

    async def _resume(self, ref: str) -> None:
        rows = await self._sessions(self.project["id"])
        if not ref:
            if not rows:
                self._note(SAY["no_sessions"].format(project=self.project.get("name", "")))
                return
            if not self.interactive:
                await self._list_sessions()
                return
            shown = rows[:9]
            i = await self._choose(SAY["pick_session"],
                                   [f"{s.get('title') or s['id'][:8]}  · {s.get('status', '')}"
                                    for s in shown])
            if i is None:
                return
            hit = shown[i]
        else:
            hit = self._match_session(rows, ref)
            if hit is None:
                self._error(SAY["unknown_session"].format(
                    ref=ref, project=self.project.get("name", "")))
                return
        self._switch(hit)
        await self._show_resumed()

    async def _new(self, title: str) -> None:
        if not title:
            rows = await self._sessions(self.project["id"])
            title = f"Session {len(rows) + 1}"
        body: dict = {"title": title}
        if self.part_id:
            body["part_id"] = self.part_id
        row = await self.api.post(f"/api/projects/{self.project['id']}/sessions", body)
        self._switch(row)
        self._note(SAY["new"].format(title=title))

    async def _stop_command(self) -> None:
        if self.session_id is None:
            self._note(SAY["nothing_to_stop"])
            return
        await self.api.post(f"/api/sessions/{self.session_id}/stop")
        self._note(SAY["stop_sent"])

    # ---- the session's own actions and switches (commands.py) ----------------------------------
    def _has_session(self) -> bool:
        if self.session_id is None:
            self._note(SAY["no_session"])
            return False
        return True

    async def _rename(self, title: str) -> None:
        """`/rename <title>`: PATCH the title, as the sidebar's inline editor does."""
        if not self._has_session():
            return
        if not title:
            self._error(SAY["rename_usage"])
            return
        sid = self.session_id
        await self.api.patch(f"/api/sessions/{sid}", {"title": title})
        if sid == self.session_id:
            self.title = title
            self._record["title"] = title
        self._note(SAY["renamed"].format(title=title))

    async def _pin(self, pinned: bool) -> None:
        """`/pin`, `/unpin`: PATCH pinned (the sidebar's Pin / Unpin)."""
        if not self._has_session():
            return
        sid = self.session_id
        await self.api.patch(f"/api/sessions/{sid}", {"pinned": pinned})
        if sid == self.session_id:
            self._record["pinned"] = 1 if pinned else 0
        self._note(SAY["pinned" if pinned else "unpinned"].format(title=self.title or sid[:8]))

    async def _delete(self) -> None:
        """`/delete`: the web's confirm (Keep recommended — nothing is lost by it), then DELETE,
        then the session picker. Keep, Esc, or a pipe's line that is not a number does nothing."""
        if not self._has_session():
            return
        sid = self.session_id
        title = self.title or sid[:8]
        i = await self._choose(SAY["delete_q"].format(title=title),
                               [prompts.recommended(prompts.WORDS["keep"]),
                                prompts.WORDS["delete"]], default=0)
        if i != 1:
            return
        await self.api.delete(f"/api/sessions/{sid}")
        if sid == self.session_id:
            self._leave_session()
        self._note(SAY["deleted"].format(title=title))
        await self._resume("")
        if self.session_id is None:
            self._note(SAY["no_session_open"])

    async def _project_command(self) -> None:
        """`/project`: the startup's project choice, then the session picker. The same project
        again only opens the picker (Esc there keeps the session open); another one leaves the
        session, and Esc on its picker leaves none open."""
        import httpx

        rows = await self.api.get("/api/projects")
        projects = [p for p in rows or [] if isinstance(p, dict) and p.get("id")]
        if projects:
            self._projects = projects
        current = self.project["id"] if self.project else ""
        names = [p.get("name") or p["id"] for p in self._projects]
        at = next((i for i, p in enumerate(self._projects) if p["id"] == current), 0)
        options = [prompts.WORDS["current"].format(option=n) if p["id"] == current else n
                   for p, n in zip(self._projects, names)]
        i = await self._choose(SAY["pick_any_project"], options, default=at)
        if i is None:
            return
        project = self._projects[i]
        if project["id"] != current:
            if project["id"] not in self._parts:
                try:
                    self._parts[project["id"]] = (await self.api.get(
                        f"/api/projects/{project['id']}/parts")).get("parts") or []
                except (httpx.HTTPError, AttributeError):
                    self._parts[project["id"]] = []
            here, part = self._project_for_cwd()        # the cwd's own part, when it is that one
            self._leave_session()
            self._use_project(project, part if here is not None and here["id"] == project["id"]
                              else None)
            self._update_header()
            self._note(SAY["project"].format(name=names[i]))
        await self._resume("")
        if self.session_id is None:
            self._note(SAY["no_session_open"])

    async def _set_switch(self, name: str, arg: str) -> None:
        """`/approve-all on|off`, `/plan-mode on|off`: the session's switch, saved through its
        endpoint. The record changes only once the server has it — a refused save leaves the
        status line as it was, rather than claiming a state the agent does not run under."""
        path, field, on_word, off_word = {
            "/approve-all": ("auto-approve", "auto_approve", "approve_on", "approve_off"),
            "/plan-mode": ("plan-mode", "plan_mode", "plan_on", "plan_off"),
        }[name]
        if not self._has_session():
            return
        on = _on_off(arg)
        if on is None:
            self._error(SAY["on_off_usage"].format(name=name))
            return
        sid = self.session_id
        answer = await self.api.post(f"/api/sessions/{sid}/{path}", {"enabled": on})
        refused = _refusal(answer)
        if refused:
            self._error(SAY["failed"].format(what=name, error=refused))
            return
        if sid != self.session_id:
            return
        if isinstance(answer, dict) and field in answer:
            self._record[field] = 1 if answer[field] else 0      # the server's own word on it
        else:                                                    # an answer that does not say
            await self._sessions(self.project["id"])
        self._show_marks()
        self._note(SAY[on_word if self._record.get(field) else off_word])

    def _set_choice(self, field: str, value: Any, message: str) -> None:
        """A composer choice for this session (`/think`, `/verify`), kept until changed; None
        takes it back to the default."""
        chosen = self._choices.setdefault(self.session_id or "", {})
        if value is None:
            chosen.pop(field, None)
        else:
            chosen[field] = value
        self._show_marks()
        self._note(message)

    def _expand_command(self, arg: str) -> None:
        if arg and not arg.isdigit():
            self._error(SAY["expand_usage"])
            return
        self._expand(int(arg) if arg else 1)

    def _expand(self, n: int) -> None:
        """The n-th most recent tool call, in full (ctrl+o: the last). Printed straight through the
        renderer, never through `_say`: at the prompt it runs inside prompt_toolkit's
        run_in_terminal, which puts the prompt back with its text as it was; during a turn it goes
        above the live region, as any committed line does."""
        if self.renderer.expand(n):
            return
        k = len(self.renderer.recent_calls())
        message = SAY["no_call"].format(n=n, k=k) if k else SAY["no_calls"]
        self.renderer.say([Text(message, style=self.renderer.theme.style("dim"))], "notice")

    async def _theme(self, arg: str) -> None:
        ids = theme_ids(self.themes_dir)
        if not arg:
            lines = []
            for tid in ids:
                current = tid == self.renderer.theme.id
                lines.append(Text(("● " if current else "  ") + tid,
                                  style=self.renderer.theme.style("accent") if current else None))
            self.renderer.say(lines, "info")
            return
        if arg not in ids:
            self._error(SAY["no_theme"].format(name=arg, ids=", ".join(ids)))
            return
        theme = load_theme(arg, themes_dir=self.themes_dir)
        # Saved first: a refused PUT raises into `_command`, which says "/theme failed", and the
        # screen must still be in the theme that IS saved — not the one the next launch reverts.
        await self.api.put("/api/settings/appearance", {"ui_theme": arg})
        self.renderer.set_theme(theme)
        self._note(SAY["theme"].format(name=self.renderer.theme.name))

    # ---- small things -----------------------------------------------------------------------------
    def _note(self, message: str) -> None:
        self._say(message, "notice")

    def _error(self, message: str) -> None:
        self._say(message, "error")

    def _ok(self, message: str) -> None:
        self._say(message, "ok")

    def _say(self, message: str, kind: str) -> None:
        """A line of the loop's own. While the prompt or a question has the screen (a stop that
        failed late, a stream that broke), it waits with the other events: printed under
        prompt_toolkit it would garble the line being typed."""
        if self.interactive and (self.mode in ("prompt", "asking") or self.choosing):
            self._backlog.append({"type": _SAID, "message": message, "kind": kind})
            if self.mode == "prompt":       # shown now, above the prompt, which then comes back
                self._take_screen_from_prompt()
            return
        self._print_line(message, kind)

    def _print_line(self, message: str, kind: str) -> None:
        # Every line the loop says may carry a server's own text (an error names the URL it
        # asked): the one stripper takes out what credentials an address carried.
        message = strip_credentials(message)
        if kind == "error":
            self.renderer.say([Text("✗ " + message, style=self.renderer.theme.style("error"))],
                              "error")
        elif kind == "ok":
            self.renderer.say([Text("✓ " + message, style=self.renderer.theme.style("ok"))],
                              "notice")
        elif kind == "warn":            # something waits for the person (a blocked task)
            self.renderer.say([Text("! " + message, style=self.renderer.theme.style("warn"))],
                              "notice")
        else:
            self.renderer.say([Text(message, style=self.renderer.theme.style("dim"))], "notice")

    async def _ask_text(self, question: str, *, hint: str = "",
                        required: bool = False) -> str | None:
        """A line of free text (a dismissal's reason, a server's name): Enter sends it; Esc/Ctrl+C
        = None. The person may leave it empty unless `required`. `hint` is a dim line under the
        question (the web field's placeholder). A pipe answers it with its next line — an empty one
        where an answer is required answers nothing (None)."""
        question_parts = [("", question)] + ([("dim", "\n" + hint)] if hint else [])
        ask = Ask(question=question_parts, free_text=True, optional=not required, waiting=False,
                  cancel_hint=prompts.WORDS["cancel"], label=question)
        if not self.interactive:
            a = await self._answer_from_pipe(ask)
            if a is None or (required and not a.text.strip()):
                return None
            return a.text
        self.choosing = True
        self._picker = Chooser(ask, self.renderer.theme, input=self._input(),
                               output=self._pt_output)
        try:
            a = await self._picker.run()
        finally:
            self.choosing = False
            self._picker = None
        if a is None:
            return None
        self._asked_line(ask, a.text or "—")
        return a.text

    async def _ask_secret(self, question: str) -> str | None:
        """A key, typed masked (prompt_toolkit's password mode, the same box as the agent's password
        question). Enter on an empty line = "" (no key); Esc/Ctrl+C = None. The value is never drawn,
        logged or put in any history: scrollback says only whether one was typed. A pipe never
        reads a key: None — the caller says so and goes on without one."""
        if not self.interactive:
            return None
        ask = Ask(question=[("", question)], free_text=True, password=True, optional=True,
                  waiting=False, cancel_hint=prompts.WORDS["cancel"], label=question)
        self.choosing = True
        self._picker = Chooser(ask, self.renderer.theme, input=self._input(),
                               output=self._pt_output)
        try:
            a = await self._picker.run()
        finally:
            self.choosing = False
            self._picker = None
        if a is None:
            return None
        # Blank is nothing typed: a key of spaces is stripped to "" by the server (key_mask), which
        # would clear the stored key while the line said "sent".
        key = a.text.strip()
        self._asked_line(ask, prompts.WORDS["sent"] if key else prompts.WORDS["no_key"])
        return key

    async def _confirm(self, question: str, confirm: str, body: str = "") -> bool:
        """A destructive action's confirm: `[Keep (recommended), <confirm>]`, Keep the default —
        Enter, Esc, Keep, or a pipe's line that is not `2` posts nothing. `body` is the web
        dialog's body, under the question."""
        i = await self._choose(question, [prompts.recommended(prompts.WORDS["keep"]), confirm],
                               default=0, detail=body)
        return i == 1

    async def _offer_session(self, what: str, sid: str) -> None:
        """A decision started a run in a session of its own: say which, and offer to go there
        (Stay here recommended — the person is in the middle of something). Open switches this
        terminal to it, and follows its run when it is still going."""
        import httpx

        try:
            rows = await self._sessions(self.project["id"])
        except httpx.HTTPError:
            rows = []
        row = next((r for r in rows if r["id"] == sid), None) or {"id": sid}
        line = SAY["session_started"].format(what=what, sid=sid[:8])
        if row.get("title"):
            line += f" — {row['title']}"
        self._note(line)
        i = await self._choose(SAY["open_session"], [
            prompts.WORDS["open_it"], prompts.recommended(prompts.WORDS["stay_here"])], default=1)
        if i != 0:
            return
        await self._open_session(sid, row)

    async def _open_session(self, sid: str, row: dict | None = None) -> None:
        """Switch this terminal to session `sid` (a log, a finished plan, a run just started), and
        follow its run when it is going — `_switch` marks a running one to follow."""
        import httpx

        if row is None:
            try:
                rows = await self._sessions(self.project["id"])
            except httpx.HTTPError:
                rows = []
            row = next((r for r in rows if r["id"] == sid), None) or {"id": sid}
        self._switch(row)
        self._note(SAY["opened"].format(title=self.title or sid[:8]))

    async def _choose(self, question: str, options: list[str], *,
                      default: int = 0, detail: str = "") -> int | None:
        """A list the person opened (project, session, a task, a decision): the one choice widget,
        not blinking, `default` highlighted (the recommended option, when there is one). `detail`
        is a muted line under the question (a confirm's body). Esc/Ctrl+C = none. A pipe answers it
        with its next line (a number)."""
        parts = [("", question)] + ([("muted", "\n" + detail)] if detail else [])
        ask = Ask(question=parts, options=options, waiting=False, default=default,
                  cancel_hint=prompts.WORDS["cancel"], label=question)
        if not self.interactive:
            a = await self._answer_from_pipe(ask, choice=True)
            ok = a is not None and a.index is not None and 0 <= a.index < len(options)
            return a.index if ok else None
        self.choosing = True
        self._picker = Chooser(ask, self.renderer.theme, input=self._input(),
                               output=self._pt_output)
        try:
            a = await self._picker.run()
        finally:
            self.choosing = False
            self._picker = None
        if a is None or a.index is None:
            return None
        line = Text("? ", style=self.renderer.theme.style("warn"))
        line.append(question + " ")
        line.append(options[a.index], style=self.renderer.theme.style("accent"))
        self.renderer.say([line], "info")
        return a.index


_TAKEN = object()          # the prompt's result when a run took the screen from it
_SAID = "_cli_line"        # a backlogged line of the loop's own


def _on_off(arg: str) -> bool | None:
    """`on` / `off` → True / False; anything else → None (the caller says how)."""
    return {"on": True, "off": False}.get(arg.strip().lower())


def _never_taken(e: Exception) -> bool:
    """Did this failed POST certainly leave nothing on the server? Only when no connection was made,
    or when the server itself answered with an error: queueing is the last thing it does. A timeout
    or a dropped connection says nothing, and neither does a proxy's 502, 503 or 504."""
    import httpx
    if isinstance(e, httpx.HTTPStatusError):
        return e.response.status_code not in (502, 503, 504)
    return isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout,
                          httpx.UnsupportedProtocol))


def _refusal(answer: Any) -> str:
    """A 200 that says no: the server answers some refusals as `{"ok": false, "error": …}`."""
    if isinstance(answer, dict) and answer.get("ok") is False:
        return str(answer.get("error") or "refused")
    return ""


def _shift_enter_is_alt_enter() -> None:
    """Terminals that report Shift+Enter (kitty's CSI u, xterm's modifyOtherKeys) send it as a
    sequence prompt_toolkit does not know; read it as Alt+Enter, which inserts a newline."""
    from prompt_toolkit.input import ansi_escape_sequences as seq
    from prompt_toolkit.input import vt100_parser
    from prompt_toolkit.keys import Keys

    added = False
    for code in ("\x1b[13;2u", "\x1b[27;2;13~"):
        if code not in seq.ANSI_SEQUENCES:
            seq.ANSI_SEQUENCES[code] = (Keys.Escape, Keys.ControlM)
            added = True
    if added:       # the parser caches which prefixes begin a longer sequence
        cache = getattr(vt100_parser, "_IS_PREFIX_OF_LONGER_MATCH_CACHE", None)
        if isinstance(cache, dict):
            cache.clear()


# ---- the entry point ------------------------------------------------------------------------
def make_console(stdin_tty: bool) -> Console:
    """A terminal Console, or — when stdin is piped — a plain one: no colour, no Live, even when
    stdout is a terminal (`echo "summarise" | glyph`)."""
    if stdin_tty:
        return Console(highlight=False)
    return Console(highlight=False, force_terminal=False, no_color=True)


def main(argv: list[str] | None = None) -> int:
    options = parse_args(list(sys.argv[1:] if argv is None else argv))
    console = make_console(sys.stdin.isatty())
    renderer = first_paint(console, options)
    # Only now the heavy imports: asyncio, httpx, websockets, prompt_toolkit.
    import asyncio

    from glyph.cli import BASE, WS

    interactive = sys.stdin.isatty() and console.is_terminal and not console.is_dumb_terminal
    app = SessionApp(renderer=renderer, api=Api(BASE), connect=ws_events(WS), options=options,
                     cwd=os.getcwd(), history=history_path(), interactive=interactive)
    try:
        return asyncio.run(app.run())
    except KeyboardInterrupt:
        renderer.close()
        return 130
