"""`business_picture` — what is known about the business around this project, each claim with its source.

`read` — the picture (glyph.business.picture) is derived from the project's repositories, the person's own
answers and the web, and recomputed only where its sources changed. This tool reads it for the model:
claims grouped by side with their ids, every leg's status in plain words, and how many proposed claims
were dropped because their quote did not check out. Nothing outside these claims is known about the
business, and the result says so.

`ask` — one of a fixed set of business questions (`BUSINESS_KEYS`), only when the answer decides
something. A remembered answer that still holds is returned without asking. In a run someone is
watching it asks through the run's clarify asker and remembers the answer with where it was given; in
a run nobody is watching it records the question for the person and never guesses.

`contest` — evidence that contradicts a remembered answer: a picture claim or a `part/rel:line`
whose quote code finds there. The answer then stops holding and is asked again, quoting it.
"""
from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

from glyph.knowledge.business_picture import LEGS, SIDES, Picture, PictureStore
from glyph.knowledge.project_facts import BUSINESS_KEYS, ProjectFacts, ask_once
from glyph.tools.base import Tool

NOTE = ("Cite claim ids when you argue from the picture. Nothing outside these claims is known about "
        "the business; say so rather than assume.")
#: Room left under the loop's per-result cap for the envelope it wraps a result in.
_ENVELOPE = 300


def _source_ref(c) -> str:
    return c.sources[0].ref if c.sources else ""


def render(pic: Picture) -> dict:
    """The picture as the model reads it (unsized). A claim IS its quote — the verbatim source
    excerpt, never a sentence of anyone's own — under its topic label (the side)."""
    claims: dict[str, list[dict]] = {}
    for side in SIDES:
        rows = [{"id": c.id, "quote": c.sources[0].quote, "source": _source_ref(c),
                 **({"contested": c.contested} if c.contested else {})}
                for c in pic.claims if c.side == side]
        if rows:
            claims[side] = rows
    legs = {k: {"status": v.status, "why": v.why, "computed_at": v.computed_at}
            for k, v in pic.legs.items() if k in LEGS}
    return {"ok": True, "website": {k: v for k, v in pic.website.items() if k in ("part", "source")},
            "legs": legs, "claims": claims,
            "dropped": {k: v for k, v in pic.dropped.items() if v},
            "open_questions": list(pic.open_questions), "note": NOTE}


def fit(result: dict, budget: int) -> dict:
    """Size `result` to `budget` characters of JSON: claims leave from the end of the largest side
    first, and the note says how many per side were left out."""
    size = lambda r: len(json.dumps(r, ensure_ascii=False))           # noqa: E731
    cut: dict[str, int] = {}
    claims = result["claims"]
    while size(result) > budget and any(claims.values()):
        side = max(claims, key=lambda s: len(claims[s]))
        claims[side].pop()
        cut[side] = cut.get(side, 0) + 1
        if cut:
            result["cut"] = dict(cut)
            left = ", ".join(f"{n} {s}" for s, n in cut.items())
            result["note"] = (f"{NOTE} This answer was cut to fit: {left} claims were left out — "
                              "say so rather than treating them as absent.")
    for side in [s for s, rows in claims.items() if not rows]:
        del claims[side]
    return result


PENDING_NOTE = "recorded for the person; do not assume an answer — say the idea depends on it"
#: Which picture claims can answer which question (their text is offered as the recommendation).
_ANSWERED_BY = {"audience": ("audience",)}


class BusinessPictureArgs(BaseModel):
    action: Literal["read", "ask", "contest"] = Field(
        default="read", description=(
            "read: the picture, claims grouped by side with their ids. ask: put one business "
            "question to the person (key + decides). contest: record evidence (ref + quote) that "
            "contradicts a remembered answer."))
    key: str = Field(default="", description=(
        "ask/contest: which question — one of " + ", ".join(BUSINESS_KEYS) + "."))
    decides: str = Field(default="", description=(
        "ask: what the answer decides, in a few words. Ask only when it decides something."))
    options: list[str] = Field(default_factory=list, description="ask: answers to offer, if any.")
    ref: str = Field(default="", description=(
        "contest: the evidence — a picture claim id (c-…) or a file line `part/rel:line`."))
    quote: str = Field(default="", description="contest: the evidence's exact words.")


class BusinessPictureTool(Tool):
    name = "business_picture"
    description = ("What is known about the business around this project, each claim with its "
                   "source: what the website promises, what the product does and has shipped, what "
                   "the person has said, and what the web says. Read-only; derived from the code, "
                   "never edited by hand.")
    args_model = BusinessPictureArgs
    # Reading may run one bounded model pass and a few searches (each with its own timeout); Task 4's
    # questions wait on a person, who has no deadline.
    waits_for_human = True

    def __init__(self):
        self.db = None                 # wired per run by the engine
        self.project_id = ""
        self.project_dir = ""          # the project's Glyph dir
        self.extraction_llm = None     # () -> a client of its own with thinking off, or None
        self.providers = None          # the search layer's providers, or None
        self.context_limit = None      # () -> int: the run's window
        self.unattended = None         # () -> bool
        self.asker = None              # the run's clarify asker, or None
        self.session_id = ""           # who asked, for a question recorded for the person

    def _limit(self) -> int:
        try:
            return int(self.context_limit()) if self.context_limit else 0
        except Exception:                                   # noqa: BLE001 — unknown: the loop's default
            return 0

    async def picture(self) -> Picture:
        from glyph.business.picture import ensure_picture, picture_parts
        parts = await picture_parts(self.db, self.project_id)
        proj = await self.db.get_project(self.project_id) or {}
        llm = self.extraction_llm() if callable(self.extraction_llm) else None
        providers = self.providers() if callable(self.providers) else self.providers
        return await ensure_picture(self.project_id, parts, self.project_dir,
                                    llm_for_extraction=llm, providers=providers,
                                    project_name=proj.get("name") or "")

    async def run(self, args: BusinessPictureArgs) -> dict[str, Any]:
        if self.db is None or not self.project_id or not self.project_dir:
            return {"ok": False, "error": "business_picture is not available in this context"}
        if args.action == "ask":
            return await self._ask(args)
        if args.action == "contest":
            return await self._contest(args)
        from glyph.agent.loop import result_budget_chars
        pic = await self.picture()
        return fit(render(pic), result_budget_chars(self._limit()) - _ENVELOPE)

    def _unknown_key(self, key: str) -> dict | None:
        if key in BUSINESS_KEYS:
            return None
        return {"ok": False, "error": f"{key!r} is not a business question; ask one of: "
                                      f"{', '.join(BUSINESS_KEYS)}"}

    async def _ask(self, args: BusinessPictureArgs) -> dict[str, Any]:
        key, decides = (args.key or "").strip(), (args.decides or "").strip()
        refused = self._unknown_key(key)
        if refused:
            return refused
        if not decides:
            return {"ok": False, "error": "ask only when the answer decides something; say what it "
                                          "decides (decides=...)"}
        facts = ProjectFacts(self.project_dir)
        existing = facts.get(key)
        if existing is not None and existing.contested is None:
            return {"ok": True, "key": key, "value": existing.value, "source": facts.describe(existing)}
        options = [o.strip() for o in args.options if (o or "").strip()]
        recommended = self._recommendation(key)
        if recommended and recommended not in options:
            options.insert(0, recommended)
        question = f"{BUSINESS_KEYS[key]} (It decides {decides}.)"
        unattended = bool(self.unattended and self.unattended())
        fact = None
        if not unattended and self.asker is not None:
            fact = await ask_once(facts, key, question, options, asker=self.asker,
                                  recommended=recommended)
        if fact is None:
            if existing is not None and existing.contested:
                c = existing.contested
                question = (f"You said {existing.value!r} on {existing.at}; {c.get('ref', '')} says "
                            f"'{c.get('quote', '')}'. Is {existing.value!r} still right? {question}")
            who = f"a run nobody was watching ({self.session_id})" if unattended else \
                f"a run that could not ask ({self.session_id})"
            facts.open_question(key, question, options, decides, who)
            return {"ok": False, "pending": True, "key": key, "note": PENDING_NOTE}
        fact = facts.answer(key, fact.value, where="in the conversation")
        return {"ok": True, "key": key, "value": fact.value, "source": facts.describe(fact)}

    def _recommendation(self, key: str) -> str | None:
        pic = PictureStore(self.project_dir).load()
        if pic is None:
            return None
        sides = _ANSWERED_BY.get(key, ())
        hit = next((c for c in pic.claims if c.side in sides), None)
        if hit is not None:
            return hit.sources[0].quote        # the source's own words, never a model's sentence
        if key == "website_part" and pic.website.get("part"):
            return pic.website["part"]
        return None

    async def _contest(self, args: BusinessPictureArgs) -> dict[str, Any]:
        key, ref, quote = (args.key or "").strip(), (args.ref or "").strip(), (args.quote or "").strip()
        refused = self._unknown_key(key)
        if refused:
            return refused
        facts = ProjectFacts(self.project_dir)
        if facts.get(key) is None:
            return {"ok": False, "error": f"nothing is remembered for {key!r}; there is nothing to contest"}
        if not await self._quote_checks_out(ref, quote):
            return {"ok": False, "error": f"the quote was not found at {ref!r}; contest only with "
                                          "words that are really there (a picture claim id or "
                                          "part/rel:line)"}
        fact = facts.contest(key, ref=ref, quote=quote)
        return {"ok": True, "key": key, "contested": fact.contested,
                "note": f"the remembered answer {fact.value!r} no longer holds; it is asked again "
                        "(action=ask) when it decides something"}

    async def _quote_checks_out(self, ref: str, quote: str) -> bool:
        from glyph.knowledge.excerpt import holds, long_enough
        if not ref or not long_enough(quote):
            return False                 # "the" must not void what the person said
        if ref.startswith("c-"):
            pic = PictureStore(self.project_dir).load()
            claim = pic.claim(ref) if pic is not None else None
            return claim is not None and any(holds(quote, s.quote) for s in claim.sources)
        part, sep, rest = ref.partition("/")
        rel, colon, line = rest.rpartition(":")
        if not sep or not colon or not line.isdigit():
            return False
        from glyph.business.picture import picture_parts, quote_at_line
        root = next((p["root_dir"] for p in await picture_parts(self.db, self.project_id)
                     if p["name"] == part), None)
        return root is not None and quote_at_line(root, rel, int(line), quote)
