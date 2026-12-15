"""What an Improve item SERVES — and so whether it is worth proposing, and how it ranks.

The person's attention is budgeted (improve/attention.py). What earns a place is decided by what an
item serves in the business picture (knowledge/business_picture.py): something the person asked
for, a defect, a promise the website makes, an active requirement, a cost, an idea. Each kind is a
rank (SERVES_RANK); an item that serves nothing ranks 0.

- The model may CLAIM `promise` (a picture claim id on side promise/capability), `requirement`
  (an active requirement: "<slug>#<req id>"), `defect` or `cost` (both stand on the finding's own
  file, line and quote, already checked). `asked` and `idea` are set only by code.
- The words it serves are always derived — the claim's quote, the requirement's words, the
  finding's own evidence — never written by the model.
- The gate switches ITSELF off when there is no ready picture (`picture_ready`): a project without
  one behaves exactly as before (memory `autopilot-value-floor`: self-disabling).

Layer-pure: nothing here reaches the engine or the network.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

#: What an item serves, strongest first. A person asked > a defect > a promise or requirement > a
#: cost > an idea > nothing.
SERVES_RANK = {"asked": 5, "defect": 4, "promise": 3, "requirement": 3, "cost": 2, "idea": 1,
               "none": 0}
#: What the model may claim; the rest is set by code.
MODEL_KINDS = ("promise", "requirement", "defect", "cost")
#: The picture sides a `promise` may cite.
PROMISE_SIDES = ("promise", "capability")
#: Why an item is refused by the worth-proposing gate.
SERVES_NOTHING = ("it serves nothing in the business picture — cite a promise or requirement "
                  "claim id, or show the defect")
#: What a result says when the gate is off.
NO_PICTURE = "no business picture yet — not checked for what it serves"


@dataclass(frozen=True)
class Serves:
    kind: str    # a SERVES_RANK key
    ref: str     # claim id | "<slug>#<req id>" | issue number | "" (defect/cost: the finding's own evidence)
    quote: str   # the words it serves, shown on the card

    def to_dict(self) -> dict:
        return asdict(self)


def found_by(p) -> str:
    """Who found it. A proposal stored before `found_by` existed ("") is read off its source: the
    agent tool's own items are a model's; a tool + rule id is a scanner's shape; an adopted issue
    (an issue number and no rule) is a person's. What none of that explains ranks as a model's —
    unknown provenance gets no more trust than an opinion. The tool check comes first because a
    scanner's finding filed AS an issue carries an issue number too."""
    found = (getattr(p, "found_by", "") or "").strip()
    if found:
        return found
    src = getattr(p, "source", None) or {}
    tool = str(src.get("tool") or "").strip()
    if tool == "agent":
        return "model"
    if tool and src.get("rule_id"):
        return "scanner"
    if src.get("issue_number") not in (None, ""):
        return "human"
    return "model"


def serves_of(p) -> Serves:
    """What `p` serves: what was stored with it, else derived from what it is. A build failure or
    a measurement is a defect; an adopted issue or an item the person asked to have filed was
    asked for; an idea is an idea; anything else serves nothing that can be named."""
    src = getattr(p, "source", None) or {}
    stored = src.get("serves")
    if isinstance(stored, dict) and stored.get("kind") in SERVES_RANK:
        return Serves(str(stored["kind"]), str(stored.get("ref") or ""),
                      str(stored.get("quote") or ""))
    evidence = str(src.get("evidence") or "").strip()
    if getattr(p, "category", "") == "build" or found_by(p) in ("scanner", "audit"):
        return Serves("defect", "", evidence or str(getattr(p, "title", "") or ""))
    issue = src.get("issue_number")
    if (issue not in (None, "") and not src.get("rule_id")) or src.get("filed_on_request"):
        return Serves("asked", f"#{issue}" if issue not in (None, "") else "",
                      str(getattr(p, "title", "") or ""))
    if src.get("kind") == "idea":
        # No quote: an idea's title is the model's own words, and a quote is only ever derived
        # text — never shown in quote marks as if someone had said it (final review M8).
        return Serves("idea", "", "")
    return Serves("none", "", "")


def serves_rank(p) -> int:
    return SERVES_RANK.get(serves_of(p).kind, 0)


def picture_ready(picture) -> bool:
    """A picture to judge against: its website or product leg was read."""
    if picture is None:
        return False
    legs = getattr(picture, "legs", None) or {}
    return any(getattr(legs.get(leg), "status", "") == "ok" for leg in ("website", "product"))


def worth_working(p, picture) -> bool:
    """Whether `p` serves something — or there is no ready picture, and the gate is off."""
    return not picture_ready(picture) or serves_rank(p) > 0


def _requirement(project_dir: str, ref: str):
    """The ACTIVE requirement `<slug>#<req id>` names, or None."""
    if "#" not in ref or not project_dir:
        return None
    slug, rid = ref.split("#", 1)
    if not slug or not rid:
        return None
    from glyph.knowledge.requirements import LedgerStore
    try:
        ledger = LedgerStore(project_dir).load(slug)
    except Exception:                                  # noqa: BLE001
        return None
    return next((r for r in ledger.requirements if r.id == rid and r.status == "active"), None)


def validate_serves(arg, item, picture, project_dir: str) -> Serves | str:
    """What the model says an item serves, checked. Returns the Serves (its quote derived here) or
    a refusal. `arg` is `{kind, ref}` (a dict or an object with those attributes); `item` the
    finding, whose file and evidence were already checked against the code."""
    if arg is None:
        return SERVES_NOTHING
    kind = str((arg.get("kind") if isinstance(arg, dict) else getattr(arg, "kind", "")) or "").strip()
    ref = str((arg.get("ref") if isinstance(arg, dict) else getattr(arg, "ref", "")) or "").strip()
    if kind in ("asked", "idea"):
        return f"'{kind}' is set by Glyph, not claimed — {SERVES_NOTHING}"
    if kind not in MODEL_KINDS:
        return f"serves.kind {kind!r} is not one of: {', '.join(MODEL_KINDS)}"
    if kind == "promise":
        claim = picture.claim(ref) if picture is not None and ref else None
        if claim is None:
            return f"no claim {ref!r} in the business picture — cite a claim id it lists"
        if claim.side not in PROMISE_SIDES:
            return f"claim {ref!r} is a {claim.side!r}, not a promise or capability"
        return Serves("promise", ref, claim.text)
    if kind == "requirement":
        req = _requirement(project_dir, ref)
        if req is None:
            return f"no active requirement {ref!r} — cite one as '<slug>#<requirement id>'"
        return Serves("requirement", ref, (req.quote or req.text or "").strip())
    # defect / cost: the finding's own citation is what it serves.
    evidence = str(getattr(item, "evidence", "") or "").strip()
    if not str(getattr(item, "file", "") or "").strip() or not evidence:
        return f"a {kind} needs its evidence — give the file and a quote from it"
    return Serves(kind, "", evidence)


def promise_weight(p, picture) -> int:
    """How much the page a promise stands on matters: an entry page over another page over a
    building block over a blog post. 0 for anything that is not a promise."""
    s = serves_of(p)
    if s.kind != "promise" or picture is None:
        return 0
    claim = picture.claim(s.ref)
    if claim is None or not claim.sources:
        return 1
    src = claim.sources[0]
    if src.kind != "page":
        return 1
    path = src.ref.rsplit(":", 1)[0]
    rel = path.split("/", 1)[1] if "/" in path else path
    from glyph.tools.release_gap import page_role
    return 4 - page_role(rel)
