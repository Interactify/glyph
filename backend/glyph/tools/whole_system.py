"""`whole_system` — start every repository of the project together for a test, and say what it saw.

On request only (the `whole_system` plugin, 2+ repositories). The args carry no free text: the
action is the whole request, so nothing the model writes can steer what runs. Everything it reports is
built by code from what the processes did (`glyph.whole.run`), and what Glyph could not do on its own
goes on the gap list (`glyph.knowledge.gaps`).
"""
from __future__ import annotations

import os
from typing import Any, Literal

from pydantic import BaseModel, Field

from glyph.tools.base import Tool


class WholeSystemArgs(BaseModel):
    action: Literal["check", "seams", "order", "gaps"] = Field(
        description="check: start every repository together for a test and report each one's "
                    "state; seams: also run every declared seam test with its producer up and then "
                    "stopped, and name each changed seam no test crosses; order: the order the "
                    "repositories' changes can deploy in, every intermediate state started and "
                    "tested; gaps: what Glyph could not do on its own for this project (read-only).")


def _gap_row(g) -> dict:
    return {"sentence": g.sentence, "times": g.times, "last_seen": g.last_seen,
            "evidence": g.evidence}


def gaps_result(project_dir: str) -> dict:
    from glyph.knowledge.gaps import GapStore
    return {"ok": True, "gaps": [_gap_row(g) for g in GapStore(project_dir).open()]}


def _usable(parts) -> list[tuple[str, str]]:
    return [(str(n), str(r)) for n, r in (parts or []) if str(r or "").strip()]


def _declarations_ignored(usable, gaps) -> list[dict]:
    """Where git ignores a part's declarations, the exact rule to change — nothing is written
    (`glyph_ignore.ignored_declarations`). Each one is on the gap list until it is changed."""
    from glyph.glyph_ignore import ignored_declarations
    out = []
    for p, root in usable:
        found = ignored_declarations(root)
        subjects = set()
        for f in found:
            out.append({"part": p, "said": f["said"], "rule": f["rule"]})
            if f["rule"] and gaps is not None:
                subject = f"{f['rule']} `{f['pattern']}`"
                subjects.add(subject)
                gaps.record("declaration_ignored", part=p, subject=subject, evidence=f["said"],
                            source="whole_system")
        if gaps is not None:
            for g in gaps.open():
                if g.kind == "declaration_ignored" and g.part == p and g.subject not in subjects:
                    gaps.resolve("declaration_ignored", part=p, subject=g.subject,
                                 source="whole_system")
    return out


async def _may_start_live(usable, facts, gaps, asker) -> tuple[bool, dict | None]:
    """The person's yes to start the project's services in their own checkouts (`live_consent`).
    Without it: nothing starts, the result says "not measured", and the gap list says why."""
    from glyph.whole.ask import live_consent
    consent = await live_consent(facts, asker, [p for p, _r in usable])
    if consent.allowed:
        gaps.resolve("live_run_not_allowed", source="whole_system")
        return True, None
    gaps.record("live_run_not_allowed",
                evidence=(f"the person said: {consent.said}" if consent.said
                          else "nobody could be asked"), source="whole_system")
    out = {"ok": False, "not_measured": True,
           "verdict": "Not measured: Glyph has no yes to start the project's services in your own "
                      "checkouts.",
           "error": ("You said no to starting the project's services in your checkouts, so nothing "
                     "was started." if consent.said else
                     "Nobody could be asked whether Glyph may start the project's services in your "
                     "checkouts, so nothing was started. Answer that once in a conversation, or run "
                     "`glyph system check --allow-live`.")}
    if consent.said:
        out["answers"] = {"live_run": consent.said}
    return False, out


def _busy(e) -> dict:
    return {"ok": False, "error": str(e)}


async def run_check(project_id: str, parts, *, project_dir: str, asker, smoke=None, run_command=None,
                    on_gaps_change=None, poll: float = 0.2,
                    timeout_override: float | None = None) -> dict:
    """The `check` core, shared by the tool and `POST /api/projects/{id}/whole/check` (which passes
    no asker, so a down part is left out this time and said so)."""
    from glyph.knowledge.gaps import GapStore
    from glyph.knowledge.project_facts import ProjectFacts
    from glyph.whole.ask import part_state, start_deciding
    from glyph.whole.run import RunBusy, default_smoke, run_argv
    usable = _usable(parts)
    if len(usable) < 2:
        return {"ok": False, "error": "this project has one repository — use preview to start it"}
    gaps = GapStore(project_dir, on_change=on_gaps_change)
    facts = ProjectFacts(project_dir)
    ignore = _declarations_ignored(usable, gaps)
    allowed, refused = await _may_start_live(usable, facts, gaps, asker)
    if not allowed:
        return {**refused, "ignore": ignore}
    try:
        async with start_deciding(project_id, usable, project_dir=project_dir, facts=facts,
                                  asker=asker, gaps=gaps, smoke=smoke or default_smoke,
                                  run_command=run_command or run_argv, poll=poll,
                                  timeout_override=timeout_override) as (run, deciding):
            names = run.part_names()
            rows = [{"part": p, "state": part_state(run, p),
                     "services": [r.to_dict() for r in run.rows_for(p)]} for p in names]
            verdict = run.verdict()
            result: dict[str, Any] = {
                "ok": not deciding.stop,
                "verdict": verdict,
                "parts": rows,
                "left_out": [{"part": p, "why": w} for p, w in deciding.left_out.items()],
                "problems": list(run.problems),
                "gaps": [g.sentence for g in gaps.open() if not g.part or g.part in names],
                "ignore": ignore,
            }
            if deciding.answers:
                result["answers"] = dict(deciding.answers)
            if deciding.stop:
                said = deciding.answers.get(deciding.stopped_on, "")
                result["error"] = (f"The person chose to stop at {deciding.stopped_on}: {said}"
                                   if said else f"The person chose to stop at {deciding.stopped_on}.")
    except RunBusy as e:
        return _busy(e)
    return result


def _reconcile(gaps, kind: str, current: set[tuple[str, str]]) -> None:
    """Resolve every open row of `kind` whose (part, subject) this run no longer meets — a seam that
    stopped changing, a test file that was deleted — so none stays open for good."""
    for g in gaps.open():
        if g.kind == kind and (g.part, g.subject) not in current:
            gaps.resolve(kind, part=g.part, subject=g.subject, source="whole_system")


async def run_seams(project_id: str, parts, *, project_dir: str, asker, line: str = "",
                    smoke=None, run_command=None, on_gaps_change=None, poll: float = 0.2,
                    timeout_override: float | None = None) -> dict:
    """The `seams` core: start the whole system, run EVERY declared seam test (not only those on
    changed seams — a scan miss must not shrink the check), and name each changed seam no test
    crosses, with where to write one. Whether a test counts is decided here, by code."""
    from glyph.improve.integration_scan import scan as integration_scan
    from glyph.knowledge.gaps import GapStore
    from glyph.knowledge.project_facts import ProjectFacts
    from glyph.whole.ask import start_deciding
    from glyph.whole.order import to_completion
    from glyph.whole.run import RunBusy, default_smoke, run_argv
    from glyph.whole.seams import (changed_seams, load_seam_tests, run_seam_tests,
                                   untested_changes, verdict_line)
    from glyph.whole.span import change_span
    usable = _usable(parts)
    if len(usable) < 2:
        return {"ok": False, "error": "this project has one repository — use preview to start it"}
    rc = run_command or run_argv
    gaps = GapStore(project_dir, on_change=on_gaps_change)
    facts = ProjectFacts(project_dir)
    roots = dict(usable)
    ignore = _declarations_ignored(usable, gaps)
    allowed, refused = await _may_start_live(usable, facts, gaps, asker)
    if not allowed:
        return {**refused, "ignore": ignore}
    try:
        async with start_deciding(project_id, usable, project_dir=project_dir, facts=facts,
                                  asker=asker, gaps=gaps, smoke=smoke or default_smoke,
                                  run_command=rc, poll=poll,
                                  timeout_override=timeout_override) as (run, deciding):
            if deciding.stop:
                said = deciding.answers.get(deciding.stopped_on, "")
                return {"ok": False, "verdict": run.verdict(), "answers": dict(deciding.answers),
                        "error": f"The person chose to stop at {deciding.stopped_on}"
                                 + (f": {said}" if said else ".")}
            tests, problems = load_seam_tests(roots)
            scanned = await to_completion(integration_scan, roots)
            span = await change_span(usable, line=line, run_command=rc)
            changed = changed_seams(scanned, span)
            results = await run_seam_tests(run, tests, scanned, gaps=gaps)
            untested = untested_changes(changed, tests)
            for u in untested:
                gaps.record("seam_untested", subject=u["seam"], evidence=u["instruction"],
                            source="whole_system")
            _reconcile(gaps, "seam_untested", {("", u["seam"]) for u in untested})
            _reconcile(gaps, "seam_producer_unknown",
                       {("", r.test.seam) for r in results
                        if r.verdict == "not_measured" and not r.producer
                        and r.reason == "no part is seen producing it"})
            _reconcile(gaps, "seam_test_not_crossing",
                       {(r.producer, r.test.seam) for r in results if r.verdict == "not_crossing"})
            system = run.verdict()
    except RunBusy as e:
        return _busy(e)
    return {"ok": True,
            "verdict": verdict_line(results, untested),
            "system": system,
            "results": [r.to_dict() for r in results],
            "untested": untested,
            "changed": [f"{e['method']} {e['canonical']}".strip() if e.get("kind") == "http"
                        else f"{e['kind']} {e['canonical']}" for e in changed],
            "span": {p: s.to_dict() for p, s in span.items()},
            "left_out": [{"part": p, "why": w} for p, w in deciding.left_out.items()],
            "problems": [*run.problems, *problems],
            "ignore": ignore}


#: What the `order` action may spend of the tool's own bound before it stops at the state it has
#: reached and reports the rest as not measured.
ORDER_BUDGET = 1800 - 90


def _sweep_order_dirs(project_dir: str) -> None:
    """Work dirs an earlier order check left behind (a crash, a cancel mid-copy)."""
    import shutil
    from pathlib import Path
    try:
        for d in (Path(project_dir) / "whole").glob("order-*"):
            shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass


async def run_order(project_id: str, parts, *, project_dir: str, line: str = "", smoke=None,
                    run_command=None, on_gaps_change=None, budget: float = ORDER_BUDGET,
                    progress=None) -> dict:
    """The `order` core: the change's span per part, the steps its seams put it in, every
    intermediate state materialised and checked, and the record written. Never asks: a remembered
    "leave it out" still applies — and makes the step of a part it leaves out "not measured"; any
    other part that will not start makes that state not measured. It runs in Glyph's own copies
    (`git archive`), never in the person's checkouts, so it needs no yes to start anything there.
    Glyph's work dir is removed afterwards."""
    import shutil
    import time
    import uuid
    from datetime import datetime, timezone

    from glyph.improve.integration_scan import scan as integration_scan
    from glyph.knowledge.gaps import GapStore
    from glyph.knowledge.project_facts import ProjectFacts
    from glyph.whole.order import (check_order, materialize, order_parts, to_completion,
                                   union_edges, write_record)
    from glyph.whole.run import RunBusy, _whole_lock, default_smoke, run_argv
    from glyph.whole.span import change_span
    usable = _usable(parts)
    if len(usable) < 2:
        return {"ok": False, "error": "this project has one repository — use preview to start it"}
    if _whole_lock(project_id).locked():
        return _busy(RunBusy("another test run of this project is running; try again when it has "
                             "finished"))
    rc = run_command or run_argv
    gaps = GapStore(project_dir, on_change=on_gaps_change)
    facts = ProjectFacts(project_dir)
    roots = dict(usable)
    ignore = _declarations_ignored(usable, gaps)
    _sweep_order_dirs(project_dir)
    span = await change_span(usable, line=line, run_command=rc)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    work_dir = os.path.join(project_dir, "whole", f"order-{stamp}-{uuid.uuid4().hex[:6]}")
    deadline = time.monotonic() + budget
    notes: list[str] = []
    try:
        base_trees = {}
        for p, root in usable:
            sp = span.get(p)
            if sp is not None and sp.examined and sp.files:
                dest = os.path.join(work_dir, "base", p)
                why = await to_completion(materialize, root, sp.base, dest)
                if why:
                    # Said, never silent: without the base, a seam the change removed is unseen.
                    notes.append(f"The base of {p} could not be read ({why}), so a seam its change "
                                 "removed cannot order the steps")
                    base_trees[p] = root
                else:
                    base_trees[p] = dest
            else:
                base_trees[p] = root
        base_scan = await to_completion(integration_scan, base_trees)
        live_scan = await to_completion(integration_scan, roots)
        edges = union_edges(base_scan, live_scan)
        steps, evidence = order_parts(span, edges, [p for p, _r in usable])
        try:
            result = await check_order(project_id, usable, span, steps, work_dir=work_dir,
                                       smoke=smoke or default_smoke, run_command=rc, gaps=gaps,
                                       facts=facts, edges=edges, evidence=evidence,
                                       live_roots=roots, deadline=deadline, progress=progress,
                                       notes=notes)
        except RunBusy as e:
            return _busy(e)
        record = write_record(project_dir, line=line, span=span, result=result)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    return {"ok": True, "verdict": record["verdict"], "deploy_plan": record["deploy_plan"],
            "change_broken": record["change_broken"], "evidence": record["evidence"],
            "steps": record["steps"], "states": record["states"], "reasons": record["reasons"],
            "unproven": record["unproven"], "status": "fresh", "ignore": ignore,
            "span": {p: s.to_dict() for p, s in span.items()}}


async def order_record(project_id: str, parts, *, project_dir: str, run_command=None) -> dict | None:
    """The last order check's record with `status` (fresh/stale) — read from the file; the only
    thing run is the read-only git that says whether any part has moved since."""
    from glyph.whole.order import order_status, read_record
    from glyph.whole.run import run_argv
    from glyph.whole.span import change_span
    record = read_record(project_dir)
    if record is None:
        return None
    span_now = await change_span(_usable(parts), line=str(record.get("line") or ""),
                                 run_command=run_command or run_argv)
    return {**record, "status": order_status(record, span_now)}


class WholeSystemTool(Tool):
    name = "whole_system"
    description = (
        "Starts every repository of this project together for a test, each from its own start "
        "instructions and with the stand-ins the project itself declares. `check` returns each "
        "repository's state (ready at the address it printed, down and why, left out); `seams` "
        "runs the tests that cross a seam between repositories and says which changed seam no test "
        "crosses yet; `order` checks the order the repositories' changes can deploy in, starting "
        "and testing every intermediate state; `gaps` returns what Glyph could not do on its own. "
        "A seam test is declared in the consuming repository's .glyph/seams/<name>.yaml (name, "
        "seam, run); Glyph runs it with $GLYPH_PRODUCER_URL set to the address the producing "
        "repository printed in this run — read it from there, never hard-code an address. It "
        "never touches the person's running dev environment, containers or preview.")
    args_model = WholeSystemArgs
    # One bound per tool (loop.py), sized for the slowest action. Waiting for the person's answer
    # inside it is not counted (`waiting_for_person`), and each readiness wait has its own timeout.
    timeout_s = 1800

    def __init__(self, project=None, *, line=None, run_command=None, smoke=None):
        #: () -> (parts, project_id), resolved per call (the `preview` resolver).
        self._project = project
        #: async (project_id) -> the project's working line, "" for each repository's default.
        self._line = line
        self._run_command = run_command
        self._smoke = smoke
        self.project_dir = ""        # wired per run by the engine: the project's Glyph dir
        self.asker = None            # the run's clarify asker; None when no one can be asked
        self.unattended = None       # () -> bool: is nobody watching this run?
        self.on_gaps_change = None   # (project_id) -> None: announce a gap-list change

    async def _resolve(self):
        resolved = self._project() if self._project else ([], "")
        if hasattr(resolved, "__await__"):
            resolved = await resolved
        return resolved

    async def run(self, args: WholeSystemArgs) -> dict[str, Any]:
        parts, project_id = await self._resolve()
        if not project_id or not self.project_dir:
            return {"ok": False, "error": "whole_system is not available in this context"}
        if args.action == "gaps":
            return gaps_result(self.project_dir)
        if len(_usable(parts)) < 2:
            return {"ok": False, "error": "this project has one repository — use preview to start it"}
        asker = self.asker
        if self.unattended is not None and self.unattended():
            asker = None
        notify = self.on_gaps_change
        line = ""
        if args.action in ("seams", "order") and self._line is not None:
            try:
                line = str(await self._line(project_id) or "")
            except Exception:                          # noqa: BLE001 — no line: each default
                line = ""
        if args.action == "order":
            from glyph.agent.progress import report
            return await run_order(project_id, parts, project_dir=self.project_dir, line=line,
                                   smoke=self._smoke, run_command=self._run_command,
                                   on_gaps_change=(lambda: notify(project_id)) if notify else None,
                                   progress=report)
        if args.action == "seams":
            return await run_seams(project_id, parts, project_dir=self.project_dir, asker=asker,
                                   line=line, smoke=self._smoke, run_command=self._run_command,
                                   on_gaps_change=(lambda: notify(project_id)) if notify else None)
        return await run_check(project_id, parts, project_dir=self.project_dir, asker=asker,
                               smoke=self._smoke, run_command=self._run_command,
                               on_gaps_change=(lambda: notify(project_id)) if notify else None)
