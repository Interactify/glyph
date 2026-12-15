"""`propose_improvements` tool — the agent's write path onto the Improve board.

A review done in chat produces prose that dies in the transcript. The Improve board is the
machinery for taking findings one at a time — one item, one Fix, one branch, one PR, tested
separately — but nothing let the agent PUT anything there: it could keep a `checklist`,
`remember`, never add a board item. This closes that gap.

The board itself IS the approval: the user reads the list and presses Fix on what they want,
dismisses the rest. This tool does not gate on a confirmation before writing — writing with
status 'proposed' is exactly as far as it goes.

Mirrors the conventions of the existing deterministic proposal sources (`improve/scan.py`,
`improve/review.py`, `improve/integration_scan.py`) rather than inventing new ones: same
Proposal shape, same stable-id-via-hash idea, and an additive write — never replacing an existing
proposal — so a scanner's or an earlier chat's findings are never disturbed. The one change it may
make to an existing item is the cap's (improve/attention.py): past AWAITING_CAP items waiting for
the person, a stronger new item sets the weakest waiting one aside as `deferred`, in the same save.
In a conversation with the person, an item the cap would refuse is written `deferred` instead.
"""
from __future__ import annotations

import hashlib
import os
from typing import Optional

from pydantic import BaseModel, Field

from glyph import config
# Resolving a cited path and matching a quote are shared with the answer-citation check.
from glyph.agent.citations import MAX_FILE_BYTES
from glyph.agent.citations import resolve_in_root as _resolve_in_root
from glyph.agent.citations import squash as _squash
from glyph.agent.second_opinion import SECOND_OPINION_TIMEOUT_S
from glyph.improve.attention import AWAITING_CAP, admit, full_message, set_aside_message
from glyph.improve.dispatch import _root_for
from glyph.improve.finding_check import (FULL, CheckLog, apply_verdicts, check_rows,
                                         check_summary, count_verdicts)
from glyph.improve.rejections import match_dismissed, proposal_text, refusal
from glyph.improve.serves import (MODEL_KINDS, NO_PICTURE, PROMISE_SIDES, SERVES_NOTHING, Serves,
                                  picture_ready, validate_serves)
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.tools.base import Tool

_VALID_TIERS = {"verifiable", "subjective", "advisory"}
_VALID_RISK = {"low", "med", "high"}
#: A review can easily surface a dozen items in one pass; this is comfortably above that while
#: still bounding one call. Chosen to match improve/scan.py's per-category cap (_SCAN_CAP=25).
MAX_BATCH = 20
#: Embedding is synchronous CPU work (and, the very first time, a model download). Past this the
#: check falls back to word overlap rather than hold the run; the embedding keeps going in its
#: thread and the next call finds the model loaded.
EMBED_TIMEOUT_S = 10.0
#: Said, and nothing filed, when no second check is wired (the tool outside a run).
NO_CHECKER = "no second check is available in this context; nothing filed"
#: The claims a refused batch's template lists: enough to choose from, bounded so a big picture
#: does not turn every refusal into a long read.
MAX_TEMPLATE_CLAIMS = 20
TEMPLATE_CLAIM_CHARS = 120
#: Said when a refusal carries a template.
TEMPLATE_NOTE = ("each rejected item lists ALL its errors — correct them all and resend only the "
                 "rejected items, shaped like `template`")

def _project_dir(project_id: str) -> str:
    """Where a project's app data (incl. the proposal ledger) lives — mirrors server.project_dir
    and improve/dispatch.project_dir (each layer keeps its own copy rather than reaching across
    layers for it)."""
    return os.path.join(config.GLYPH_HOME, "projects", project_id)


def _pid(part: str, category: str, area: str, title: str) -> str:
    """Stable identity for the SAME recommendation, so a dismissed item stays dismissed across
    re-proposals instead of coming back to life under a new id. Mirrors integration_scan._pid's
    hashing convention and review.py's (area|category|title) key, with `part` folded in too since
    two parts of one solution can otherwise share every other field."""
    key = f"{part}|{category}|{area}|{title}"
    return "agent-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


class ServesClaim(BaseModel):
    kind: str = Field(
        ...,
        description=("What this item serves: 'promise' (something the website promises), "
                     "'requirement' (an active requirement), 'defect' or 'cost' (shown by the "
                     "item's own file and evidence)."),
    )
    ref: str = Field(
        default="",
        description=("promise: a claim id from the business picture; requirement: "
                     "'<slug>#<requirement id>'; defect/cost: leave empty."),
    )


class ProposedItem(BaseModel):
    part: str = Field(
        default="",
        description=(
            "Which repository this concerns. REQUIRED whenever the project has more than one "
            "part — a proposal that omits it can never be fixed, because the fix has nowhere to "
            "check out and commit. Leave empty only for a single-repository project."
        ),
    )
    area: str = Field(
        default="",
        description=(
            "Where in that repository — a file, directory, or component name. REQUIRED when "
            "tier='subjective': a whole-project subjective change can't be auto-scoped."
        ),
    )
    category: str = Field(
        ...,
        description=(
            "One of: bugfix, security, dependencies, performance, ui, ux, design, improvement, "
            "research. Anything else is rejected rather than invented."
        ),
    )
    tier: str = Field(
        ...,
        description=(
            "'verifiable' — mechanical and machine-checkable, runs autonomously (the `harden` "
            "skill). 'subjective' — needs a judgement call, runs `improve-code`, REQUIRES 'area'. "
            "'advisory' — not auto-fixable at all, just recorded for a person to read and act on. "
            "A large architectural or design change is 'subjective' or 'advisory', NEVER "
            "'verifiable' — marking it verifiable sends an unattended run at something nobody can "
            "check the result of."
        ),
    )
    title: str = Field(default="", description="Short, specific summary shown on the board.")
    rationale: str = Field(
        default="",
        description=(
            "Why this matters, and how you would know it worked. Both Fix and the verifier work "
            "from this — without a way to tell success from failure, neither has a target."
        ),
    )
    planned_change: str = Field(
        default="",
        description="What to actually change, concretely. Fix works from this, not the rationale.",
    )
    est_risk: str = Field(default="med", description="'low', 'med', or 'high'. Defaults to 'med'.")
    file: str = Field(
        default="",
        description=(
            "The file this concerns, relative to that part's repository. Checked: a path that "
            "isn't in the named part is rejected, because that is how a finding about one "
            "repository ends up filed against another."
        ),
    )
    line: Optional[int] = Field(
        default=None,
        description="Optional line number. Checked against the file's actual length.",
    )
    evidence: Optional[str] = Field(
        default=None,
        description=(
            "A short literal quote from 'file' that shows the finding is real — the dependency "
            "line, the call, the missing guard. Checked: it must actually appear in that file. "
            "Quote it, don't describe it. Whitespace differences are tolerated."
        ),
    )
    serves: Optional[ServesClaim] = Field(
        default=None,
        description=("What this serves in the business picture. When the project has one, an "
                     "item that serves nothing is refused."),
    )


class ProposeImprovementsArgs(BaseModel):
    proposals: list[ProposedItem] = Field(
        ...,
        description=(
            f"One entry per DISTINCT recommendation — call this ONCE with the whole list from a "
            f"review, not once per item. Up to {MAX_BATCH} per call."
        ),
    )


def _validate(item: ProposedItem, part_names: set[str] | None, valid_categories: set[str]) -> list[str]:
    """Per-item content validation: EVERY error the item has, or [] when it is fine. All of them,
    not the first — one rejection must be enough to correct an item in one resend (2026-10-11:
    three tries, ~13k / 18k / 20k+ characters each, because each answer named one missing field).
    Deliberately never raises — one bad item in a batch must not cost the other eleven."""
    errors: list[str] = []
    if not (item.title or "").strip():
        errors.append("title is required")
    if not (item.rationale or "").strip():
        errors.append("rationale is required — why this matters, and how you'd know it worked")
    if not (item.planned_change or "").strip():
        errors.append("planned_change is required — what to actually change")
    category = (item.category or "").strip()
    if category not in valid_categories:
        errors.append(f"category {category!r} is not one of: {', '.join(sorted(valid_categories))}")
    tier = (item.tier or "").strip()
    if tier not in _VALID_TIERS:
        errors.append(f"tier {tier!r} must be one of: {', '.join(sorted(_VALID_TIERS))}")
    if tier == "subjective" and not (item.area or "").strip():
        errors.append("area is required when tier is 'subjective' — a whole-project subjective "
                      "change can't be auto-scoped")
    part_error = _part_error(item, part_names)
    if part_error:
        errors.append(part_error)
    est_risk = (item.est_risk or "med").strip() or "med"
    if est_risk not in _VALID_RISK:
        errors.append(f"est_risk {est_risk!r} must be one of: {', '.join(sorted(_VALID_RISK))}")
    return errors


def _part_error(item: ProposedItem, part_names: set[str] | None) -> str | None:
    """Why the item's `part` names no repository of this project, or None. Kept apart from the
    rest of `_validate` because its citation can only be checked once the part is known."""
    if part_names is None:
        return None
    part = (item.part or "").strip()
    if not part:
        return f"part is required — this project has more than one repository ({', '.join(sorted(part_names))})"
    if part not in part_names:
        return f"part {part!r} is not one of this project's repositories: {', '.join(sorted(part_names))}"
    return None


#: Reading a file to check one citation must not stall a review on a stray 200 MB artifact.
MAX_EVIDENCE_FILE_BYTES = MAX_FILE_BYTES


class _Named:
    """The one attribute `_root_for` reads off a proposal. The item isn't a Proposal yet — it may
    never become one — but which repository it names is already decided."""

    def __init__(self, part: str):
        self.part = part


def _check_evidence(item: ProposedItem, root: str | None) -> str | None:
    """Verify what the item CITES against the files themselves, and NORMALISE `item.file` to the
    path that exists in that repository. Returns an error, or None.

    Every wrong finding in the review that prompted this was disprovable here: a dependency named
    in a repository that does not have it, a line number past the end of a 38-line file, a version
    quoted that the file never says. None of that needs a model to catch — it needs a read."""
    file = (item.file or "").strip()
    evidence = (item.evidence or "").strip()
    line = item.line
    if not file:
        if evidence:
            return "evidence was given without a file — name the file the quote comes from"
        if line is not None:
            return "a line number was given without a file"
        return None          # a finding about no file in particular is ordinary, not suspect
    if not root:
        # No root to check against (a project with neither parts nor a directory). Say so rather
        # than accepting the citation as if it had been verified.
        return f"cannot check {file!r}: this project has no directory on disk to check it against"
    where = _part_label(item)
    found = _resolve_in_root(root, file, (item.part or "").strip())
    if found is None:
        return f"{file!r} is not in {where} — a finding must be filed against the repository that has it"
    full, item.file = found      # store the path that exists in the checkout, not what was typed
    try:
        if os.path.getsize(full) > MAX_EVIDENCE_FILE_BYTES:
            return None      # too big to read for one citation; the path itself checked out
        body = open(full, encoding="utf-8", errors="replace").read()
    except OSError as exc:
        return f"could not read {file!r}: {exc}"
    if line is not None:
        total = body.count("\n") + (0 if body.endswith("\n") or not body else 1)
        if line < 1 or line > total:
            return f"{file!r} has {total} lines, so line {line} does not exist"
    if evidence and _squash(evidence) not in _squash(body):
        return f"the evidence quoted does not appear in {file!r}"
    return None


def _template(part_names: set[str] | None, valid_categories: set[str], picture) -> dict:
    """What a valid item looks like in THIS project: the fields it needs, its real part names and,
    when the business-picture gate is on (`picture` given), the claim ids an item may serve."""
    item: dict = {}
    if part_names is not None:
        item["part"] = f"<one of: {', '.join(sorted(part_names))}>"
    item.update({
        "category": f"<one of: {', '.join(sorted(valid_categories))}>",
        "tier": "<verifiable | subjective | advisory>",
        "area": "<file or directory — required when tier is subjective>",
        "title": "<short and specific>",
        "rationale": "<why it matters, and how you would know it worked>",
        "planned_change": "<what to change, concretely>",
        "file": "<a path in that repository>",
        "evidence": "<a short literal quote from that file>",
    })
    out: dict = {"item": item}
    if picture is not None:
        item["serves"] = {"kind": f"<{' | '.join(MODEL_KINDS)}>",
                          "ref": "<promise: a claim id below; requirement: '<slug>#<requirement "
                                 "id>'; defect or cost: empty, the file and evidence show it>"}
        claims = [c for c in (getattr(picture, "claims", None) or []) if c.side in PROMISE_SIDES]
        out["claims"] = [{"id": c.id, "side": c.side, "text": c.text[:TEMPLATE_CLAIM_CHARS]}
                         for c in claims[:MAX_TEMPLATE_CLAIMS]]
        if len(claims) > MAX_TEMPLATE_CLAIMS:
            out["more_claims"] = len(claims) - MAX_TEMPLATE_CLAIMS
    return out


def _part_label(item: ProposedItem) -> str:
    part = (item.part or "").strip()
    return f"part {part!r}" if part else "this project"


def _to_proposal(item: ProposedItem, serves: "Serves | None" = None, *, asked: bool = False) -> Proposal:
    part = (item.part or "").strip()
    area = (item.area or "").strip()
    category = item.category.strip()
    title = item.title.strip()
    pid = _pid(part, category, area, title)
    # rule_id carries the same stable id into `source` — the key ProposalStore's other dedup paths
    # (replace_for_categories et al) read, so this proposal behaves consistently if it is ever
    # touched by one of those instead of this tool's additive write.
    source: dict = {"tool": "agent", "rule_id": pid}
    if item.file:
        source["file"] = item.file
    if item.line is not None:
        source["line"] = item.line
    if item.evidence:
        source["evidence"] = item.evidence.strip()
    if serves is not None:
        source["serves"] = serves.to_dict()
    if asked:
        source["filed_on_request"] = True
    est_risk = (item.est_risk or "med").strip() or "med"
    return Proposal(id=pid, category=category, area=area, title=title,
                    rationale=item.rationale.strip(), planned_change=item.planned_change.strip(),
                    tier=item.tier.strip(), source=source, est_risk=est_risk,
                    status="proposed", found_by="model", part=part)


class ProposeImprovementsTool(Tool):
    name = "propose_improvements"
    description = (
        "File findings and to-dos as tasks for later on the project's work list (its Improve "
        "board) — the ONLY way a review's findings become fixable, trackable work instead of prose "
        "that dies in the chat transcript. Each item becomes one board card; the user reviews the list and presses Fix "
        "on what they want, dismisses the rest — that review IS the approval, this tool does not "
        "ask again. Pass a LIST: one entry per distinct recommendation, call this ONCE per review "
        "with everything you found, not once per item. An idea the user already dismissed is "
        "refused however it is reworded — the result names when and why they rejected it, so do "
        "not send it again in other words. At most "
        f"{AWAITING_CAP} items wait for the person; when full, an item is written only if it "
        "outranks the weakest waiting one (measured > cited > opinion), which is set aside — in a "
        "conversation with the person, one that does not outrank is still filed, set aside as "
        "deferred. "
        "Every item needs 'category' (one of bugfix, security, "
        "dependencies, performance, ui, ux, design, improvement, research), 'tier' ('verifiable' "
        "= mechanical and machine-checkable; 'subjective' = needs judgement and REQUIRES 'area'; "
        "'advisory' = not auto-fixable, just recorded — a large architectural or design change is "
        "'subjective' or 'advisory', NEVER 'verifiable'), 'planned_change' (what Fix should "
        "actually do), and 'rationale' (why, and how you'd know it worked). Set 'part' whenever "
        "the project has more than one repository — without it the item can never be dispatched. "
        "CITE YOUR EVIDENCE: give 'file' (a real path in that part) and 'evidence' (a short "
        "literal quote from it). Both are CHECKED against the files on disk before the item is "
        "written — a path that isn't in that repository, a line past the end of the file, or a "
        "quote the file doesn't contain is rejected. Quote what you actually read; do not write a "
        "version number, a dependency name or a line number from memory. "
        "Say what each item SERVES ('serves': a promise's claim id from the business picture, an "
        "active requirement '<slug>#<id>', or a defect/cost its evidence shows); when the project "
        "has a business picture, an item that serves nothing is refused. "
        "Before anything is written a second model tries to disprove each item by reading what "
        "it cites; only what it confirms is listed, and the result says what it refuted. "
        "The result reports each item as written or rejected — a rejection lists ALL of that "
        "item's errors at once, with a 'template' of a valid item for this project (its part "
        "names and the claim ids it may serve) — so a rejected item can be corrected in one "
        "resend rather than silently lost."
    )
    args_model = ProposeImprovementsArgs
    #: The second check may take its whole bound; the loop's own TOOL_TIMEOUT must not cut it.
    timeout_s = SECOND_OPINION_TIMEOUT_S + 60

    def __init__(self):
        self.db = None            # wired per-run by the engine
        self.project_id = None    # wired per-run by the engine
        self.embedder = None      # wired per-run by the engine (the local Embedder)
        #: The kind of session this run belongs to — wired per run by the engine. A `findings` run
        #: files what the PERSON asked to have filed, so the cap on what Glyph proposes on its own
        #: does not apply to it (its items still count against the cap afterwards).
        self.session_kind = ""
        #: `() -> bool`: is nobody watching this run? Wired per run by the engine. A `normal`
        #: session is the person's chat — or autopilot's Fix/Build run, marked unattended. Only the
        #: first sets aside what the cap would refuse; None (not wired) counts as unattended.
        self.unattended = None
        #: `async (proposals) -> second_opinion.CheckResult` — the second check, wired per run by
        #: the engine (`Engine.check_findings`). None: the tool fails closed and files nothing.
        self.checker = None
        #: The project's part names, read once per run by the engine (`json_schema` is built
        #: synchronously, the parts live in the database). None: unknown or a single repository.
        self.part_names: list[str] | None = None

    def json_schema(self) -> dict:
        """The schema, shaped to this project: what `_validate` and the serves gate will demand is
        marked required, so the model is told BEFORE its first call instead of by three refusals
        (2026-10-11). The fields stay optional in `ProposedItem` itself — a missing field must
        refuse that one item, never fail the whole batch at argument parsing."""
        schema = super().json_schema()
        items = schema["function"]["parameters"]["properties"]["proposals"]["items"]
        props = items["properties"]
        required = list(items.get("required") or [])
        required += ["title", "rationale", "planned_change"]
        props["tier"]["enum"] = sorted(_VALID_TIERS)
        props["est_risk"]["enum"] = sorted(_VALID_RISK)
        props["serves"]["properties"]["kind"]["enum"] = list(MODEL_KINDS)
        names = sorted({n for n in (self.part_names or []) if n})
        if names:
            props["part"]["enum"] = names
            props["part"]["description"] = ("Which repository this concerns — one of: "
                                            f"{', '.join(names)}.")
            required.append("part")
        if self._gate_on():
            props["serves"]["description"] = (
                "Required: what this serves in the business picture — a promise or capability "
                "claim id, an active requirement, or a defect/cost its file and evidence show.")
            required.append("serves")
        items["required"] = list(dict.fromkeys(required))
        return schema

    def _gate_on(self) -> bool:
        """Whether `run` will refuse an item that serves nothing — the same rule it applies."""
        if not self.project_id or self.session_kind == "findings":
            return False
        return picture_ready(self._picture())

    def _picture(self):
        """The project's business picture, or None (no picture, or one that cannot be read)."""
        from glyph.knowledge.business_picture import PictureStore
        try:
            return PictureStore(_project_dir(self.project_id)).load()
        except Exception:                                   # noqa: BLE001 — no picture: gate off
            return None

    async def _rejections(self, texts: list[str],
                          ids: list[str]) -> list[tuple[Proposal, float, str] | None]:
        """For each item (its text and its id), the dismissed proposal it restates — see
        improve/rejections.py `match_dismissed`, shared with `file_ideas`. EMBED_TIMEOUT_S is read
        at call time."""
        return await match_dismissed(_project_dir(self.project_id), texts, ids, self.embedder,
                                     EMBED_TIMEOUT_S)

    async def run(self, args: ProposeImprovementsArgs) -> dict:
        if not self.project_id or self.db is None:
            return {"ok": False, "error": "no project is set for this session"}
        items = args.proposals or []
        if not items:
            return {"ok": False, "error": "no proposals given"}
        if self.checker is None:
            # The second check fails closed: a finding reaches the list only after a second model
            # has checked it, and nothing here can check it.
            return {"ok": False, "error": NO_CHECKER, "summary": NO_CHECKER}

        given = len(items)
        truncated = given > MAX_BATCH
        items = items[:MAX_BATCH]

        parts = await self.db.list_parts(self.project_id)
        part_names = {str(p.get("name") or "") for p in parts} if parts else None
        cats_cfg = await self.db.get_improve_config(self.project_id)
        valid_categories = set(cats_cfg) if cats_cfg else set()

        written: list[dict] = []
        rejected: list[dict] = []
        valid: list[ProposedItem] = []
        served: list[Serves | None] = []
        roots: dict[str, str | None] = {}
        # What is worth proposing is what serves the business picture (improve/serves.py). With no
        # ready picture the gate is off, and a project without one behaves exactly as before. What
        # the person asked to have filed serves their asking — set here, never claimed.
        person_asked = self.session_kind == "findings"
        picture = self._picture()
        gate = picture_ready(picture) and not person_asked
        for item in items:
            # Every error the item has goes into ONE rejection — fields, part, citation and what it
            # serves — so a single resend can correct all of it.
            errors = _validate(item, part_names, valid_categories)
            if _part_error(item, part_names) is None:
                # Resolve the repository this item names, then check what it CITES against the
                # files there. `_root_for` is reused rather than reimplemented so a proposal means
                # the same directory here as it will when someone presses Fix on it. With a part
                # that names no repository there is nowhere to read the citation.
                part = (item.part or "").strip()
                if part not in roots:
                    roots[part] = await _root_for(self.db, self.project_id, _Named(part))
                err = _check_evidence(item, roots[part])
                if err:
                    errors.append(err)
            invalid = bool(errors)
            serves: Serves | None = None
            if person_asked:
                serves = Serves("asked", "", "")      # their words are the run's request
            elif item.serves is not None or gate:
                got = validate_serves(item.serves, item, picture, _project_dir(self.project_id))
                if isinstance(got, str):
                    if gate:
                        errors.append(got if item.serves is not None else SERVES_NOTHING)
                else:
                    serves = got
            if errors:
                rejected.append({"title": (item.title or "").strip() or "(untitled)",
                                 "error": "; ".join(errors), "errors": errors,
                                 "reason": "invalid" if invalid else "serves-nothing"})
                continue
            valid.append(item)
            served.append(serves)
        # A refused item comes back with the shape of a valid one — this project's part names and
        # the claim ids it may serve — so the resend needs no separate business_picture call.
        shape: dict = {}
        if any(r["reason"] in ("invalid", "serves-nothing") for r in rejected):
            shape["template"] = _template(part_names, valid_categories,
                                          picture if gate else None)

        # An idea the person already dismissed is refused however it is worded — even when the
        # rationale argues with their reason: a model cannot overrule the person, and the person
        # can un-dismiss. The refusal names the date and the reason so the model knows why.
        candidates = [_to_proposal(i, s, asked=person_asked) for i, s in zip(valid, served)]
        matches = await self._rejections(
            [proposal_text(i.title or "", i.planned_change or "", i.area or "") for i in valid],
            [c.id for c in candidates])
        fresh: list[Proposal] = []
        for proposal, match in zip(candidates, matches):
            if match is not None:
                old, score, method = match
                rejected.append({"title": proposal.title, "error": refusal(old),
                                 "reason": "dismissed", "similar_to": old.id,
                                 "matched_by": method, "similarity": round(score, 3)})
                continue
            fresh.append(proposal)

        # What is already on the board is said as such below (`admit`) and never costs a judge.
        store = ProposalStore(_project_dir(self.project_id))
        on_board = {p.id for p in store.load()}
        to_check = [p for p in fresh if p.id not in on_board]

        # A second model tries to disprove each new finding by reading what it cites. Confirmed is
        # listable; refuted or unverified is held (logged, not written) — unless the person asked
        # for these to be filed, when it is written with the verdict for them to judge. A check
        # that could not run files nothing: it fails closed.
        result = None
        held: list[dict] = []
        counts = {"confirmed": 0, "refuted": 0, "unverified": 0}
        if to_check:
            result = await self.checker(to_check)
            listable, held = apply_verdicts(to_check, result, person_asked=person_asked)
            counts = count_verdicts(to_check, result)
            listed_ids = {p.id for p in listable}
            checked_copy = {p.id: p for p in listable}      # carries `source.check`
            fresh = [p if p.id in on_board else checked_copy[p.id]
                     for p in fresh if p.id in on_board or p.id in checked_copy]
            if result.failed:
                CheckLog(_project_dir(self.project_id)).append(check_rows(to_check, result, set()))
                return {"ok": True, "written": [], "rejected": rejected, "already": [],
                        "deferred": [], "set_aside": [], "given": given, "cap": MAX_BATCH,
                        "awaiting_cap": AWAITING_CAP, "truncated": truncated,
                        "checked": counts, "held": [{k: h[k] for k in ("title", "verdict", "why")}
                                                    for h in held],
                        **shape,
                        "summary": f"not filed: the second check could not run: {result.failed}"}
        else:
            listed_ids = set()

        # The person's attention is budgeted (improve/attention.py): past AWAITING_CAP items
        # waiting, a new idea goes in only by outranking the weakest one waiting, which is set
        # aside as `deferred`. Load, decide and save with no await in between — one write, so the
        # board never holds the new item AND the one it displaced. What the person asked to have
        # filed (a `findings` run) is not capped: the cap limits what Glyph proposes on its own.
        # In the person's own conversation an item the cap would refuse is filed `deferred`
        # instead: they may have asked for every finding filed, and a refusal left it as prose in
        # the transcript (2026-10-14: 5 of 18). Decided here, in code, from who is there — never
        # from a model's reading of whether the person asked.
        capped = self.session_kind != "findings"
        sets_aside = (capped and self.session_kind == "normal"
                      and self.unattended is not None and not self.unattended())
        deferred: list[dict] = []
        set_aside: list[dict] = []
        already_listed: list[dict] = []
        ledger: list[Proposal] | None = None
        refused_ids: set[str] = set()
        if fresh:
            outcome = admit(store.load(), fresh, cap=AWAITING_CAP if capped else None,
                            picture=picture, set_aside=sets_aside)
            if outcome.changed:
                store.save(outcome.proposals)
            ledger = outcome.proposals
            done = {new.id: displaced for new, displaced in outcome.written}
            already = {p.id: p.status for p in outcome.already}
            refused = {p.id for p in outcome.refused}
            refused_ids = set(refused)
            aside = {p.id for p in outcome.set_aside}
            for proposal in fresh:            # reported in the order the model sent them
                entry = {"id": proposal.id, "title": proposal.title, "category": proposal.category}
                if proposal.id in refused:
                    rejected.append({"title": proposal.title, "error": full_message(),
                                     "reason": "full"})
                    continue
                if proposal.id in aside:
                    # Written, but not waiting: said apart from `written`, which counts what waits.
                    set_aside.append(entry)
                    continue
                if proposal.id in already:
                    # Its id is on the board already: nothing was written or moved. Said as such —
                    # never counted as a write that did not happen.
                    already_listed.append({**entry, "status": already[proposal.id]})
                    continue
                displaced = done.get(proposal.id)
                if displaced is not None:
                    entry["deferred"] = {"id": displaced.id, "title": displaced.title}
                    deferred.append({"id": displaced.id, "title": displaced.title,
                                     "for": proposal.title})
                written.append(entry)

        if result is not None:
            # One row per finding the judge saw — `listed` is what actually reached the ledger.
            # A finding the check confirmed that the cap refused is logged as FULL — the digest says
            # the list was full, never that the check held it. One set aside reached the ledger.
            full_ids = {r_id for r_id in refused_ids if r_id in listed_ids}
            on_ledger = {w["id"] for w in written} | {a["id"] for a in set_aside}
            CheckLog(_project_dir(self.project_id)).append(
                check_rows(to_check, result, listed_ids & on_ledger,
                           dropped={i: FULL for i in full_ids}))

        if set_aside:
            summary = (f"filed {len(written) + len(set_aside)} of {given} proposal(s) on the "
                       f"Improve board: {len(written)} waiting for the person, {len(set_aside)} "
                       f"set aside")
        else:
            summary = f"wrote {len(written)} of {given} proposal(s) to the Improve board"
        if rejected:
            summary += f" ({len(rejected)} rejected)"
        said = check_summary(counts, getattr(result, "label", ""), person_asked=person_asked)
        if said:
            summary += f"; {said}"
        if already_listed:
            states = ", ".join(dict.fromkeys(a["status"] for a in already_listed))
            summary += f"; {len(already_listed)} already on the board ({states})"
        if deferred:
            summary += "; deferred to make room: " + ", ".join(d["title"] for d in deferred)
        if set_aside:
            summary += f"; {set_aside_message()}"
        if shape:
            summary += f"; {TEMPLATE_NOTE}"
        if not gate and not person_asked:
            summary += f"; {NO_PICTURE}"
        if truncated:
            summary += (f" — {given - MAX_BATCH} more were dropped past the {MAX_BATCH}-item cap "
                        f"per call")
            # Only worth sending again while the list has room: past the cap, the rest would be
            # refused on arrival, and "call again" would only buy a round of refusals.
            waiting = sum(1 for p in (ledger if ledger is not None else store.load())
                          if p.status == "proposed")
            if not capped or sets_aside or waiting < AWAITING_CAP:
                summary += "; call again with the rest"
        return {"ok": True, "written": written, "rejected": rejected, "already": already_listed,
                "deferred": deferred, "set_aside": set_aside, "given": given, "cap": MAX_BATCH,
                "awaiting_cap": AWAITING_CAP, "truncated": truncated, "checked": counts,
                "held": [{k: h[k] for k in ("title", "verdict", "why")} for h in held],
                **shape, "summary": summary}
