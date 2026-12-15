"""The interview and the ledger, as tools. Code allocates ids, checks quotes, refuses to settle an
area with an open question and refuses to confirm while an area is open — so "done asking" is
decided here, not by a model reading a prompt."""
from __future__ import annotations

import json
from dataclasses import asdict

from pydantic import BaseModel, Field

from glyph.knowledge.requirements import (Decision, LedgerStore, area_id, ledger_summary,
                                          open_questions, quote_in)
from glyph.tools.base import Tool


class _LedgerMixin:
    def _store(self) -> LedgerStore | None:
        return LedgerStore(self.fallback_dir) if getattr(self, "fallback_dir", None) else None

    def _no_ledger(self) -> bool:
        """Every tool here writes through LedgerStore.save, which CREATES the file. That meant any
        chat session running these tools could be flipped into ledger mode by one call — and once
        the file exists the session's phase resolution, plan review, run gate and phase stops all
        change behaviour. `scope_skip_rest` and `scope_confirm` were the worst of it: a confirmed
        ledger with zero areas is a session that has "finished" an interview that never happened.
        A ledger comes into existence in exactly two places — the engine's arming of a fresh
        project build, and `plan_project`. Every tool here refuses without one."""
        st = self._store()
        return st is None or not self.session_id or not st.exists(self.session_id)

    def _init(self):
        self.db = None
        self.session_id = None
        self.fallback_dir = None


_NA = {"ok": False, "error": "requirements are not available in this context"}
_NO_LEDGER = {"ok": False, "error": (
    "this session has no full-project plan, so there is no requirements ledger to change. Ask the "
    "person whether they want one planned (plan_project) — starting one is their decision, not "
    "something a requirements tool does on its own.")}


class AreaQuestion(BaseModel):
    question: str
    options: list[str] = Field(default_factory=list)
    recommended: str = ""
    multi: bool = False


class AskAreaArgs(BaseModel):
    area: str = Field(..., description="The project area these questions settle (e.g. 'Units').")
    intro: str = Field("", description="One or two sentences on why these questions matter.")
    questions: list[AreaQuestion] = Field(..., description="1-8 questions, each with options and ONE recommended option.")


class AskAreaTool(_LedgerMixin, Tool):
    name = "ask_area"
    description = ("Ask the person every open question about ONE project area at once, each with "
                   "options and your recommended option. Pauses until they answer.")
    args_model = AskAreaArgs
    waits_for_human = True

    def __init__(self):
        self._init()
        self.asker = None

    async def run(self, args: AskAreaArgs) -> dict:
        st = self._store()
        if st is None or self.asker is None or not self.session_id:
            return _NA
        if self._no_ledger():
            return _NO_LEDGER
        qs = list(args.questions or [])
        if not 1 <= len(qs) <= 8:
            return {"ok": False, "error": "ask between 1 and 8 questions per area"}
        # A decision row is keyed by its question TEXT (that is how a card answer finds it, and how
        # a re-ask matches an open row). Two questions with identical text therefore collapse onto
        # ONE row: the person answers both on the card, the first answer lands, the second is
        # silently thrown away, and the area settles as if everything had been asked.
        _dupes = {q.question for q in qs if sum(1 for o in qs if o.question == q.question) > 1}
        if _dupes:
            return {"ok": False, "error": ("two questions in this call have the same text, so one "
                    "of the answers would be lost — give each its own wording: "
                    + "; ".join(sorted(_dupes)))}
        for q in qs:
            if not q.options:
                return {"ok": False, "error": f"question '{q.question}' has no options"}
            if q.recommended not in q.options:
                return {"ok": False, "error": (f"recommended '{q.recommended}' for '{q.question}' is "
                                               f"not one of its options {q.options}")}
        aid = area_id(args.area)
        led = st.load(self.session_id)
        if not any(a.id == aid for a in led.areas):
            from glyph.knowledge.requirements import Area
            led.areas.append(Area(id=aid, name=args.area.strip()))
        # Re-asking an area REPLACES its open questions, it does not pile more on top. An
        # ANSWERED decision is history and is never touched, whatever area it's in. Within this
        # area: a still-open decision whose question text matches one asked again is updated in
        # place (options/recommended may have changed) so the later answer lands on it; a
        # still-open decision whose question is NOT asked again is stale — the model re-asking the
        # area is deciding what its open questions are now — and is dropped. Without this, a
        # second ask_area call on the same area (the normal path after a free-text reply) appended
        # duplicate open rows, the person's card answer landed on the OLD row via the
        # first-unanswered-match below, and the NEW row stayed open forever — area_settle then
        # refused for a question the person had just answered.
        history = [d for d in led.decisions if not (d.area == aid and not d.answer)]
        still_open = {d.question: d for d in led.decisions if d.area == aid and not d.answer}
        fresh_open = []
        for q in qs:
            d = still_open.get(q.question)
            if d is not None:
                d.options, d.recommended = list(q.options), q.recommended
                fresh_open.append(d)
            else:
                fresh_open.append(Decision(area=aid, question=q.question, options=list(q.options),
                                           recommended=q.recommended, answer="",
                                           took_recommendation=False, by=""))
        led.decisions = history + fresh_open
        st.save(self.session_id, led)
        extra = {"area": args.area, "intro": args.intro,
                 "questions": [q.model_dump() for q in qs]}
        raw = await self.asker(f"{args.area}: {args.intro}".strip(": "), [], False, extra)
        answers, unmatched = _card_answers(raw, qs)
        if answers is None:
            return {"ok": True, "area": args.area, "answers": None, "free_text": raw or ""}
        if not answers and unmatched:
            return {"ok": False, "error": ("these answers don't match any open question in this "
                    "area, ask again: " + "; ".join(unmatched))}
        led = st.load(self.session_id)
        for a in answers:
            for d in led.decisions:
                if d.area == aid and d.question == a["question"] and not d.answer:
                    d.answer, d.took_recommendation, d.by = a["answer"], a["took_recommendation"], "user"
                    break
        st.save(self.session_id, led)
        return {"ok": True, "area": args.area, "answers": answers, "free_text": None,
                "unmatched": unmatched}


def _card_answers(raw: str, qs: list[AreaQuestion]) -> tuple[list[dict] | None, list[str] | None]:
    """A card submission is JSON {"answers": [{question, answer}]}; anything else is typed text.

    Returns (matched, unmatched): `matched` is None when `raw` isn't a card at all (free text).
    `unmatched` lists question texts from the card that matched none of THIS call's questions —
    dropping those silently would read as a real empty answer, which is indistinguishable from
    "the person answered nothing" and would let the caller proceed on data that was never
    recorded."""
    try:
        data = json.loads(raw or "")
    except (ValueError, TypeError):
        return None, None
    if not isinstance(data, dict) or not isinstance(data.get("answers"), list):
        return None, None
    rec = {q.question: q.recommended for q in qs}
    out, unmatched = [], []
    for a in data["answers"]:
        if not isinstance(a, dict):
            continue
        qtext = a.get("question")
        if qtext in rec:
            ans = str(a.get("answer") or "")
            out.append({"question": qtext, "answer": ans, "took_recommendation": ans == rec[qtext]})
        else:
            unmatched.append(qtext)
    return out, unmatched


class ReqItem(BaseModel):
    area: str
    text: str
    kind: str = "feature"
    source: str = "interview"
    quote: str = ""
    decision: str = ""


class ReqAddArgs(BaseModel):
    items: list[ReqItem] = Field(..., description="Requirements to add. source=message needs the person's exact quote.")


class ReqAddTool(_LedgerMixin, Tool):
    name = "req_add"
    description = "Add requirements to the ledger (ids are assigned for you)."
    args_model = ReqAddArgs

    def __init__(self):
        self._init()
        self.messages_provider = None

    async def run(self, args: ReqAddArgs) -> dict:
        st = self._store()
        if st is None or not self.session_id:
            return _NA
        if self._no_ledger():
            return _NO_LEDGER
        msgs = await self.messages_provider() if self.messages_provider else []
        keep, refused = [], []
        for it in args.items:
            if it.source == "message" and not quote_in(it.quote, msgs):
                refused.append({"text": it.text, "reason": (
                    "that quote is not in any of your messages — use source=interview for "
                    "something the person answered, or quote their exact words")})
                continue
            keep.append(it.model_dump())
        # Duplicates come back NAMED. LedgerStore.add skips a candidate that is already stored, and
        # reporting only `added` left the model unable to tell "already in the ledger" from "not
        # stored" — so it re-sent the same items, or recorded the requirement a second time with
        # different wording to force an id.
        added, dupes = (st.add_reporting_duplicates(self.session_id, keep) if keep else ([], []))
        out = {"ok": True, "added": [asdict(r) for r in added],
               "duplicates": [asdict(r) for r in dupes], "refused": refused}
        if dupes:
            out["note"] = ("already in the ledger under these ids, nothing was added for them: "
                           + ", ".join(f"{r.id} ({r.text})" for r in dupes))
        return out


class ReqUpdateArgs(BaseModel):
    id: str
    text: str | None = None
    kind: str | None = None
    area: str | None = None


class ReqUpdateTool(_LedgerMixin, Tool):
    name = "req_update"
    description = "Change one requirement's text, kind or area."
    args_model = ReqUpdateArgs

    def __init__(self):
        self._init()

    async def run(self, args: ReqUpdateArgs) -> dict:
        st = self._store()
        if st is None or not self.session_id:
            return _NA
        if self._no_ledger():
            return _NO_LEDGER
        r = st.update(self.session_id, args.id, text=args.text, kind=args.kind, area=args.area)
        return {"ok": r is not None, **({"requirement": asdict(r)} if r else {"error": f"no {args.id}"})}


class ReqDropArgs(BaseModel):
    id: str
    reason: str


class ReqDropTool(_LedgerMixin, Tool):
    name = "req_drop"
    description = ("Drop a requirement you or the interview added (kept on record with the "
                   "reason). A requirement quoted from the person's own message can only be "
                   "dropped by them.")
    args_model = ReqDropArgs

    def __init__(self):
        self._init()

    async def run(self, args: ReqDropArgs) -> dict:
        st = self._store()
        if st is None or not self.session_id:
            return _NA
        if self._no_ledger():
            return _NO_LEDGER
        # The gate that makes a plan cover the project shows the planner exactly which requirement
        # has no task, in the person's own words — and `req_drop` was the way out of it. Dropping
        # what the person actually wrote is not a planning decision at all; it changes the project.
        led = st.load(self.session_id)
        r = next((x for x in led.requirements if x.id == args.id and x.status == "active"), None)
        if r is not None and r.source == "message":
            return {"ok": False, "error": (
                f"{args.id} is the person's own words (“{r.quote or r.text}”) — only they can drop "
                f"it. Ask them about it (ask_area) and drop it if they say so, or plan a task that "
                f"delivers it.")}
        ok = st.drop(self.session_id, args.id, args.reason)
        return {"ok": ok} if ok else {"ok": False, "error": f"no active requirement {args.id}"}


class AreaSettleArgs(BaseModel):
    area: str


class AreaSettleTool(_LedgerMixin, Tool):
    name = "area_settle"
    description = "Mark a project area as settled once every question about it is answered."
    args_model = AreaSettleArgs

    def __init__(self):
        self._init()

    async def run(self, args: AreaSettleArgs) -> dict:
        st = self._store()
        if st is None or not self.session_id:
            return _NA
        if self._no_ledger():
            return _NO_LEDGER
        led = st.load(self.session_id)
        aid = area_id(args.area)
        area = next((a for a in led.areas if a.id == aid), None)
        if area is None:
            return {"ok": False, "error": f"no area '{args.area}'"}
        still = open_questions(led, aid)
        if still:
            return {"ok": False, "error": "these questions are still unanswered: "
                    + "; ".join(d.question for d in still)
                    + ". Record the person's answers first (or ask them)."}
        area.status, area.settled_by = "settled", "user"
        st.save(self.session_id, led)
        return {"ok": True, "open_areas": [a.name for a in led.areas if a.status != "settled"]}


class LedgerStatusArgs(BaseModel):
    pass


class LedgerStatusTool(_LedgerMixin, Tool):
    name = "ledger_status"
    description = "Read the requirements ledger: areas, requirements, open questions."
    args_model = LedgerStatusArgs

    def __init__(self):
        self._init()

    async def run(self, args: LedgerStatusArgs) -> dict:
        st = self._store()
        if st is None or not self.session_id:
            return _NA
        if self._no_ledger():
            return _NO_LEDGER
        led = st.load(self.session_id)
        return {"ok": True, "summary": ledger_summary(led), "confirmed": led.confirmed,
                "areas": [asdict(a) for a in led.areas],
                "requirements": [asdict(r) for r in led.requirements],
                "open_questions": [asdict(d) for d in led.decisions if not d.answer]}


class ScopeConfirmArgs(BaseModel):
    summary: str = Field(..., description="Short summary for the person: how many requirements in which areas.")
    confirm_label: str = Field(..., description="Option meaning 'yes, that is everything' in the person's language.")
    more_label: str = Field(..., description="Option meaning 'something is missing' in the person's language.")


class ScopeConfirmTool(_LedgerMixin, Tool):
    name = "scope_confirm"
    description = "When every area is settled: show the person the summary and ask whether anything is missing."
    args_model = ScopeConfirmArgs
    waits_for_human = True
    ends_turn_on_ok = True

    def __init__(self):
        self._init()
        self.asker = None

    async def run(self, args: ScopeConfirmArgs) -> dict:
        st = self._store()
        if st is None or self.asker is None or not self.session_id:
            return _NA
        if self._no_ledger():
            return _NO_LEDGER
        led = st.load(self.session_id)
        open_areas = [a.id for a in led.areas if a.status != "settled"]
        if not led.areas or open_areas:
            return {"ok": False, "error": "areas still open: " + (", ".join(open_areas) or "no areas yet")}
        # confirm_default: when nobody is watching this run, the engine's unattended asker has no
        # person to click a button, so it echoes THIS back — an unattended run confirms its own
        # summary, the same "answer its own gate" reasoning Glyph already uses everywhere else it
        # asks something with nobody there to answer.
        answer = await self.asker(args.summary, [args.confirm_label, args.more_label], False,
                                  {"confirm_default": args.confirm_label})
        if (answer or "").strip() == args.confirm_label.strip():
            led = st.load(self.session_id)
            led.confirmed = True
            st.save(self.session_id, led)
            return {"ok": True, "confirmed": True, "end_turn": True,
                    "note": "Requirements confirmed — this turn ends now and planning continues automatically."}
        return {"ok": True, "confirmed": False, "end_turn": False, "answer": answer or ""}


class ScopeSkipRestArgs(BaseModel):
    quote: str = Field(..., description="The person's exact words asking to stop the questions.")


class ScopeSkipRestTool(_LedgerMixin, Tool):
    name = "scope_skip_rest"
    description = ("The person asked to stop the questions: settle every open area with your "
                   "recommended answers (recorded as defaults, not as their decisions).")
    args_model = ScopeSkipRestArgs

    def __init__(self):
        self._init()

    async def run(self, args: ScopeSkipRestArgs) -> dict:
        st = self._store()
        if st is None or not self.session_id:
            return _NA
        if self._no_ledger():
            return _NO_LEDGER
        led = st.load(self.session_id)
        for d in led.decisions:
            if not d.answer:
                d.answer, d.took_recommendation, d.by = d.recommended, True, "skip"
        for a in led.areas:
            if a.status != "settled":
                a.status, a.settled_by = "settled", "skip"
        led.confirmed, led.skip_quote = True, args.quote
        st.save(self.session_id, led)
        return {"ok": True, "confirmed": True}
