"""The ATTENTION list as work on the improve board — `health` proposals, `audit_kind='observed'`.

`journeys/report.py`'s mirror for the recorder, and deliberately the same shape: a pure function
from what was observed to what a person could pick up, with the decision about WHETHER to file left
entirely to the caller. Nothing here judges anything either — `classify` already decided which list
a fact is on, and this module asks it again rather than re-reading the status, so a caller that
hands over a whole recording still cannot file a 200 as a defect.

`health` is already in `_AUTOPILOT_SUBJECTIVE` (server.py), so these are shift-pickable with no
further wiring, and they are advisory: a human reviews the fix.

What this module does NOT decide, and must not be made to: whether the run that produced these
facts observed anything at all. An empty list here and an empty list from a browser that never
reached the app are the same object, and `replace_audit_kind(kind, [])` DELETES the kind's proposed
findings — so the caller keeps that distinction (`Saved`, `StableResult`) and only calls this when
it has a recording. Re-deriving it from `len(facts)` is the one way to get this wrong."""
from __future__ import annotations

import hashlib

from glyph.knowledge.improve import Proposal
from glyph.observe.classify import CHARACTERIZATION, DEFECT, ERROR_KINDS, classify

__all__ = ["AUDIT_KIND", "findings_to_proposals"]

#: The `source.audit_kind` every proposal from a recording carries. One kind for the whole
#: capability rather than one per journey, because `replace_audit_kind` refreshes by kind: what a
#: recording says about the app is refreshed as a whole, from every recording on disk.
AUDIT_KIND = "observed"

#: How much of one error message reaches a board card. The full text is on the recording, and a
#: stack trace pasted whole makes the card unreadable.
_MESSAGE_CHARS = 300


def _area(fact) -> str:
    """The route this fact is about — never empty.

    A SUBJECTIVE proposal with a blank area has no scope a fix could be held to, so
    `improve/dispatch.py::path_for` sends it to Plan instead of Fix — a whole task tree for what is
    one broken route. `url_pattern` is already a path (`canon_path` returns at least "/"), so the
    fallback below is a belt on a fact that was hand-edited into a file, not a case this code can
    otherwise produce."""
    return str(getattr(fact, "url_pattern", "") or "").strip() or "/"


def _said(fact) -> list[str]:
    """What the defect actually said, trimmed for a card.

    Only the two runs' agreed messages are on the fact at all (`stable.py`), so nothing here can
    publish a string one run happened to print."""
    return [m.strip()[:_MESSAGE_CHARS] for m in (getattr(fact, "messages", ()) or []) if m.strip()]


def _title(fact) -> str:
    area = _area(fact)
    if getattr(fact, "kind", "") in ERROR_KINDS:
        return f"a script error on {area}"[:120]
    method = str(getattr(fact, "method", "") or "").upper() or "GET"
    return f"{method} {area} answers {int(getattr(fact, 'status', 0) or 0)}"[:120]


def _change(fact) -> str:
    """What to go and do — phrased as the question the evidence actually raises.

    A 4xx the app fired at itself is the one case where the fix is genuinely open: the app asking
    for something it does not have is evidence of a defect, not proof of one (a 401 before sign-in
    and a 404 behind a feature flag are both ordinary), so the change names both directions rather
    than assuming the resource is the thing that is missing."""
    area = _area(fact)
    if getattr(fact, "kind", "") in ERROR_KINDS:
        return f"Find what throws on {area} and stop it throwing."
    status = int(getattr(fact, "status", 0) or 0)
    if status >= 500:
        return f"Find why {area} fails and make it answer without a {status}."
    return (f"Find why the app requests {area} and either make that exist or stop asking for it.")


def findings_to_proposals(facts, *, journey: str, part: str = "") -> list[Proposal]:
    """The facts that need a person, as board work. Everything else is dropped.

    `journey` is evidence, not identity: it is on the proposal and in its rationale, because "the
    app did this while THIS flow ran" is what a reader needs to reproduce it — but it is not in the
    id. One behaviour observed by two journeys is ONE defect in the app, and two cards for it would
    have to be fixed, dismissed and swept twice. The cost is that such a card names one journey
    (whichever recording the caller passed first) while a second recording also witnessed it; the
    recordings themselves keep both.

    The id is otherwise the fact's own key — kind, method, route, status — so re-recording an app
    that has not changed produces the same ids, and `replace_audit_kind` therefore recognises a
    finding that is already being worked instead of filing it again beside itself."""
    out: list[Proposal] = []
    for fact in facts or []:
        verdict = classify(fact)
        if verdict == CHARACTERIZATION:
            # Asked again rather than trusted: `lists` already split them, and a caller that hands
            # over a whole recording must not be able to file "this is what happens today" as work.
            continue
        area, kind = _area(fact), str(getattr(fact, "kind", "") or "response")
        method = str(getattr(fact, "method", "") or "").upper()
        status = int(getattr(fact, "status", 0) or 0)
        pid = hashlib.sha1(f"health|{AUDIT_KIND}|{kind}|{method}|{area}|{status}"
                           .encode("utf-8")).hexdigest()[:16]
        said = _said(fact)
        rationale = (f"Observed in both runs of the {journey} journey, so it is not a one-off. "
                     + (f"{area} threw a script error." if kind in ERROR_KINDS
                        else f"{method or 'GET'} {area} answered {status}."))
        if said:
            rationale += "\n\n" + "\n".join(said)
        out.append(Proposal(
            id=pid, category="health", area=area, title=_title(fact), rationale=rationale,
            planned_change=_change(fact), tier="subjective",
            source={"audit_kind": AUDIT_KIND, "severity": "high" if verdict == DEFECT else "med",
                    "url": area, "journey": journey, "kind": kind, "method": method,
                    "status": status, "messages": said},
            est_risk="med", status="proposed", part=part, found_by="audit"))
    return out
