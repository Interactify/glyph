"""The inline session's slash commands: one registry that dispatches them and completes them.

A command is `Command(name, help, args_help, run, complete=None)`:

- `name` is the word typed, with its slash (`/theme`): lowercase letters, digits and hyphens.
- `help` is the one line `/help` and the completion menu show; `args_help` is the argument's shape
  (`[id]`, `<n>`, `""` for none), shown after the name in `/help`.
- `run(app, arg)` does it. `app` is the SessionApp; `arg` is everything after the name, stripped
  (words and all; `""` when nothing followed). It may be a plain function or a coroutine function.
  It returns False to leave the session; anything else (None) carries on. An `httpx.HTTPError` it
  raises is said as "<name> failed: …" in the error colour.
- `complete(app, arg)` offers values for the argument being typed. `arg` is everything typed after
  the name and its space, so a command with several words knows which one is being typed. It
  returns (value, meta) pairs for THAT word — the word after the last space; the registry keeps the
  ones that start with what has been typed of it, in the order given. It runs on every key press
  in prompt_toolkit's thread: no I/O, only what the app already holds.

`register` adds a command (a later one with the same name replaces it) and `unregister` takes one
away. `COMMANDS` is the registry, in the order the commands were registered — the order `/help` and
completion show them in. Only commands that work are registered: a command that would have no
endpoint behind it is not stubbed here.

This module is imported with the session's first paint: it imports nothing heavy.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterable, Iterator, Mapping

from glyph.cli_session import improve, models, plan
from glyph.cli_session.theme import theme_ids

if TYPE_CHECKING:
    from glyph.cli_session.app import SessionApp

Run = Callable[["SessionApp", str], "Awaitable[bool | None] | bool | None"]
Complete = Callable[["SessionApp", str], Iterable[tuple[str, str]]]

NAME = re.compile(r"^/[a-z][a-z0-9-]*$")
# A line that is a command: the name, then (optionally) whitespace and its argument, which may be
# several words or lines. "/usr/bin/env is slow" is not one: the name must end at a space or the end.
LINE = re.compile(r"^(/[a-z][a-z0-9-]*)(?:\s+(.*))?$", re.S)


@dataclass(frozen=True)
class Command:
    name: str
    help: str
    args_help: str
    run: Run
    complete: Complete | None = None

    def __post_init__(self) -> None:
        if not NAME.match(self.name):
            raise ValueError(f"not a command name: {self.name!r}")


class Registry(Mapping[str, Command]):
    """name → Command, in registration order."""

    def __init__(self) -> None:
        self._by_name: dict[str, Command] = {}

    def __getitem__(self, name: str) -> Command:
        return self._by_name[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._by_name)

    def __len__(self) -> int:
        return len(self._by_name)

    def register(self, command: Command) -> Command:
        self._by_name[command.name] = command
        return command

    def unregister(self, name: str) -> None:
        self._by_name.pop(name, None)

    def completions(self, app: Any, text: str) -> list[tuple[str, str]]:
        """(completion, meta) for what has been typed: command names while the first word is
        being typed, then the command's own values for the word being typed."""
        if not text.startswith("/"):
            return []
        name, space, arg = text.partition(" ")
        if not space:
            return [(n, c.help) for n, c in self._by_name.items() if n.startswith(text)]
        cmd = self._by_name.get(name)
        if cmd is None or cmd.complete is None:
            return []
        stem = current_word(text)
        return [(value, meta) for value, meta in cmd.complete(app, arg.lstrip())
                if value.startswith(stem)]


def current_word(text: str) -> str:
    """The word being typed: what follows the last whitespace."""
    return re.split(r"\s", text)[-1]


def parse(text: str) -> tuple[str, str] | None:
    """(name, arg) when the line is a command, else None (it is a message)."""
    m = LINE.match(text.strip())
    if m is None:
        return None
    return m.group(1), (m.group(2) or "").strip()


COMMANDS = Registry()
register = COMMANDS.register
unregister = COMMANDS.unregister


# ---- the session's own commands (B1), and /expand ------------------------------------------------
async def _help(app: "SessionApp", arg: str) -> None:
    app._help()


async def _sessions(app: "SessionApp", arg: str) -> None:
    await app._list_sessions()


async def _resume(app: "SessionApp", arg: str) -> None:
    await app._resume(arg)


async def _new(app: "SessionApp", arg: str) -> None:
    await app._new(arg)


async def _stop(app: "SessionApp", arg: str) -> None:
    await app._stop_command()


async def _theme(app: "SessionApp", arg: str) -> None:
    await app._theme(arg)


def _theme_ids(app: "SessionApp", arg: str) -> list[tuple[str, str]]:
    return [(t, "") for t in theme_ids(getattr(app, "themes_dir", None))]


async def _expand(app: "SessionApp", arg: str) -> None:
    app._expand_command(arg)


def _kept_calls(app: "SessionApp", arg: str) -> list[tuple[str, str]]:
    renderer = getattr(app, "renderer", None)
    labels = renderer.call_labels() if renderer is not None else []
    return [(str(i), label) for i, label in enumerate(labels, 1)]


async def _clear(app: "SessionApp", arg: str) -> None:
    app.console.clear()


async def _exit(app: "SessionApp", arg: str) -> bool:
    return False


async def _autopilot(app: "SessionApp", arg: str) -> None:
    from glyph.cli_session import autopilot

    await autopilot.run(app, arg)


async def _branches(app: "SessionApp", arg: str) -> None:
    from glyph.cli_session import branches

    await branches.run(app, arg)


def _autopilot_words(app: "SessionApp", arg: str) -> list[tuple[str, str]]:
    from glyph.cli_session import autopilot

    return autopilot.complete(app, arg)


for _cmd in (
    Command("/help", "commands and keys", "", _help),
    Command("/sessions", "this project's sessions", "", _sessions),
    Command("/resume", "continue an earlier session", "[n | id]", _resume),
    Command("/new", "start a new session", "[title]", _new),
    Command("/stop", "stop what this session is running", "", _stop),
    Command("/theme", "list the themes, or switch", "[id]", _theme, _theme_ids),
    Command("/clear", "clear the screen (the session goes on)", "", _clear),
    Command("/exit", "leave (the server keeps running)", "", _exit),
    Command("/expand", "a recent tool call in full (ctrl+o: the last)", "[n]", _expand,
            _kept_calls),
    Command("/plan", "the task tree — run, review, decide a blocked task", plan.ARGS_HELP,
            plan.run, plan.complete),
    Command("/improve", "the Improve board — open a proposal and decide it; scan, sweep",
            improve.ARGS_HELP, improve.run, improve.complete),
    Command("/autopilot", "the Improve autopilot — start, pause, ship, its branch",
            "[start | pause | ship on|off | diff | merge | pr]", _autopilot, _autopilot_words),
    Command("/branches", "sub-agent branches that did not land — keep, retry or discard", "",
            _branches),
    Command("/model", "each role's model — pick one from the servers' lists",
            models.MODEL_ARGS, models.run_model, models.complete_model),
    Command("/servers", "the model servers — add, edit, remove, test",
            models.SERVERS_ARGS, models.run_servers, models.complete_servers),
):
    register(_cmd)


# ---- the session's own actions, its switches, and its composer choices -------------------------
# The effort levels. The server has them (glyph/agent/effort.py LADDER) but serves them nowhere, and
# the CLI path imports no glyph.agent; the web keeps this one list: frontend/src/lib/effort.ts:6.
EFFORT_LEVELS = ("off", "low", "medium", "high")
# What each means, as the web's think picker says it before a model is measured
# (frontend/src/lib/effort.ts). The wire value behind each level is measured per model
# (glyph/agent/effort_calibration.py), so no cost measured on one model is promised here.
EFFORT_COST = {"off": "no thinking", "low": "least thinking", "medium": "more thinking",
               "high": "most thinking"}
_ON_OFF = [("on", ""), ("off", "")]


async def _rename(app: "SessionApp", arg: str) -> None:
    await app._rename(arg)


async def _pin(app: "SessionApp", arg: str) -> None:
    await app._pin(True)


async def _unpin(app: "SessionApp", arg: str) -> None:
    await app._pin(False)


async def _delete(app: "SessionApp", arg: str) -> None:
    await app._delete()


async def _project(app: "SessionApp", arg: str) -> None:
    await app._project_command()


async def _approve_all(app: "SessionApp", arg: str) -> None:
    await app._set_switch("/approve-all", arg)


async def _plan_mode(app: "SessionApp", arg: str) -> None:
    await app._set_switch("/plan-mode", arg)


def _on_off(app: "SessionApp", arg: str) -> list[tuple[str, str]]:
    return list(_ON_OFF)


def _think(app: "SessionApp", arg: str) -> None:
    """`/think <level>`: how hard the model thinks on this session's messages until changed;
    `inherit` takes it back (task > project > role > global decides)."""
    level = arg.strip().lower()
    say = app.SAY
    if level == "inherit":
        app._set_choice("reasoning_effort", None, say["think_inherit"])
    elif level in EFFORT_LEVELS:
        app._set_choice("reasoning_effort", level, say["think_set"].format(level=level))
    else:
        app._error(say["think_usage"].format(levels=", ".join(EFFORT_LEVELS)))


def _levels(app: "SessionApp", arg: str) -> list[tuple[str, str]]:
    return [("inherit", "the project's or the global level")] + \
        [(level, EFFORT_COST[level]) for level in EFFORT_LEVELS]


def _verify(app: "SessionApp", arg: str) -> None:
    """`/verify on|off`: an independent check before this session's work is marked done, until
    changed (the default is Settings' "verify before done")."""
    on = {"on": True, "off": False}.get(arg.strip().lower())
    if on is None:
        app._error(app.SAY["on_off_usage"].format(name="/verify"))
        return
    app._set_choice("verify", on, app.SAY["verify_on" if on else "verify_off"])


async def _research(app: "SessionApp", arg: str) -> bool | None:
    """`/research <question>`: the question sent now with deep research on — the web's chip plus
    Send in one line, one-shot — and with the session's other choices."""
    if not arg:
        app._error(app.SAY["research_usage"])
        return None
    await app._turn(arg, {"deep_research": True})
    return False if app._quit else None


for _cmd in (
    Command("/rename", "rename this session", "<title>", _rename),
    Command("/pin", "pin this session to the top of the list", "", _pin),
    Command("/unpin", "unpin this session", "", _unpin),
    Command("/delete", "delete this session and its history (asks first)", "", _delete),
    Command("/project", "switch project, then pick a session", "", _project),
    Command("/approve-all", "python/shell run without asking in this session", "on|off",
            _approve_all, _on_off),
    Command("/plan-mode", "write a task tree first and ask before starting", "on|off",
            _plan_mode, _on_off),
    Command("/think", "how hard the model thinks in this session", "<level>", _think, _levels),
    Command("/verify", "an independent check before work is done (session)", "on|off",
            _verify, _on_off),
    Command("/research", "deep research on a question", "<question>", _research),
):
    register(_cmd)
