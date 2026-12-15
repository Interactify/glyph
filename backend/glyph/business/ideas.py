"""Ideas on the person's rhythm: the task an `ideas` run is given, built in CODE.

The run is unattended (nobody is watching a Monday-morning run), may not write or run anything
(engine IDEAS_BLOCKED), reads the business picture, searches the web, and files two or three ideas
through `file_ideas` — which keeps an idea only when a source it cites checks out. What it may say
about a real business is bounded by the same content rule as every generator that writes about one
(steward/charter.py CONTENT_RULE; tests/backend/test_no_fabrication.py).
"""
from __future__ import annotations

import re

IDEAS_INSTRUCTION = """Look for two or three ideas for this project — nobody is watching this run, so \
decide on your own evidence and say what you could not settle.

1. Read `business_picture` (action=read): what the website promises, what the product does and has \
shipped, what the person has said, what the web says. Cite claim ids (c-…) when you argue from it.
2. `search` the web for what the picture's audience and the adjacent tools suggest — a few short \
queries. A search that could not run is not an empty web: say so.
3. Propose two or three ideas with `file_ideas`. Each idea says WHO it is for (an archetype, e.g. \
"small design studios"), WHICH repositories it touches, HOW WE WOULD KNOW it worked, and WHY — and \
stands on at least one source: a claim id from the picture, a URL one of your searches in this run \
returned, or a `part/rel:line` from the code, each with the exact words it quotes. Prefer at least \
one source from outside the project (a search result).
4. When an answer from the person would change an idea (who the customers are, what they pay for, \
what matters most now), ask it with `business_picture` action=ask (key + what it decides). It is \
recorded for the person; carry on, and say in the idea what it depends on.

CONTENT RULE — this is a real business:
* Never state a fact about customers, competitors, prices or results without a source that says it.
* NEVER name or speak for an identifiable real customer — no client names or logos, testimonials, \
quotes, reviews, ratings, awards, press mentions, or figures presented as results for a named \
customer. An invented one is a false claim about real people.
* People are ARCHETYPES only ("for an online shop", "for a hairdresser", "for a software company").
* Do not invent facts about the business itself (founding year, headcount, revenue, locations, \
certifications).

File the ideas and end with a short list of what you filed and what each depends on."""

_RHYTHM_LINE = re.compile(r'^Rhythm: "(.*)"$', re.MULTILINE)


def ideas_task(rhythm_words: str, focus: str = "") -> str:
    """The whole task of one ideas run: the instruction, the rhythm it came from (code reads it
    back with `rhythm_of` to label what the run files), and the person's focus when they gave one."""
    words = " ".join((rhythm_words or "").split()).replace('"', "'")
    out = f"{IDEAS_INSTRUCTION}\n\nRhythm: \"{words}\""
    focus = (focus or "").strip()
    if focus:
        out += f"\nThe person's focus for these ideas: {focus}"
    return out


def rhythm_of(task_text: str) -> str:
    """The rhythm words an ideas task was built from ("" when the text is not one)."""
    m = _RHYTHM_LINE.search(task_text or "")
    return m.group(1) if m else ""
