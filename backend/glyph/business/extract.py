"""The reading pass: claims a model proposes from the picture's sources — kept only when their quote
is really there.

One bounded model call, the same shape as `agent/requirements_extract.py`: every source is listed
under a label (`[S1] page acme-site/index.html`, `[S7] web https://…`) and the model answers with
`{"claims": [{"side", "source", "quote"}]}` — it SELECTS excerpts; it writes no sentence of its own.
A claim IS its quote (HARD RULE: never invent real-world claims). CODE keeps a candidate only when

- its quote is a whole line or a whole sentence of that source, at least 20 characters
  (`knowledge.excerpt.whole_excerpt`) — and for a file, code finds the quote's line; the model never
  supplies a line number;
- its side (the topic label) fits its source: a `promise` only from a website page; a `capability`
  only from a README, a PR title or a commit subject; `audience` / `adjacent` only from the web.

Anything a model adds beside the quote (a "text" of its own) is ignored: it is never stored.

Every other candidate is dropped and counted per leg. A timeout, a model error or an answer that
cannot be parsed is a `failed` result with its reason — never an exception into the caller.

The call is a mechanical read-and-cite job: callers pass a client of its own with thinking off
(`requirements_extract`'s measured lesson).
"""
from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass, field

from glyph.knowledge.business_picture import MAX_QUOTE, Claim, Source
from glyph.agent.offclock import bounded
from glyph.knowledge.excerpt import find_excerpt, norm, visible

#: The rule every generator that writes about a real business carries (steward/charter.py
#: CONTENT_RULE, tests/backend/test_no_fabrication.py).
INSTRUCTION = """You read a project's own sources — its website pages, its README files, the titles of \
what it shipped, and web search results — and list what they SAY about the business. You never add \
anything they do not say.

Sides:
- "promise": what the website promises (only from a source labelled "page").
- "capability": what the product can do (only from "readme", "pr" or "commit" sources).
- "audience": who the product is for, as a web source describes it (only from "web" sources).
- "adjacent": tools, products or practices near this one, as a web source names them (only from \
"web" sources).

For each claim: "source" is the label ("S3") and "quote" is ONE WHOLE SENTENCE or ONE WHOLE LINE of \
that source, copied character for character — never shortened, paraphrased or translated, and at \
least 20 characters. The quote IS the claim: write nothing of your own. A claim you cannot quote \
that way is left out.

CONTENT RULE — only what the source says:
* Nothing about customers, competitors, prices or results unless it is quoted from a source.
* NEVER name or speak for an identifiable real customer: no client names or logos, testimonials, \
quotes, reviews, ratings, awards, press mentions, or figures presented as results achieved for a \
named customer. An invented one is a false claim about real people.
* Describe people as ARCHETYPES only — "small design studios", "an online shop", "a hairdresser" — \
never as a named person or company.
* Do not invent facts about the business itself (founding year, headcount, revenue, locations, \
certifications).

Answer with JSON only: {"claims": [{"side", "source", "quote"}]}"""

SCHEMA = {
    "type": "object",
    "properties": {"claims": {"type": "array", "items": {
        "type": "object",
        "properties": {"side": {"type": "string",
                                "enum": ["promise", "capability", "audience", "adjacent"]},
                       "source": {"type": "string"}, "quote": {"type": "string"}},
        "required": ["side", "source", "quote"]}}},
    "required": ["claims"],
}

#: Which sides each source kind may carry.
FITS = {"page": {"promise"}, "readme": {"capability"}, "pr": {"capability"},
        "commit": {"capability"}, "web": {"audience", "adjacent"}}
#: Which leg a source kind feeds.
KIND_LEG = {"page": "website", "readme": "product", "pr": "product", "commit": "product",
            "web": "web"}
MAX_SOURCE_CHARS = 6_000
MAX_PROMPT_CHARS = 48_000
#: How many lines a quote may span in a file before code gives up finding it.
_WINDOW = 5


@dataclass
class LabeledText:
    kind: str        # "page" | "readme" | "pr" | "commit" | "web"
    ref: str         # "part/rel" for a file (code adds the line) | PR url | "part@sha7" | url
    text: str        # what the model reads, and what the quote is checked against
    at: str = ""
    raw: str = ""    # a file's own text, where code finds the quote's line ("" = not a file)
    label: str = ""  # "S1", … — given by extract_claims


@dataclass
class ExtractResult:
    claims: list = field(default_factory=list)
    dropped: dict = field(default_factory=dict)     # leg -> candidates dropped
    failed: str = ""
    omitted: dict = field(default_factory=dict)     # leg -> sources left out of the prompt (budget)


def _block(s: LabeledText) -> str:
    return f"[{s.label}] {s.kind} {s.ref}\n{s.text[:MAX_SOURCE_CHARS]}\n"


def _prompt(sources: list[LabeledText]) -> tuple[str, dict]:
    """The prompt, with the budget SHARED between the legs present — so a first reading of a large
    project cannot spend it all on pages and leave the web unread. What one leg does not use is
    offered to the others, in order. Returns the prompt and, per leg, the sources left out."""
    legs = list(dict.fromkeys(KIND_LEG.get(s.kind, "website") for s in sources))
    share = MAX_PROMPT_CHARS // max(1, len(legs))
    chosen: set[int] = set()
    used = 0
    for leg in legs:
        own = 0
        for i, s in enumerate(sources):
            if KIND_LEG.get(s.kind, "website") != leg:
                continue
            size = len(_block(s))
            if own + size <= share:
                chosen.add(i)
                own += size
        used += own
    for i, s in enumerate(sources):                   # the unused shares, in order
        size = len(_block(s))
        if i not in chosen and used + size <= MAX_PROMPT_CHARS:
            chosen.add(i)
            used += size
    omitted: dict[str, int] = {}
    parts = [INSTRUCTION, "<sources>"]
    for i, s in enumerate(sources):
        if i in chosen:
            parts.append(_block(s))
        else:
            leg = KIND_LEG.get(s.kind, "website")
            omitted[leg] = omitted.get(leg, 0) + 1
    parts.append("</sources>")
    return "\n".join(parts), omitted


def find_line(raw: str, quote: str) -> int:
    """The 1-based line of `raw` the quote starts on (as a reader sees the lines), or 0."""
    q = norm(quote)
    flat = lambda t: " ".join(t.split()).casefold()        # noqa: E731 — punctuation kept
    lines = raw.splitlines()
    seen = [flat(visible(x)) for x in lines]
    for i, v in enumerate(seen):
        if q in v or q in flat(lines[i]):
            return i + 1
    for i in range(len(lines)):
        joined = " ".join(x for x in seen[i:i + _WINDOW] if x)
        if q in joined and q not in " ".join(x for x in seen[i + 1:i + _WINDOW] if x):
            return i + 1
    return 0


def _leg(src: LabeledText | None, side: str) -> str:
    from glyph.knowledge.business_picture import SIDE_LEG
    if src is not None:
        return KIND_LEG.get(src.kind, "website")
    return SIDE_LEG.get(side, "website")


def verify(items, by_label: dict[str, LabeledText]) -> tuple[list[Claim], dict[str, int]]:
    """Keep the candidates whose quote checks out in code; count the rest per leg."""
    kept: list[Claim] = []
    dropped: dict[str, int] = {}
    seen: set[str] = set()
    for it in items or []:
        if not isinstance(it, dict):
            continue
        side = str(it.get("side") or "")
        src = by_label.get(str(it.get("source") or "").strip().strip("[]"))
        quote = " ".join(str(it.get("quote") or "").split())
        leg = _leg(src, side)
        # Whatever else the model sent (a "text" of its own) is never read: the claim is the quote.
        verbatim = find_excerpt(quote, src.text) if src is not None else None
        ok = (src is not None and side in FITS.get(src.kind, ()) and verbatim is not None
              and len(verbatim) <= MAX_QUOTE)
        quote = verbatim or quote
        ref = src.ref if src is not None else ""
        if ok and src.raw:
            line = find_line(src.raw, quote)
            ok = line > 0
            ref = f"{src.ref}:{line}"
        if not ok:
            dropped[leg] = dropped.get(leg, 0) + 1
            continue
        claim = Claim.make(side, [Source(src.kind, ref, quote, src.at)])
        if claim.id not in seen:
            seen.add(claim.id)
            kept.append(claim)
    return kept, dropped


async def extract_claims(llm, sources: list[LabeledText], *, timeout: float = 600.0) -> ExtractResult:
    """One bounded call; see the module doc for what code keeps. `timeout` bounds a hung server."""
    sources = [s for s in sources if (s.text or "").strip()]
    if not sources:
        return ExtractResult()
    for i, s in enumerate(sources, 1):
        s.label = f"S{i}"
    prompt, omitted = _prompt(sources)
    try:
        async with bounded(timeout):         # not counting a wait at the video gate
            turn = await llm.complete([{"role": "user", "content": prompt}], [],
                                      response_schema=SCHEMA)
    except (asyncio.TimeoutError, TimeoutError):
        return ExtractResult(failed=f"the reading pass timed out after {timeout:.0f}s", omitted=omitted)
    except Exception as exc:                                  # noqa: BLE001 — never raise into the caller
        return ExtractResult(failed=f"the reading pass failed: model error ({type(exc).__name__})",
                             omitted=omitted)
    text = (getattr(turn, "content", "") or "").strip()
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start:end + 1]) if start != -1 and end > start else None
    except ValueError:
        data = None
    items = data.get("claims") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return ExtractResult(failed="the reading pass gave no usable answer", omitted=omitted)
    claims, dropped = verify(items, {s.label: s for s in sources})
    return ExtractResult(claims=claims, dropped=dropped, omitted=omitted)


def file_source(kind: str, part: str, root: str, rel: str, text: str, at: str) -> LabeledText:
    """A file the model reads as `text`, whose quote's line code finds in the file itself."""
    try:
        with open(os.path.join(root, rel), "rb") as fh:
            raw = fh.read(256 * 1024).decode("utf-8", "replace")
    except OSError:
        raw = text
    return LabeledText(kind=kind, ref=f"{part}/{rel}", text=text, at=at, raw=raw or text)
