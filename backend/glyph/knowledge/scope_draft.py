"""Draft all scope dimensions from ONE project description, in one model call.

Replaces an eight-question interrogation with a review: the user writes a paragraph, the model fills
in what it can, and the user corrects. Editing a draft is easier than answering from nothing — and
for a small local model one generation is far more reliable than eight sequential clarify
round-trips, each of which can derail the run.

The model is deliberately told to LEAVE OUT anything it cannot support from the text. A confidently
invented target audience is worse than a blank line, because the user skims past it. Injected llm,
so this is testable without a model, and it never raises."""
from __future__ import annotations

import json
import re

from glyph.knowledge.scope import SCOPE_DIMENSIONS, resolve_scope_dimension

_DIMENSION_HELP = {
    "purpose": "what it is for and what problem it solves",
    "audience": "who will use it",
    "features": "the key features, pages or capabilities",
    "content": "what content or data it works with",
    "technology": "stack, platform or technical constraints",
    "design": "look, tone or design direction",
    "success_criteria": "how you would know it worked",
    "scope_boundaries": "what is explicitly out of scope, or any deadline",
}

_SYSTEM = (
    "You turn a short project description into a structured project scope.\n\n"
    "Return a JSON object and NOTHING else, with any of these keys you can support FROM THE TEXT:\n"
    + "\n".join(f'  "{k}": {_DIMENSION_HELP[k]}' for k, _ in SCOPE_DIMENSIONS) + "\n\n"
    "Rules:\n"
    "- OMIT any key the description does not actually tell you. Do not invent a target audience, a "
    "tech stack or a deadline that was never mentioned — a missing line is useful, a confident "
    "guess is harmful because the user will skim past it.\n"
    "- Reasonable inference IS allowed: 'a webshop for board games' implies a purpose and an "
    "audience. Inventing 'launches in Q3' does not.\n"
    "- One or two sentences per value. Concrete, in the user's own words where possible.\n"
    "- Answer in the same language the description is written in."
)

_OBJ_RE = re.compile(r"\{.*\}", re.DOTALL)
_VALUE_CAP = 400


def make_drafter(llm):
    async def draft(description: str) -> dict[str, str]:
        """{canonical_key: value} for the dimensions the description supports. {} when the model
        returns nothing usable — the caller then simply has eight missing lines, as before."""
        text = (description or "").strip()
        if not text:
            return {}
        turn = await llm.complete([{"role": "system", "content": _SYSTEM},
                                   {"role": "user", "content": text[:8000]}], [], None)
        m = _OBJ_RE.search(turn.content or "")
        if not m:
            return {}
        try:
            data = json.loads(m.group(0))
        except (json.JSONDecodeError, TypeError):
            return {}
        if not isinstance(data, dict):
            return {}
        out: dict[str, str] = {}
        for raw_key, raw_value in data.items():
            key = resolve_scope_dimension(str(raw_key))
            if key is None:
                continue
            if isinstance(raw_value, (list, tuple)):
                raw_value = ", ".join(str(v) for v in raw_value)
            value = " ".join(str(raw_value or "").split())
            # a model that "answers" with a placeholder is telling us it does not know
            if not value or value.lower() in ("unknown", "n/a", "none", "not specified", "-"):
                continue
            out[key] = value[:_VALUE_CAP]
        return out
    return draft
