"""The five hooks: fixed points in a run where behaviour attaches.

docs/harness.md, "The kernel": before a run, before a turn, after a tool result, before a final
answer, after a run. The loop calls `fire` at each; it knows nothing about what hangs there. A
behaviour is registered under its catalogue name (behaviours.py), at the point the catalogue says it
belongs, and is called as `fn(state, messages, emit)`:

- `state` is a `TurnState` — a frozen snapshot the loop builds from its own counters at that
  moment. A hook reads it; it cannot write back through it.
- `messages` is the conversation. A behaviour that tells the model something says it with
  `speak(messages, name, text, emit)`, so it is tagged and priced like every other nudge.
- `emit` is the run's event sink, for a notice to the person or `spoke()`.

`default_hooks(bundle)` builds the behaviours that live on hooks today, fresh for every run: their
once-per-run latches are their own state, and one run's latch must never be the next run's.

A broken behaviour never takes a run down. `fire` calls each behaviour on its own: one that raises
is skipped, named to the person in a Notice ("A behaviour failed and was skipped: <name> — <error>"),
and the rest of the hook and the run carry on. Plugins will hang on these hooks, and a bug in one must
cost that behaviour, not the work. `after_run` is skipped only when the run itself raises — then
there is no finished run to hang anything on, and the error is what the caller must see.
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Callable

from glyph.agent import events as ev
from glyph.agent.behaviours import CATALOGUE, HOOKS, Hook, QuietStretch, ReadLoop, carried


@dataclass(frozen=True)
class TurnState:
    """What a hook may know about the run: the loop's counters at the moment it fires."""
    real_turns: int          # turns where a tool actually ran (not repeat-skipped)
    tool_turns: int          # turns that asked for tools
    consecutive: int         # the same call repeated in a row
    unproductive: int        # consecutive turns with no progress
    quiet_since: int         # real_turns when the workspace last changed
    world_version: int       # advances on every successful change to the workspace
    did_tool: bool           # any tool call this run
    bundle: str              # the bundle this run carries ("small" / "large")
    push_when_asking: bool   # the run acts (True) rather than answers to be read as written


class Hooks:
    def __init__(self) -> None:
        self._at: dict[str, list[tuple[str, Callable]]] = {h: [] for h in HOOKS}

    def on(self, hook: Hook, name: str, fn: Callable) -> None:
        """Hang behaviour `name` on `hook`. It must be catalogued, and catalogued at this hook — a
        behaviour the catalogue places elsewhere would be listed at one point and fire at another."""
        if hook not in self._at:
            raise ValueError(f"no hook named {hook!r}; the hooks are {', '.join(HOOKS)}")
        if name not in CATALOGUE:
            raise KeyError(f"no behaviour named {name!r} in the catalogue")
        if CATALOGUE[name].hook != hook:
            raise ValueError(f"{name!r} is catalogued at {CATALOGUE[name].hook!r}, not {hook!r}")
        self._at[hook].append((name, fn))

    async def fire(self, hook: Hook, state: TurnState, messages: list[dict], emit) -> None:
        """Call every behaviour on `hook`, in the order they were hung. One that raises is skipped
        and named in a Notice; the others still fire (see the module docstring)."""
        for name, fn in self._at[hook]:
            try:
                out = fn(state, messages, emit)
                if inspect.isawaitable(out):
                    await out
            except Exception as e:
                emit(ev.Notice(message=f"A behaviour failed and was skipped: {name} — {e}"))

    def names(self, hook: Hook) -> list[str]:
        return [name for name, _fn in self._at[hook]]


#: The behaviours that live on a hook, in the order they fire at it. Each is a factory, so every
#: run gets its own instance and its own latch.
_ON_HOOKS: tuple[tuple[str, Callable[[], Callable]], ...] = (
    ("quiet_stretch", QuietStretch),
    ("read_loop", ReadLoop),
)


def default_hooks(bundle: str) -> Hooks:
    """The hook-borne behaviours whose bundles include `bundle`, as fresh instances.

    A bundle that drops a required behaviour is an error here, at the start of the run, rather than
    a run that silently goes without it (behaviours.check_bundle)."""
    carries = carried(bundle)
    hooks = Hooks()
    for name, make in _ON_HOOKS:
        if name in carries:
            hooks.on(CATALOGUE[name].hook, name, make())
    return hooks


class HoldRunFinished:
    """An emit that holds the run's `RunFinished` back until `release()`.

    `after_run` must fire on every return from a run and before the run says it is finished. The
    loop says `RunFinished` just before each of its many returns; wrapping its emit in this lets the
    one `finally` that fires `after_run` put it in front of that word without any return path
    having to remember to — including a return path added later. (A run that raises skips
    `after_run`; the held word is still let through.)"""

    def __init__(self, emit: Callable) -> None:
        self._emit = emit
        self._held = None

    def __call__(self, event) -> None:
        if getattr(event, "type", None) == "run_finished" and not getattr(event, "delegation_id", None):
            self._held = event
            return
        self._emit(event)

    def release(self) -> None:
        if self._held is not None:
            held, self._held = self._held, None
            self._emit(held)
