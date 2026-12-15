"""LLM prompt-router (opt-in). Reads the task and picks the best-fitting model
category, so the right model runs the job. Kept tiny and separate so it's easy to
test and so the routing step can stream its own "thinking" to the UI.
"""
from __future__ import annotations

import asyncio
from typing import Callable, Optional

from glyph import config as _cfg
from glyph.agent.offclock import bounded

ROUTER_SYSTEM = (
    "You are a router. Choose the category from the list that best fits the user's task. "
    "Reply ONLY with the category name — nothing else. If none fits, reply 'default'."
)


async def route_prompt(task: str, categories: list[dict], llm,
                       on_reasoning: Optional[Callable[[str], None]] = None) -> str | None:
    """Return the chosen category name, or None (no categories / no match)."""
    names = [c["name"] for c in categories if c.get("name")]
    if not names:
        return None
    messages = [
        {"role": "system", "content": ROUTER_SYSTEM + "\nCategories: " + ", ".join(names)},
        {"role": "user", "content": task},
    ]
    try:
        async with bounded(_cfg.ROUTER_TIMEOUT):     # not counting a wait at the video gate
            turn = await llm.complete(messages, [], on_reasoning=on_reasoning)
    except asyncio.TimeoutError:
        return None
    pick = (turn.content or "").strip().lower()
    # tolerate the model wrapping the name in punctuation/prose
    return next((n for n in names if n.lower() in pick), None)
