"""How much of a model's window a run may fill before it is trimmed or compacted.

A window is what a server CAN hold; a budget is the share of it the gates (in-run trim, the one-result
cap, compaction between runs, durable memory's share) measure against. Today every model's budget is
its window — see MEASURED_CEILINGS for why, and for what was measured. The mechanism stays so that a
ceiling, if one is ever set, is one measured line here and reaches every gate.
"""
from __future__ import annotations

#: Ceilings that hold a model below its window, keyed by the case-folded model id. EMPTY by the
#: person's decision (2026-10-22): "it must not cut important things away — and certainly not before
#: it is necessary; we must not limit it". Every gate measures against the full window, as Claude
#: Code's does.
#:
#: What was measured, kept as the record for anyone who wants to set one (4 probes x 3 reps,
#: docs/superpowers/specs/2026-10-22-context-bench/):
#: - GLM-5.3-Flash: every answer right up to 598k; re-checks with a tool instead of recalling 25% at
#:   298k and 42% at 598k; cold read 217 s at 298k, 537 s at 598k.
#: - DeepSeek-V4.1-Flash: every answer right up to 495k; re-checks 0% at 298k, 17% at 495k; cold read
#:   134 s at 298k, 238 s at 495k.
#: The cost of no ceiling is the cold read: a run start that misses the prefix cache reads the whole
#: carried history again (agent/carried.py). That is vengine's to make rare (a pool-owned cache).
MEASURED_CEILINGS: dict[str, int] = {}

#: Below this budget a run's own tool output fills the window in one run, so carrying it into the
#: next would compact on every run: such models keep the prose history.
CARRY_MIN = 65_536


def context_budget(model: str, window: int) -> int:
    """The budget for `model` in a window of `window` tokens: the measured ceiling, never above the
    window; the window itself when nothing is measured."""
    # A model on another server is referred to as "<server id>::<model>"; the ceiling is the model's.
    ceiling = MEASURED_CEILINGS.get((model or "").rsplit("::", 1)[-1].casefold())
    if ceiling is None:
        return int(window or 0)
    return min(int(window), ceiling) if window and window > 0 else ceiling


def carries_transcript(budget: int) -> bool:
    """Whether runs under this budget carry their tool calls and results into the next run."""
    return int(budget or 0) >= CARRY_MIN
