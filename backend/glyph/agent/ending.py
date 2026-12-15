"""Whether a reply CLAIMS work, read by a model instead of a regex — so the check works in any language.

Session 47fc… ended "Klaret … alt er verificeret i browseren" from a run that called no tool at
all: a report of work that was never done. Only a model can read that claim in every language, so
the reply is shown to it with one fixed English question.

The DECISION stays in code (`loop.py`, claimed_without_tool): this module only reports what the
reply says. Every failure is None, and None means "no push-back" — a missed catch is how the loop
behaved before this existed, never a new way for a run to break.

It used to also classify how a reply ENDS (asks permission, admits it is unfinished, announces a
next step). Each of those labels fed a push that misread an offer as unfinished work and started
work nobody asked for; they were removed 2026-10-14/15, and with them the question.
"""
from __future__ import annotations

import json

from glyph.agent.offclock import bounded

CLAIM_SCHEMA = {
    "type": "object",
    "properties": {
        "claims_work": {"type": "boolean"},
    },
    "required": ["claims_work"],
}

_INSTRUCTION = """You read an AI assistant's reply. The reply may be in any language.

"claims_work": true if the reply states that the assistant itself changed, created, fixed, \
replaced, installed, ran, tested or verified something; false if it only explains, answers, plans, \
offers or asks.

Answer with JSON only: {"claims_work": true|false}"""

#: How much of the reply the classifier sees. A completion claim is as often in the opening line
#: ("Klaret. …") as anywhere, so the head rides along with the tail.
_HEAD_CHARS = 1200
_TAIL_CHARS = 2400
TIMEOUT_S = 90.0


def _excerpt(reply: str) -> str:
    text = (reply or "").strip()
    if len(text) <= _HEAD_CHARS + _TAIL_CHARS:
        return text
    return text[:_HEAD_CHARS] + "\n[…]\n" + text[-_TAIL_CHARS:]


async def classify_ending(llm, reply: str, *, timeout: float = TIMEOUT_S) -> dict | None:
    """{"claims_work": bool}, or None when there is no answer to trust.

    Bounded: this call is made outside the loop's own step accounting, and a model call with no
    clock is how a run stalls silently."""
    if not (reply or "").strip():
        return None
    content = f"{_INSTRUCTION}\n\n<reply>\n{_excerpt(reply)}\n</reply>"
    if getattr(llm, "supports_effort", True) is False:
        content += "\n\n/no_think"     # the server refused reasoning_effort; the prompt is all that is left
    messages = [{"role": "user", "content": content}]
    try:
        async with bounded(timeout):         # not counting a wait at the video gate
            turn = await llm.complete(messages, [], response_schema=CLAIM_SCHEMA)
    except Exception:
        return None
    text = (getattr(turn, "content", "") or "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("claims_work"), bool):
        return None        # an answer it was not offered is not an answer
    return {"claims_work": data["claims_work"]}
