"""The business picture: what the website promises, what the product does and shipped, what the
person said and what the web says — each claim carrying the source it stands on.

docs/harness.md Ring 3: "A derived picture … Recomputed when its sources change; never edited by
hand", "Only sourced claims". So there is no edit surface and no claim without a source: a `Claim`
built with none raises. Everything here is the RECORD; how it is gathered is `glyph.business.picture`.

Stored as `business_picture.json` in the project's Glyph dir, written atomically; a corrupt file is
quarantined as `.bak`, `.bak.1`, … (knowledge/atomic_json.py) and the picture recomputed.

A claim IS its quote (HARD RULE: never invent real-world claims): `Claim.text` is always the first
source's verbatim excerpt — a model-written sentence cannot be stored as a claim at all — and the
claim is labelled by its `side`, a topic from the fixed set SIDES.

Layer-pure: no glyph.agent imports.
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

from glyph.knowledge.atomic_json import load_object, save_object

#: The legs of the picture, in the order they are shown.
LEGS = ("website", "product", "record", "said", "web")
STATUSES = ("ok", "none", "unavailable", "failed", "not_run")
SOURCE_KINDS = ("page", "readme", "pr", "commit", "fact", "requirement", "web")
#: Which leg each side of a claim belongs to — a leg recomputed replaces exactly its own claims.
SIDE_LEG = {"promise": "website", "capability": "product", "shipped": "record",
            "requirement": "said", "answer": "said", "audience": "web", "adjacent": "web"}
SIDES = tuple(SIDE_LEG)
MAX_QUOTE = 300
#: The stored format. A picture saved in an older one is recomputed, never shown: before 2, an
#: extracted claim's text was the model's own sentence.
FORMAT = 2


@dataclass(frozen=True)
class Source:
    kind: str    # "page" | "readme" | "pr" | "commit" | "fact" | "requirement" | "web"
    ref: str     # "<part>/<rel>:<line>" | PR url | "<part>@<sha7>" | fact key | "<slug>#<req id>" | url
    quote: str   # the literal text at that source, ≤ 300 chars
    at: str      # UTC date the source carries (commit date, answer date, retrieval date)


def claim_id(side: str, ref: str, quote: str) -> str:
    """Stable while its source is unchanged: the same side, place and words give the same id."""
    return "c-" + hashlib.sha1(f"{side}|{ref}|{quote}".encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class Claim:
    id: str
    side: str            # the topic label, one of SIDES
    text: str            # ALWAYS sources[0].quote — the claim is its quote
    sources: tuple[Source, ...]
    #: For a remembered answer that evidence contradicts: {"ref", "quote", "at"}; else None.
    contested: Optional[dict] = None

    def __post_init__(self):
        if not self.sources:
            raise ValueError(f"a claim without a source is not part of the picture: {self.text!r}")
        if self.side not in SIDE_LEG:
            raise ValueError(f"unknown side {self.side!r}")
        if self.text != self.sources[0].quote:
            raise ValueError("a claim's text is its source's quote, never a sentence of its own")

    @classmethod
    def make(cls, side: str, sources, *, contested: Optional[dict] = None) -> "Claim":
        sources = tuple(sources)
        if not sources:
            raise ValueError("a claim without a source is not part of the picture")
        first = sources[0]
        return cls(id=claim_id(side, first.ref, first.quote), side=side, text=first.quote,
                   sources=sources, contested=contested)

    @property
    def leg(self) -> str:
        return SIDE_LEG[self.side]


@dataclass
class Leg:
    status: str          # "ok" | "none" | "unavailable" | "failed" | "not_run"
    why: str = ""        # plain words; required for every status except "ok"
    inputs: str = ""     # the fingerprint this leg was computed from
    computed_at: str = ""

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ValueError(f"unknown leg status {self.status!r}")
        if self.status != "ok" and not (self.why or "").strip():
            raise ValueError(f"a leg that is {self.status!r} must say why")


@dataclass
class Picture:
    project_id: str
    website: dict = field(default_factory=dict)       # {"part", "root", "source"} or {}
    legs: dict = field(default_factory=dict)          # leg name -> Leg
    claims: list = field(default_factory=list)        # list[Claim]
    dropped: dict = field(default_factory=dict)       # leg -> candidates dropped (quote did not check out)
    open_questions: list = field(default_factory=list)

    def claims_of(self, leg: str) -> list[Claim]:
        return [c for c in self.claims if c.leg == leg]

    def claim(self, cid: str) -> Optional[Claim]:
        return next((c for c in self.claims if c.id == cid), None)

    def to_dict(self) -> dict:
        return {"format": FORMAT, "project_id": self.project_id, "website": dict(self.website),
                "legs": {k: asdict(v) for k, v in self.legs.items()},
                "claims": [{"id": c.id, "side": c.side, "text": c.text,
                            "sources": [asdict(s) for s in c.sources],
                            **({"contested": dict(c.contested)} if c.contested else {})}
                           for c in self.claims],
                "dropped": dict(self.dropped), "open_questions": list(self.open_questions)}

    @classmethod
    def from_dict(cls, d: dict) -> "Picture":
        legs = {}
        for k, v in (d.get("legs") or {}).items():
            if k in LEGS and isinstance(v, dict):
                status = str(v.get("status") or "not_run")
                why = str(v.get("why") or "")
                legs[k] = Leg(status=status, why=why or ("" if status == "ok" else "not recorded"),
                              inputs=str(v.get("inputs") or ""),
                              computed_at=str(v.get("computed_at") or ""))
        claims = []
        for c in d.get("claims") or []:
            srcs = tuple(Source(kind=str(s.get("kind", "")), ref=str(s.get("ref", "")),
                                quote=str(s.get("quote", "")), at=str(s.get("at", "")))
                         for s in (c.get("sources") or []) if isinstance(s, dict))
            claims.append(Claim(id=str(c["id"]), side=str(c["side"]), text=str(c.get("text", "")),
                                sources=srcs,
                                contested=c["contested"] if isinstance(c.get("contested"), dict) else None))
        return cls(project_id=str(d.get("project_id") or ""), website=dict(d.get("website") or {}),
                   legs=legs, claims=claims,
                   dropped={str(k): int(v) for k, v in (d.get("dropped") or {}).items()},
                   open_questions=[q for q in d.get("open_questions") or [] if isinstance(q, dict)])


class PictureStore:
    """`business_picture.json` in the project's Glyph dir."""

    def __init__(self, project_dir: str):
        self.path = Path(project_dir) / "business_picture.json"

    def load(self) -> Picture | None:
        data = load_object(self.path)
        if not data:
            return None
        if data.get("format") != FORMAT:
            return None               # an older format is recomputed, never shown
        try:
            return Picture.from_dict(data)
        except (KeyError, TypeError, ValueError, AttributeError):
            # Parsed, but not a picture any more (a hand edit, a format from elsewhere): kept aside
            # like a corrupt file, and recomputed — never a half-read picture.
            from glyph.knowledge.atomic_json import quarantine
            quarantine(self.path)
            return None

    def save(self, p: Picture) -> None:
        save_object(self.path, p.to_dict())
