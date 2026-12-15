"""Tools for the unified Project Lead planner (interview -> ProjectSpec -> atomic submit_plan).

Five focused tools replace the overlapping scope/ledger/component/task-by-task ceremony:
- Interview phase: `ask_user`, `update_spec`, `confirm_spec`, `skip_to_plan`
- Plan phase:      `submit_plan`

Every tool enforces invariants in code: no silent field drops, no literal "null" parents,
deterministic turn-ending on phase completion, and immediate atomic plan validation."""
from __future__ import annotations

import json
from dataclasses import asdict

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from glyph.knowledge.project_spec import (
    SpecDecision,
    SpecStore,
    active_items,
    add_items_in_memory,
    clean_parent,
    spec_plan_summary,
    spec_summary,
    validate_spec_plan,
)
from glyph.tools.base import Tool

_NA = {"ok": False, "error": "project planning is not available in this context"}
_NO_SPEC = {
    "ok": False,
    "error": (
        "this session has no active project plan yet. Ask the person if they want to plan a "
        "project and call `plan_project` with their words."
    ),
}


class _SpecMixin:
    def _init_spec(self):
        self.db = None
        self.session_id = None
        self.fallback_dir = None
        self.emit = None

    def _store(self) -> SpecStore | None:
        return SpecStore(self.fallback_dir) if getattr(self, "fallback_dir", None) else None

    def _has_spec(self) -> bool:
        st = self._store()
        return st is not None and bool(self.session_id) and st.exists(self.session_id)

    def _emit_spec_updated(self) -> None:
        if self.emit is not None:
            from glyph.agent.events import SpecUpdated
            self.emit(SpecUpdated())


# ── 1. ask_user ──────────────────────────────────────────────────────────────

class PlannerQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(..., description="One clear, concrete question.")
    options: list[str] = Field(..., description="2-5 concrete choices in the person's language.")
    recommended: str = Field(..., description="Your recommended option — must match one of `options`.")
    multi: bool = Field(False, description="True if the person can pick more than one option.")


class AskUserArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: str = Field(..., description="Short topic title for this question card (e.g. 'Gameplay & Levels').")
    intro: str = Field("", description="1-2 sentences on why these choices matter for the project.")
    questions: list[PlannerQuestion] = Field(..., description="1-4 focused questions about this topic.")


class AskUserTool(_SpecMixin, Tool):
    name = "ask_user"
    description = (
        "Ask the person 1-4 focused questions about ONE topic/corner of the project, with "
        "clickable options and your recommendation for each. Pauses until they answer (or click "
        "'Enough questions — make the plan')."
    )
    args_model = AskUserArgs
    waits_for_human = True

    def __init__(self):
        self._init_spec()
        self.asker = None

    async def run(self, args: AskUserArgs) -> dict:
        st = self._store()
        if st is None or self.asker is None or not self.session_id:
            return _NA
        if not self._has_spec():
            return _NO_SPEC
        qs = list(args.questions or [])
        if not 1 <= len(qs) <= 6:
            return {"ok": False, "error": "ask between 1 and 6 questions per topic (ideally 2-4)"}
        seen_q: set[str] = set()
        for q in qs:
            qt = q.question.strip()
            if not qt:
                return {"ok": False, "error": "every question must have non-empty text"}
            if qt in seen_q:
                return {"ok": False, "error": f"duplicate question text in this call: '{qt}'"}
            seen_q.add(qt)
            opts = [o.strip() for o in q.options if o and o.strip()]
            if len(opts) < 2:
                return {"ok": False, "error": f"question '{qt}' needs at least 2 options"}
            q.options = opts
            rec = (q.recommended or "").strip()
            if rec not in opts:
                # Tolerate minor case differences before rejecting
                ci = {o.casefold(): o for o in opts}
                if rec.casefold() in ci:
                    q.recommended = ci[rec.casefold()]
                else:
                    return {
                        "ok": False,
                        "error": f"recommended '{rec}' for '{qt}' must be one of its options {opts}",
                    }
            else:
                q.recommended = rec

        extra = {
            "area": args.topic.strip(),
            "intro": args.intro.strip(),
            "questions": [q.model_dump() for q in qs],
            "can_skip": True,
        }
        raw = await self.asker(f"{args.topic}: {args.intro}".strip(": "), [], False, extra)
        parsed = _parse_card_reply(raw, qs)
        if parsed is None:
            return {"ok": True, "topic": args.topic, "answers": None, "free_text": (raw or "").strip()}

        answers = parsed["answers"]
        skip_requested = parsed["skip_to_plan"]
        spec = st.load(self.session_id)
        for a in answers:
            spec.decisions.append(
                SpecDecision(
                    topic=args.topic.strip(),
                    question=a["question"],
                    answer=a["answer"],
                    by="default" if skip_requested and a.get("is_default") else "user",
                )
            )
        # Drop this topic from open_topics if listed
        t_norm = args.topic.strip().casefold()
        spec.open_topics = [t for t in spec.open_topics if t.strip().casefold() != t_norm]
        st.save(self.session_id, spec)
        self._emit_spec_updated()

        out: dict = {"ok": True, "topic": args.topic, "answers": answers, "free_text": None}
        if skip_requested:
            out["skip_to_plan"] = True
            out["note"] = (
                "The person clicked 'Enough questions — make the plan'. Record what these answers "
                "imply with `update_spec` if needed, then call `skip_to_plan` immediately — do NOT "
                "ask more questions."
            )
        return out


def _parse_card_reply(raw: str, qs: list[PlannerQuestion]) -> dict | None:
    try:
        data = json.loads(raw or "")
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    skip_to_plan = bool(data.get("skip_to_plan"))
    raw_answers = data.get("answers")
    if not skip_to_plan and not isinstance(raw_answers, list):
        return None
    rec = {q.question.strip(): q.recommended for q in qs}
    answers: list[dict] = []
    if isinstance(raw_answers, list):
        for a in raw_answers:
            if not isinstance(a, dict):
                continue
            qt = str(a.get("question") or "").strip()
            if qt in rec:
                ans = str(a.get("answer") or "").strip()
                answers.append({
                    "question": qt,
                    "answer": ans or rec[qt],
                    "took_recommendation": (ans or rec[qt]) == rec[qt],
                    "is_default": not bool(ans),
                })
    if skip_to_plan and not answers:
        for q in qs:
            answers.append({
                "question": q.question.strip(),
                "answer": q.recommended,
                "took_recommendation": True,
                "is_default": True,
            })
    return {"answers": answers, "skip_to_plan": skip_to_plan}


# ── 2. update_spec ───────────────────────────────────────────────────────────

class SpecItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    area: str = Field(..., description="Topic/area name in the person's language.")
    text: str = Field(..., description="Concrete agreed requirement, feature, or constraint.")
    kind: str = Field("feature", description="feature | quality | constraint | non_goal")
    covered_by_done: list[str] = Field(default_factory=list, description="Existing done task ids if already built.")


class SpecItemPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    area: str | None = None
    text: str | None = None
    kind: str | None = None


class SpecItemDrop(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    reason: str = ""


class UpdateSpecArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str | None = Field(None, description="1-3 sentences stating what the project is and why.")
    audience: str | None = Field(None, description="Who this is for (optional).")
    tech_stack: str | None = Field(None, description="Agreed platform, language, framework, runtime.")
    quality_bar: str | None = Field(None, description="Concrete description of the expected quality / feel.")
    reference: str | None = Field(None, description="Concrete visual/audio/benchmark reference if agreed (leave empty if none).")
    out_of_scope: list[str] | None = Field(None, description="Explicit non-goals / things excluded from this project.")
    open_topics: list[str] | None = Field(None, description="Remaining corners/topics still to clarify before planning.")
    add_items: list[SpecItemInput] = Field(default_factory=list, description="New agreed features/quality/constraints to add (ids assigned automatically).")
    update_items: list[SpecItemPatch] = Field(default_factory=list, description="Existing spec items to refine by id.")
    drop_items: list[SpecItemDrop] = Field(default_factory=list, description="Spec items the person decided to drop.")


class UpdateSpecTool(_SpecMixin, Tool):
    name = "update_spec"
    description = (
        "Update the living Project Spec on disk with what has been agreed so far. Call after "
        "reading the user's request and after each round of answers so nothing is ever lost."
    )
    args_model = UpdateSpecArgs

    def __init__(self):
        self._init_spec()

    async def run(self, args: UpdateSpecArgs) -> dict:
        st = self._store()
        if st is None or not self.session_id:
            return _NA
        if not self._has_spec():
            return _NO_SPEC
        spec = st.load(self.session_id)
        for field_name in ("goal", "audience", "tech_stack", "quality_bar", "reference"):
            val = getattr(args, field_name)
            if val is not None:
                setattr(spec, field_name, val.strip())
        if args.out_of_scope is not None:
            spec.out_of_scope = [x.strip() for x in args.out_of_scope if x and x.strip()]
        if args.open_topics is not None:
            spec.open_topics = [x.strip() for x in args.open_topics if x and x.strip()]

        added, dupes = ([], [])
        if args.add_items:
            added, dupes = add_items_in_memory(spec, [it.model_dump() for it in args.add_items])

        updated: list[str] = []
        for patch in args.update_items:
            for it in spec.items:
                if it.id == patch.id and it.status == "active":
                    if patch.area is not None and patch.area.strip():
                        it.area = patch.area.strip()
                    if patch.text is not None and patch.text.strip():
                        it.text = patch.text.strip()
                    if patch.kind in ("feature", "quality", "constraint", "non_goal"):
                        it.kind = patch.kind
                    updated.append(it.id)
                    break

        dropped: list[str] = []
        for d in args.drop_items:
            for it in spec.items:
                if it.id == d.id and it.status == "active":
                    it.status = "dropped"
                    it.dropped_reason = d.reason.strip()
                    dropped.append(it.id)
                    break

        st.save(self.session_id, spec)
        self._emit_spec_updated()
        return {
            "ok": True,
            "summary": spec_summary(spec),
            "added": [asdict(r) for r in added],
            "duplicates": [{"id": r.id, "text": r.text} for r in dupes],
            "updated": updated,
            "dropped": dropped,
            "active_items": [{"id": it.id, "area": it.area, "kind": it.kind, "text": it.text}
                             for it in active_items(spec)],
        }


# ── 3. confirm_spec ──────────────────────────────────────────────────────────

class ConfirmSpecArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(..., description="Clear, readable summary of the full Project Spec for the person to review.")
    confirm_label: str = Field(..., description="Button label meaning 'Looks good — generate the plan' in the person's language.")
    change_label: str = Field(..., description="Button label meaning 'I want to change or add something' in the person's language.")


class ConfirmSpecTool(_SpecMixin, Tool):
    name = "confirm_spec"
    description = (
        "Once every important corner of the project is settled and recorded in the spec: show the "
        "complete Project Spec summary and ask the person to confirm before generating the plan."
    )
    args_model = ConfirmSpecArgs
    waits_for_human = True
    ends_turn_on_ok = True

    def __init__(self):
        self._init_spec()
        self.asker = None

    async def run(self, args: ConfirmSpecArgs) -> dict:
        st = self._store()
        if st is None or self.asker is None or not self.session_id:
            return _NA
        if not self._has_spec():
            return _NO_SPEC
        spec = st.load(self.session_id)
        if not (spec.goal or "").strip():
            return {"ok": False, "error": "record the project `goal` with `update_spec` before confirming"}
        feats = [it for it in active_items(spec) if it.kind in ("feature", "quality")]
        if not feats:
            return {"ok": False, "error": "record at least one concrete feature in `update_spec` before confirming"}

        answer = await self.asker(
            args.summary.strip(),
            [args.confirm_label.strip(), args.change_label.strip()],
            False,
            {"confirm_default": args.confirm_label.strip()},
        )
        if (answer or "").strip() == args.confirm_label.strip():
            spec = st.load(self.session_id)
            spec.confirmed = True
            spec.open_topics = []
            st.save(self.session_id, spec)
            self._emit_spec_updated()
            return {
                "ok": True,
                "confirmed": True,
                "end_turn": True,
                "note": (
                    "The Project Spec is confirmed, and this turn ends now. Generating the "
                    "complete task plan starts automatically next."
                ),
            }
        return {
            "ok": True,
            "confirmed": False,
            "end_turn": False,
            "answer": (answer or "").strip(),
        }


# ── 4. skip_to_plan ──────────────────────────────────────────────────────────

class DefaultDecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: str
    question: str
    answer: str


class SkipToPlanArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(..., description="The person's words or 'clicked skip' indicating they want to generate the plan now.")
    defaults: list[DefaultDecisionInput] = Field(
        default_factory=list,
        description="Any remaining open decisions you are filling with sensible defaults.",
    )


class SkipToPlanTool(_SpecMixin, Tool):
    name = "skip_to_plan"
    description = (
        "Use ONLY when the person asks to stop the interview (or clicked 'Enough questions — make "
        "the plan'): records sensible defaults for open topics, confirms the spec, and immediately "
        "moves to generating the plan."
    )
    args_model = SkipToPlanArgs
    ends_turn_on_ok = True

    def __init__(self):
        self._init_spec()

    async def run(self, args: SkipToPlanArgs) -> dict:
        st = self._store()
        if st is None or not self.session_id:
            return _NA
        if not self._has_spec():
            return _NO_SPEC
        spec = st.load(self.session_id)
        if not (spec.goal or "").strip():
            return {"ok": False, "error": "call `update_spec` first to record at least `goal` and concrete features before skipping to the plan"}
        if not [it for it in active_items(spec) if it.kind in ("feature", "quality")]:
            return {"ok": False, "error": "call `update_spec` first to record the core features before skipping to the plan"}
        for d in args.defaults:
            spec.decisions.append(
                SpecDecision(topic=d.topic.strip(), question=d.question.strip(), answer=d.answer.strip(), by="default")
            )
        spec.open_topics = []
        spec.confirmed = True
        spec.skipped_rest = True
        st.save(self.session_id, spec)
        self._emit_spec_updated()
        return {
            "ok": True,
            "confirmed": True,
            "end_turn": True,
            "note": (
                "Interview finished with your defaults recorded, and this turn ends now. "
                "Generating the complete task plan starts automatically next."
            ),
        }


# ── 5. submit_plan ───────────────────────────────────────────────────────────

class PlanComponentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str
    purpose: str
    paths: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    kind: str = "normal"


class PlanTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    id: str = Field(..., description="Short zero-padded slug, e.g. '01a-setup', '02a-player-physics'.")
    title: str = Field(..., description="Short imperative title.")
    body: str = Field(..., description="Concrete implementation instructions for the executing sub-agent.")
    acceptance: str = Field("", description="How a verifier checks this task is genuinely done.")
    interfaces: str = Field("", description="What this task consumes from / exposes to sibling tasks.")
    covers: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("covers", "cover"),
        description="Spec item ids (S1, S2, …) delivered by this task.",
    )
    components: list[str] = Field(default_factory=list, description="Optional component id(s) if components are declared.")
    after: list[str] = Field(default_factory=list, description="Task/phase ids that must finish before this task starts ([] if none).")
    checks: list[dict] = Field(
        default_factory=list,
        description="Machine checks: [{type: 'command', cmd: '...'} | {type: 'file_exists', path: '...'} | {type: 'file_contains', path: '...', text: '...'} | {type: 'http_ok', url: '...'}].",
    )
    part: str = Field("", description="Registered repository part name (leave empty for single-repo projects).")
    makes_reference: bool = Field(False, description="True if this task creates/records the spec's Reference Target.")
    reference: str = Field("", description="For tasks comparing against the Reference Target: path & how to compare.")


class PlanPhaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(..., description="Zero-padded phase slug, e.g. '01-foundation', '02-core-gameplay'.")
    title: str = Field(..., description="Short phase title.")
    acceptance: str = Field("", description="Milestone promise that holds once every task in this phase finishes.")
    after: list[str] = Field(default_factory=list, description="Earlier phase ids that must finish first ([] if none).")
    tasks: list[PlanTaskInput] = Field(..., description="Concrete, executable tasks inside this phase (at least 1).")


class SubmitPlanArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phases: list[PlanPhaseInput] = Field(..., description="Ordered project phases, each containing concrete executable tasks.")
    components: list[PlanComponentInput] = Field(
        default_factory=list,
        description="Optional module/component boundaries (only needed when the project has 2+ distinct modules).",
    )


class SubmitPlanTool(_SpecMixin, Tool):
    name = "submit_plan"
    description = (
        "Write and validate the COMPLETE hierarchical task plan (phases -> concrete tasks) in ONE "
        "atomic call. Immediately validates every spec item, dependency, and check — if anything "
        "is missing or invalid it tells you exactly what to fix so you can resubmit."
    )
    args_model = SubmitPlanArgs
    ends_turn_on_ok = True

    def __init__(self):
        self._init_spec()
        self.engine = ""
        self.godot_fennara = False

    async def _working_dir(self) -> str:
        if self.db is None or not self.session_id:
            return ""
        try:
            sess = await self.db.get_session(self.session_id)
        except Exception:
            return ""
        return str((sess or {}).get("working_dir") or "")

    async def _project_parts(self) -> dict[str, str] | None:
        if self.db is None or not self.session_id:
            return None
        try:
            sess = await self.db.get_session(self.session_id)
            pid = (sess or {}).get("project_id") or ""
            rows = await self.db.list_parts(pid) if pid else []
        except Exception:
            return None
        return {str(r.get("name") or ""): str(r.get("root_dir") or "") for r in rows if r.get("name")}

    async def run(self, args: SubmitPlanArgs) -> dict:
        st = self._store()
        if st is None or not self.session_id:
            return _NA
        if not self._has_spec():
            return _NO_SPEC
        spec = st.load(self.session_id)
        if not spec.confirmed:
            return {"ok": False, "error": "the Project Spec is not confirmed yet — confirm it before writing the plan"}
        if not args.phases:
            return {"ok": False, "error": "provide at least one phase with concrete tasks"}

        from glyph.agent.plan_guard import godot_shell_check_refusal
        from glyph.knowledge.blueprint import BlueprintStore, TaskNode, _normalise_id, resolve_blueprint_base
        from glyph.knowledge.components import Component, ComponentStore

        wd = await self._working_dir()
        bp_base = resolve_blueprint_base(wd, self.fallback_dir, self.session_id)
        bp = BlueprintStore(bp_base)
        parts = await self._project_parts()

        # Preserve any already finished / active / cancelled tasks (for mode="rest")
        existing = bp.list_nodes(self.session_id)
        preserved = {n.id: n for n in existing if n.status != "todo"}

        # Pre-validate ids, parts, and Godot checks before touching disk
        new_nodes: list[TaskNode] = []
        seen_ids: set[str] = set()
        pre_errors: list[str] = []

        for ph in args.phases:
            pid = _normalise_id(ph.id)
            if not pid:
                pre_errors.append(f"invalid phase id {ph.id!r}")
                continue
            if pid in seen_ids:
                pre_errors.append(f"duplicate phase id '{pid}'")
                continue
            if pid in preserved:
                # Re-opening / adding tasks under an existing phase is allowed if it is a container;
                # never overwrite a finished leaf.
                if not preserved[pid].children:
                    pre_errors.append(f"phase id '{pid}' collides with finished task '{pid}' — pick a new id")
                    continue
            if not ph.tasks:
                pre_errors.append(f"phase '{pid}' has no tasks — add concrete tasks inside it")
                continue
            seen_ids.add(pid)
            child_ids: list[str] = []

            for tk in ph.tasks:
                tid = _normalise_id(tk.id)
                if not tid:
                    pre_errors.append(f"invalid task id {tk.id!r} in phase '{pid}'")
                    continue
                if tid in seen_ids:
                    pre_errors.append(f"duplicate task id '{tid}'")
                    continue
                if tid in preserved:
                    pre_errors.append(f"task id '{tid}' already exists with status '{preserved[tid].status}' — use a new id")
                    continue
                asked_part = (tk.part or "").strip()
                if asked_part and parts is not None and asked_part not in parts:
                    known = ", ".join(sorted(parts)) if parts else "none"
                    pre_errors.append(f"task '{tid}' names unknown part '{asked_part}' (known: {known})")
                    continue
                if self.engine == "godot":
                    for ch in tk.checks or []:
                        if isinstance(ch, dict) and ch.get("type") == "command":
                            cmd = str(ch.get("cmd") or ch.get("command") or "")
                            ref = godot_shell_check_refusal(cmd)
                            if ref:
                                pre_errors.append(f"task '{tid}': {ref}")
                seen_ids.add(tid)
                child_ids.append(tid)
                new_nodes.append(
                    TaskNode(
                        id=tid,
                        title=tk.title.strip(),
                        status="todo",
                        acceptance=tk.acceptance.strip(),
                        interfaces=tk.interfaces.strip(),
                        parent=pid,
                        children=[],
                        checks=list(tk.checks or []),
                        body=tk.body.strip(),
                        components=[c.strip() for c in (tk.components or []) if c and c.strip()],
                        part=asked_part,
                        after=[_normalise_id(a) or a for a in (tk.after or []) if a and str(a).strip()],
                        covers=[c.strip() for c in (tk.covers or []) if c and c.strip()],
                        reference=tk.reference.strip(),
                        makes_reference=bool(tk.makes_reference),
                    )
                )

            if pid in preserved:
                parent_node = preserved[pid]
                merged_kids = list(dict.fromkeys([*parent_node.children, *child_ids]))
                parent_node.children = merged_kids
                if parent_node.status == "done":
                    parent_node.status = "todo"
                new_nodes.append(parent_node)
            else:
                new_nodes.append(
                    TaskNode(
                        id=pid,
                        title=ph.title.strip(),
                        status="todo",
                        acceptance=ph.acceptance.strip(),
                        parent=None,
                        children=child_ids,
                        after=[_normalise_id(a) or a for a in (ph.after or []) if a and str(a).strip()],
                    )
                )

        if pre_errors:
            return {
                "ok": False,
                "saved": False,
                "errors": pre_errors,
                "hint": "Fix these issues and call `submit_plan` again.",
            }

        # Write optional components (only if provided and working_dir exists)
        comps = []
        if args.components and wd:
            cs = ComponentStore(wd)
            comps = [
                Component(
                    id=_normalise_id(c.id) or c.id,
                    name=c.name.strip(),
                    purpose=c.purpose.strip(),
                    paths=[p.strip() for p in c.paths if p and p.strip()],
                    depends_on=[_normalise_id(d) or d for d in c.depends_on if d and d.strip()],
                    kind="kernel" if c.kind == "kernel" else "normal",
                )
                for c in args.components
            ]
            cs.save(comps)
        elif wd:
            comps = ComponentStore(wd).load()

        # Replace unstarted `todo` draft nodes cleanly while keeping preserved finished/active nodes
        bp_dir = bp._dir(self.session_id)
        if bp_dir.is_dir():
            for old in existing:
                if old.status == "todo" and old.id not in seen_ids:
                    try:
                        (bp_dir / f"{old.id}.md").unlink()
                    except OSError:
                        pass

        # Write parent phases first, then children, then reindex once
        ordered = [n for n in new_nodes if clean_parent(n.parent) is None] + [
            n for n in new_nodes if clean_parent(n.parent) is not None
        ]
        for node in ordered:
            bp._write_node_no_reindex(self.session_id, node)
        bp._reindex(self.session_id)

        if self.emit is not None:
            from glyph.agent.events import BlueprintUpdated
            self.emit(BlueprintUpdated())

        all_nodes = bp.list_nodes(self.session_id)
        review = validate_spec_plan(all_nodes, spec, comps or None, godot_fennara=self.godot_fennara)
        if not review.ok:
            return {
                "ok": False,
                "saved": True,
                "errors": [p.message for p in review.errors],
                "warnings": [p.message for p in review.warnings],
                "hint": (
                    "The plan draft was saved but FAILED review. Fix EVERY error above and call "
                    "`submit_plan` again."
                ),
            }

        spec.plan_attempts = 0
        spec.plan_error_fp = []
        st.save(self.session_id, spec)
        self._emit_spec_updated()

        summary = spec_plan_summary(all_nodes, spec)
        return {
            "ok": True,
            "saved": True,
            "end_turn": True,
            "summary": summary,
            "warnings": [p.message for p in review.warnings],
            "note": (
                f"{summary}\n\nThe plan passed review and is ready in the Plan tab, and this turn "
                f"ends now. Give the person a concise overview in their language and ask when to "
                f"run it."
            ),
        }
