"""The person's attention is budgeted: a cap on items awaiting a decision, ranked.

A night of reviews could put forty cards in front of the person, and a list nobody can read in a
few minutes is a list nobody reads (docs/harness.md, "Working on its own — the one work list").
At most AWAITING_CAP items wait (`status == "proposed"`). Past that, a model's new idea is written
only when it outranks the weakest item waiting, which is then set aside as `deferred` — "not now":
kept, not dismissed, not counted, and the person can bring it back. Anything that does not outrank
what is waiting is refused, and the model is told so — unless the write comes from a conversation
with the person (`set_aside=True`): someone is there who may have asked for every finding filed
("opret alle opgaverne", 2026-10-14: 18 findings, 5 refused and left as prose), so it is written
`deferred` instead. The budget holds — it does not wait and is not counted — and nothing is lost.

Only a model's write paths (`propose_improvements`, the autopilot's model refills) are capped.
Scanner and audit ingestion (`ProposalStore.replace_*`) is deterministic and replaces its own pile,
so it is not — but what it writes still counts against the cap, because it is still the person's attention.

`picture` (the business picture, or None) weighs a promise by the page it stands on.

Layer-pure: nothing here reaches the engine, the network or the disk."""
from __future__ import annotations

from dataclasses import dataclass, field

from glyph.improve.serves import found_by, promise_weight, serves_rank
from glyph.knowledge.improve import Proposal

#: Items awaiting the person's decision, per project.
AWAITING_CAP = 12

#: The status of an item set aside — by the cap, or by the person saying "not now".
DEFERRED = "deferred"

# --- the rank -----------------------------------------------------------------------------------
# What an item SERVES comes first (improve/serves.py): something the person asked for, then a
# defect, then a promise the website makes or an active requirement, then a cost, then an idea,
# then nothing. Among promises, one on an entry or feature page outranks one on a blog page. After
# that, how far the finding can be trusted before anyone spends an hour on it — who found it, then
# what it cites — and last what kind of work it is. Every term is read off the proposal itself and
# the business picture; with no picture, what each item serves is derived (serves_of) and the order
# is the same for every project.

#: Who found it. A measurement (a scanner, a deterministic audit) before a person's note before a
#: model's opinion.
_FOUND_BY = {"scanner": 2, "audit": 2, "human": 1, "model": 0}

#: What kind of work it is, most urgent first. A category outside this list ranks below all of it.
CATEGORY_ORDER = ("security", "bugfix", "dependencies", "performance", "ux", "ui", "design",
                  "improvement", "research")


def _evidence(p: Proposal) -> int:
    """2 = a file, a line and a quote from it; 1 = a file; 0 = nothing cited."""
    src = p.source or {}
    if not str(src.get("file") or "").strip():
        return 0
    has_line = src.get("line") not in (None, "")
    has_quote = bool(str(src.get("evidence") or "").strip())
    return 2 if has_line and has_quote else 1


#: Who found it — read off the proposal, or off its source for one stored before `found_by`.
_finder = found_by


def rank_key(p: Proposal, picture=None) -> tuple[int, int, int, int, int]:
    """How strongly an item claims the person's attention — higher sorts first. Deterministic and
    pure: (what it serves, the weight of the page a promise stands on, who found it, what it
    cites, what kind of work it is)."""
    cat = (p.category or "").strip()
    cat_rank = len(CATEGORY_ORDER) - CATEGORY_ORDER.index(cat) if cat in CATEGORY_ORDER else 0
    return (serves_rank(p), promise_weight(p, picture), _FOUND_BY.get(_finder(p), 0),
            _evidence(p), cat_rank)


def full_message(cap: int = AWAITING_CAP) -> str:
    # The second sentence is there because the model's instinct on a refusal is to fix and resend —
    # and the only thing it can change that moves the rank is the category, relabelled upward.
    return (f"the list of items awaiting the person is full ({cap}); this does not outrank what "
            f"is waiting. Do not resend it or change its category; report it as not filed.")


def set_aside_message(cap: int = AWAITING_CAP) -> str:
    """What the model is told about items `admit(set_aside=True)` wrote `deferred`. They ARE filed,
    so the refusal's "report it as not filed" would now be a false report to the person."""
    return (f"the list of items awaiting the person is full ({cap}), so these were filed set "
            f"aside (deferred): on the board, not counted as waiting, and the person can bring "
            f"them back. Do not resend them or change their category; report them as filed and "
            f"set aside.")


@dataclass
class Admission:
    """What `admit` decided. `proposals` is the whole ledger to save — in ONE write, so the new
    items and the deferrals they caused land together."""
    proposals: list[Proposal]
    #: new items written, with the waiting item each one set aside (None when a slot was free)
    written: list[tuple[Proposal, Proposal | None]] = field(default_factory=list)
    #: items whose id was already on the board, with nothing changed
    already: list[Proposal] = field(default_factory=list)
    #: new items refused because they do not outrank what is waiting
    refused: list[Proposal] = field(default_factory=list)
    #: new items written `deferred` instead of refused (`set_aside=True`) — never also in `written`
    set_aside: list[Proposal] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.written or self.set_aside)


def admit(existing: list[Proposal], fresh: list[Proposal],
          cap: int | None = AWAITING_CAP, picture=None, set_aside: bool = False) -> Admission:
    """Add model-proposed `fresh` items to `existing` within the cap. Pure: `existing` and `fresh`
    are not mutated; the returned ledger holds copies of any item whose status changed. `cap=None`
    writes every new item and sets nothing aside — for what the person asked to have filed, which
    still counts against the cap afterwards, like a scanner's pile. `set_aside=True` writes an item
    the cap would refuse as `deferred` (`deferred_by: "cap"`) instead — for a conversation with the
    person; the cap and who waits are exactly as without it.

    The batch is taken strongest first, so the free slots go to its best items and a later,
    weaker item of the same batch can never set aside one written a moment earlier. When the list
    is full, the weakest item waiting is the lowest `rank_key`; among equals, the newest — what the
    person has already seen stays where it was."""
    ledger = [Proposal.from_dict(p.to_dict()) for p in existing]
    by_id = {p.id: p for p in ledger}
    out = Admission(proposals=ledger)
    waiting = [p for p in ledger if p.status == "proposed"]

    def key(p: Proposal):
        return rank_key(p, picture)

    for new in sorted(fresh, key=key, reverse=True):     # stable: equal ranks keep their order
        if new.id in by_id:
            out.already.append(by_id[new.id])
            continue
        displaced = None
        if cap is not None and len(waiting) >= cap:
            weakest = min(reversed(waiting), key=key)     # min keeps the first: the newest
            if not key(new) > key(weakest):
                if not set_aside:
                    out.refused.append(new)
                    continue
                kept = Proposal.from_dict(new.to_dict())
                kept.status = DEFERRED
                kept.source = {**(kept.source or {}), "deferred_by": "cap"}
                ledger.append(kept)
                by_id[kept.id] = kept
                out.set_aside.append(kept)
                continue
            weakest.status = DEFERRED
            # Who set it aside: the cap, here; the person, via the defer endpoint. Kept apart so a
            # later refill can bring back what the cap displaced without undoing a person's "not now".
            weakest.source = {**(weakest.source or {}), "deferred_by": "cap"}
            waiting.remove(weakest)
            displaced = weakest
        ledger.append(new)
        by_id[new.id] = new
        waiting.append(new)
        out.written.append((new, displaced))
    return out
