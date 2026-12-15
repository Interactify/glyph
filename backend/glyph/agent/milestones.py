"""Judge a plan's finished milestones against their OWN promises.

A container is marked done the moment its last child is, and until now nothing ever asked whether
what the container itself promised holds. Measured on Milestone 5: m5-00 was the only node in the
tree whose acceptance named the visible outcome — "the terrain rises" — its two declared checks were
`file_exists` on files that existed before the milestone began, and six green children rolled it up.
The plan reported complete over an app that rendered nothing.

The rules, each paid for by a defect:

- A PROMISE IN PROSE IS SETTLED ONLY BY A JUDGEMENT. Declared checks still run, and a failing one
  fails the milestone outright — but a passing one does not settle a promise it cannot see. The
  only functional check any real container declared was `npm run build` under "a main menu overlays
  the running 3D scene": green, and silent about the menu.
- A CHECK THE TASKS UNDER IT WROTE is not independent evidence for the milestone either, exactly as
  it is not for a single task: container results are stamped against what those tasks changed.
- A VERIFIER THAT SAID NOTHING SAID NOTHING. A crashed model, a verdict cut off before its
  conclusion or a judge that raised carries no APPROVED or REJECTED (nor the retired GODKENDT/AFVIST
  spellings), and recording it as a NO failed milestones nobody judged. It is asked once more; still
  silent, the milestone is marked NOT JUDGED (`unjudged`) and reported as such — not a no, and not
  done either: skipping it quietly left the plan reading done over exactly the promise this module
  exists to judge.
- A NO STAYS A NO until a verdict says yes. Fresh check output never erases it.
- A YES IS ABOUT THE PROJECT IT SAW. It is stored with a fingerprint of every task in the plan, and
  judged again when any of that work is redone: the fix for one milestone can break another that
  already held, and a fingerprint of only the tasks under it never noticed.
- A FIX TASK IS NOT A MILESTONE. The engine's fix task carries its milestone's promise; split, it
  became a container with that promise and a fresh round budget, judged before its milestone and
  given fix tasks of its own, one level deeper every round. It is judged with the milestone it serves.
- CHILDREN FIRST. A milestone whose sub-milestone does not hold, or could not be judged, is not
  judged at all — asking would tell the verifier "✓ sub-milestone" about one that just failed. Over
  one that does not hold it keeps no YES either.
- ONLY FINISHED WORK. A milestone with a task under it that is not done (reopened, or added since)
  is not judged: the judge would be told every task is done.
- A STOP IS NOT A VERDICT. A Stop denies what was waiting on approval, so a check cut short by one
  reads as a failure; nothing it produced is written. What was not judged yet is marked so, and is
  judged the next time the plan runs.

What a failure means is the caller's to decide (the engine adds a task to fix it and carries on, a
bounded number of times — counted on the node, `fix_rounds`, because a failure of the milestone's own
declared check never had a verdict to count on). Nodes are never re-opened here: a status set on a
container whose children are all done is rolled straight back by `reconcile_done`.
"""
from __future__ import annotations

import hashlib
import json

from glyph.agent.accept_runner import format_results, self_authored_check, unverified_container
from glyph.agent.verification import explicit_verdict

#: The verifier reads at most this much of the claim it is shown (engine._make_verifier caps it at
#: 2000); every task under the milestone gets a share of it, instead of the first few getting all of
#: it and the rest silently nothing.
_CLAIM_BUDGET = 1900
#: The mark a milestone carries while it is being judged — what a restart in the middle leaves.
_ENDED_BEFORE = "the run ended before it was judged"
#: The mark a milestone carries when a person, not a run, marked a task under it done.
MARKED_DONE_BY_HAND = "a task under it was marked done by hand, and it has not been judged since"
#: What a milestone over one that does not hold, or was not judged, is waiting for: it is not judged
#: until then (asking would tell the judge "✓" about what just failed), and it is not done either.
_WAITS_ON_A_NO = "it is judged once the milestones under it hold"
_WAITS_ON_SILENCE = "it is judged once the milestones under it have been judged"
#: A verdict's conclusion is at its END. Kept: the opening, then the tail.
_VERDICT_HEAD, _VERDICT_TAIL = 400, 1500


def _run_mark(why: str) -> bool:
    """Is this a mark about where the RUN got to — ended, stopped, waiting on what is below — which the
    run replaces as it gets further? The others (a judge's silence, a task marked done by hand, a
    rewritten promise) say something about the milestone itself and stand until it is judged."""
    why = why or ""
    return (why in (_ENDED_BEFORE, _WAITS_ON_A_NO, _WAITS_ON_SILENCE)
            or (why.startswith("the run was ") and why.endswith(" before it was judged")))


def _keep_conclusion(report: str) -> str:
    report = report or ""
    if len(report) <= _VERDICT_HEAD + _VERDICT_TAIL:
        return report
    return report[:_VERDICT_HEAD] + "\n…\n" + report[-_VERDICT_TAIL:]


def _descendants(node, get_node) -> list:
    out, stack, seen = [], list(getattr(node, "children", None) or []), set()
    while stack:
        cid = stack.pop()
        if cid in seen:
            continue
        seen.add(cid)
        child = get_node(cid)
        if child is None:
            continue
        out.append(child)
        stack.extend(child.children or [])
    return out


def finished_words(tasks) -> str:
    """How every task among `tasks` (leaves; containers are skipped) ended, for a line that says
    they all finished: "done" when none was cancelled, "finished (N done, M cancelled)" otherwise.
    A cancelled task is settled but not done — a judge told "every task is done" about one that was
    cancelled was told something the record does not say."""
    leaves = [t for t in tasks if not t.children]
    gone = sum(1 for t in leaves if t.status == "cancelled")
    if not gone:
        return "done"
    done = sum(1 for t in leaves if t.status == "done")
    return f"finished ({done} done, {gone} cancelled)"


def every_task_under(node, get_node) -> str:
    """`finished_words` over the tasks under a milestone."""
    return finished_words(_descendants(node, get_node))


def _basis(tasks) -> str:
    """What a verdict was judged against: every task in the plan and what it reported."""
    rows = sorted((d.id, d.status, d.result or "", sorted(d.touched or []))
                  for d in tasks if not d.children)
    return hashlib.sha1(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()


def _own_results(node) -> list[dict]:
    return [r for r in (getattr(node, "check_results", None) or []) if r.get("container")]


def _does_not_hold(node) -> bool:
    return any(r.get("passed") is False for r in _own_results(node))


def _held_verdict(node) -> dict | None:
    return next((r for r in _own_results(node)
                 if r.get("type") == "verdict" and r.get("passed") is True), None)


def _reported(node, get_node, not_holding: set[str]) -> str:
    kids = [k for k in (get_node(cid) for cid in (node.children or [])) if k is not None]
    if not kids:
        return "(nothing)"
    # Every task gets a share, and the whole never outgrows the budget: with a floor per line and no
    # total, the tasks past the 24th were cut off by the verifier's own cap — on a fix loop, the
    # newest ones, including the fix that made the milestone hold.
    budget = _CLAIM_BUDGET - 40                     # room for the line that says what was left out
    share = max(60, budget // len(kids) - 1)
    lines, used = [], 0
    for i, k in enumerate(kids):
        if k.status == "cancelled":
            # Settled, not done: the judge is told it was cancelled and why, never "✓".
            why = " ".join((k.cancel_reason or "").split())
            head = f"× {k.title} — " + (f"cancelled: {why}" if why else
                                        # a milestone rolled up to cancelled: the reasons are its
                                        # tasks', not missing
                                        "all its tasks were cancelled" if k.children else
                                        "cancelled (no reason recorded)")
        elif k.children and k.fix_for:
            # A fix task that split: what its pieces reported is what the judge needs to see.
            pieces = [d for d in _descendants(k, get_node) if not d.children]
            said = "; ".join(" ".join((d.result or "").split()) for d in pieces if d.result)
            head = f"✓ {k.title}" + (f" — {said}" if said else "")
        elif k.children:
            if k.id in not_holding or _does_not_hold(k):
                head = f"✗ {k.title} — its own promise does NOT hold"
            else:
                head = "✓ " + k.title + (" — its own promise was judged to hold" if _held_verdict(k) else "")
        else:
            result = " ".join((k.result or "").split())
            head = f"✓ {k.title}" + (f" — {result}" if result else "")
        line = head if len(head) <= share else head[:share - 1] + "…"
        if used + len(line) + 1 > budget:
            lines.append(f"… and {len(kids) - i} more task(s) under it, not shown")
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def _stopping(should_stop) -> str:
    """Why the sweep has to stop now — "" when it does not. `should_stop` may say why ("paused")."""
    if should_stop is None:
        return ""
    try:
        why = should_stop()
    except Exception:
        return ""
    if not why:
        return ""
    return why if isinstance(why, str) else "stopped"


def _to_look_at(node, get_node, not_holding: set[str], unheard: set[str], basis: str):
    """What the sweep needs to judge this container, or None when there is nothing to do: it made no
    promise, it is a fix task that split, work under it is not finished, or its promise is settled
    and about the project as it is."""
    if node.fix_for:
        return None                                     # judged with the milestone it serves
    promised = (node.acceptance or "").strip()
    if not promised and not node.checks:
        return None                                     # grouping, not a promise
    below = _descendants(node, get_node)
    if any(d.status not in ("done", "cancelled") for d in below):
        return None                                     # not finished: nothing to judge yet
    held = _held_verdict(node)
    milestones_below = [d for d in below if d.children and not d.fix_for]
    failed_below = [d for d in milestones_below if d.id in not_holding or _does_not_hold(d)]
    unheard_below = [d for d in milestones_below if d.id in unheard]
    # Declared checks settle a milestone only for the project they ran against — the same rule as a
    # YES: a milestone its green checks settled was otherwise never checked again, whatever broke.
    checked = [r for r in _own_results(node) if r.get("type") != "verdict"]
    checks_current = not node.checks or any(r.get("basis") == basis for r in checked)
    if (not unverified_container(node) and not failed_below and not unheard_below
            and (held is None or held.get("basis") == basis) and checks_current
            and (not node.unjudged or _run_mark(node.unjudged))):
        # Settled, and about this work. Not a milestone marked for a reason of its own: a task a
        # person marked done by hand can leave every record exactly as it was judged.
        return None
    return promised, below, basis, held, failed_below, unheard_below


async def milestone_sweep(list_nodes, get_node, write_node, *, run_checks, verifier,
                          should_stop=None, on_unjudged=None) -> dict:
    """Judge every finished milestone whose own promise is not settled.

    Returns `{"failures": [{"id", "title", "reason", "fix_rounds"}], "unheard": [{"id", "title",
    "reason"}], "stopped": bool}`.

    `run_checks(declared) -> {"ran", "results"}` and `verifier(task, acceptance, node_id, reported)
    -> (ok, report)` are injected. `verifier=None` means verification is switched off: a promise only
    the verifier could judge is reported through `on_unjudged(node, why)`, not failed — nobody was
    allowed to make that judgement, so it is not a no. `should_stop()` is asked before every
    milestone, after its checks and after a silent verdict; a string it returns ("paused") is the
    word the unjudged marker uses.
    """
    nodes = list(list_nodes())
    by_id = {n.id: n for n in nodes}
    basis = _basis(nodes)

    def depth(n) -> int:
        d, cur, seen = 0, n, set()
        while cur.parent and cur.parent in by_id and cur.parent not in seen:
            seen.add(cur.parent)
            cur = by_id[cur.parent]
            d += 1
        return d

    containers = sorted((n for n in nodes if n.children and n.status == "done"),
                        key=depth, reverse=True)
    failures: list[dict] = []
    unheard: list[dict] = []
    not_holding: set[str] = set()
    unheard_ids: set[str] = set()
    stopped = False

    def _mark_not_judged(rest, why: str) -> bool:
        """Mark what was still owed a judgement; True when anything was — a stop with nothing left
        to judge is not an unsettled plan."""
        owed = False
        for listed in rest:
            fresh = get_node(listed.id)
            look_ = _to_look_at(fresh, get_node, not_holding, unheard_ids, basis) if fresh is not None else None
            if look_ is None:
                continue
            owed = True
            if (fresh.unjudged and not _run_mark(fresh.unjudged)) or _does_not_hold(fresh):
                continue                                # already says why it is not settled
            mark = (_WAITS_ON_A_NO if look_[4] else _WAITS_ON_SILENCE if look_[5]
                    else f"the run was {why} before it was judged")
            if fresh.unjudged != mark:
                fresh.unjudged = mark
                write_node(fresh)
        return owed

    for idx, listed in enumerate(containers):
        why = _stopping(should_stop)
        if why:
            stopped = _mark_not_judged(containers[idx:], why)
            break
        node = get_node(listed.id)
        if node is None:
            continue                                    # removed since the tree was listed
        look = _to_look_at(node, get_node, not_holding, unheard_ids, basis)
        if look is None:
            if node.unjudged and node.children and all(
                    d.status in ("done", "cancelled") for d in _descendants(node, get_node)):
                node.unjudged = ""                      # settled since it was marked
                write_node(node)
            continue
        promised, below, basis, held, failed_below, unheard_below = look

        if held is not None and held.get("basis") != basis:
            # A YES about work that has changed is no longer an answer — dropped before anything else
            # can settle on it, whether or not the declared checks then manage to run.
            node = get_node(listed.id)
            if node is None:
                continue
            node.check_results = [r for r in node.check_results
                                  if not (r.get("container") and r.get("type") == "verdict"
                                          and r.get("passed") is True)]
            write_node(node)
            held = None

        if verifier is not None and not failed_below and not unheard_below and not _does_not_hold(node):
            # Owed a judgement from here on: a restart in the middle of judging left no verdict and no
            # mark, and a finished plan read Done over a promise nobody had judged.
            node = get_node(listed.id)
            if node is None:
                continue
            if not node.unjudged or (_run_mark(node.unjudged) and node.unjudged != _ENDED_BEFORE):
                node.unjudged = _ENDED_BEFORE
                write_node(node)

        if node.checks:
            try:
                out = await run_checks(list(node.checks))
            except Exception:
                out = {"ran": 0, "results": []}
            why = _stopping(should_stop)
            if why:
                stopped = _mark_not_judged(containers[idx:], why)
                break
            if not out.get("ran"):
                # Tried against this work and nothing could run (a check with no type, a timeout):
                # written down with the basis, or the milestone was looked at again on every sweep
                # and a Stop marked a milestone that was settled as not judged.
                node = get_node(listed.id)
                if node is None:
                    continue
                verdicts = [r for r in _own_results(node) if r.get("type") == "verdict"]
                node.check_results = [{"type": "checks", "name": "declared checks could not run",
                                       "container": True, "passed": None, "output": "", "basis": basis}
                                      ] + verdicts
                write_node(node)
            if out.get("ran"):
                # What the milestone and every task under it changed — containers included: a task
                # that split keeps what its own first attempt wrote on itself, not on its pieces.
                touched = sorted({p for d in [node, *below] for p in (d.touched or [])})
                fresh_results = []
                for r in out.get("results") or []:
                    r = dict(r, container=True, basis=basis)
                    own = self_authored_check(r, touched) if touched else ""
                    if own:
                        r["self_authored"] = own
                    fresh_results.append(r)
                node = get_node(listed.id)
                if node is None:
                    continue
                verdicts = [r for r in _own_results(node) if r.get("type") == "verdict"]
                node.check_results = fresh_results + verdicts      # a NO is never erased by checks
                failed = [r for r in fresh_results if r.get("passed") is False]
                if failed:
                    node.unjudged = ""
                    write_node(node)
                    failures.append({"id": node.id, "title": node.title,
                                     "reason": format_results({"results": failed}),
                                     "fix_rounds": _fix_rounds(node)})
                    not_holding.add(node.id)
                    continue
                write_node(node)

        if failed_below or unheard_below:
            # Its own promise includes what did not hold, or was not judged, below it: judged once
            # that has been. Over a NO it keeps no YES. It says what it waits for — not "the run
            # ended", which is not what happened, and not nothing: a planner that later dropped the
            # failing gate below left it reading Done over a promise nobody judged.
            node = get_node(listed.id)
            if node is None:
                continue
            changed = False
            if _does_not_hold(node):
                # Its own record says it does not hold; that is about the milestone itself and is
                # the newer fact. Marked "not judged" on top, it dropped out of what the Plan tab
                # reports as failing — a NO reported as a milestone nobody had looked at.
                if _run_mark(node.unjudged):
                    node.unjudged, changed = "", True
            elif not node.unjudged or _run_mark(node.unjudged):
                mark = _WAITS_ON_A_NO if failed_below else _WAITS_ON_SILENCE
                changed = node.unjudged != mark
                node.unjudged = mark
            if failed_below and held is not None:
                node.check_results = [r for r in node.check_results
                                      if not (r.get("container") and r.get("type") == "verdict"
                                              and r.get("passed") is True)]
                changed = True
            if changed:
                write_node(node)
            continue

        if not promised and not unverified_container(node):
            if node.unjudged or node.handed_over:
                node = get_node(listed.id)
                if node is None:
                    continue
                node.unjudged, node.handed_over = "", ""  # it holds: nothing is with the person
                write_node(node)
            continue                                    # declared checks only, independently green

        if verifier is None:
            if on_unjudged is not None:
                on_unjudged(node, unverified_container(node) or "its work was redone since it was judged")
            if node.unjudged:
                # Nobody is allowed to judge it: a mark that waits for a judgement would hold the
                # plan open for good, with a Run plan that can never settle it.
                node = get_node(listed.id)
                if node is None:
                    continue
                node.unjudged = ""
                write_node(node)
            continue

        acceptance = promised or ("the checks declared for it, which the tasks under it wrote "
                                  "themselves: " + ", ".join(str(c.get("cmd") or c.get("command")
                                                                 or c.get("path") or c) for c in node.checks))
        if not any(r.get("type") == "verdict" and r.get("passed") is False for r in _own_results(node)):
            # About to be asked, and nothing on record says it does not hold (a failing check row may
            # just have been replaced by a passing one): marked, so a process that dies while the
            # judge works does not leave a Done nobody gave.
            node = get_node(listed.id)
            if node is None:
                continue
            if not node.unjudged or (_run_mark(node.unjudged) and node.unjudged != _ENDED_BEFORE):
                node.unjudged = _ENDED_BEFORE
                write_node(node)
        report, verdict, why = "", None, ""
        for _attempt in range(2):                       # a judge that said nothing is asked once more
            try:
                _ok, report = await verifier(f"{node.title}\n\n{node.body or ''}".strip(), acceptance,
                                             node.id, _reported(node, get_node, not_holding))
            except Exception as exc:
                report = f"the judge failed: {type(exc).__name__}: {exc}"
                verdict = None
            else:
                verdict = explicit_verdict(report or "")
            if verdict is not None:
                break
            why = _stopping(should_stop)
            if why:
                break
        if verdict is None:
            if why:
                stopped = _mark_not_judged(containers[idx:], why)
                break
            node = get_node(listed.id)
            if node is None:
                continue
            tail = " ".join((report or "").split())[-300:]
            node.unjudged = "its judge gave no verdict, twice" + (f" — it ended: {tail}" if tail else "")
            write_node(node)
            unheard.append({"id": node.id, "title": node.title, "reason": node.unjudged})
            unheard_ids.add(node.id)
            continue
        node = get_node(listed.id)
        if node is None:
            continue                                    # removed while it was judged: nothing to write
        entry = {"type": "verdict", "name": "milestone verdict", "container": True,
                 "passed": verdict, "output": _keep_conclusion(report or ""), "basis": basis}
        node.check_results = [r for r in (node.check_results or [])
                              if not (r.get("container") and r.get("type") == "verdict")] + [entry]
        node.unjudged = ""
        if verdict:
            node.handed_over = ""                       # it holds: nothing is with the person
        write_node(node)
        if not verdict:
            failures.append({"id": node.id, "title": node.title, "reason": report or "",
                             "fix_rounds": _fix_rounds(node)})
            not_holding.add(node.id)
    return {"failures": failures, "unheard": unheard, "stopped": stopped}


def mark_owed(list_nodes, get_node, write_node, why: str = _ENDED_BEFORE, force=()) -> list[str]:
    """Mark every finished milestone that is owed a judgement and does not say so yet.

    The sweep that judges milestones runs when a plan run ends; until then the Plan tab reads only
    what is written on them. A milestone that rolled up to done, one whose verdict or checks are
    about work that has changed since, and one over a task a person marked done (`force`: the record
    can look exactly as it was judged) each read Done over a promise nobody had judged — after a
    process that died before the sweep, or a hand fix, which starts no sweep at all. The sweep
    clears the mark once it settles the milestone.

    Not marked: a fix task (judged with its milestone), one already marked or on record as not
    holding, one with work under it not done, and — unless forced — one never judged here at all,
    which is a plan from before milestones were judged. One over a milestone that does not hold says
    it waits for that."""
    nodes = list(list_nodes())
    by_id = {n.id: n for n in nodes}
    basis = _basis(nodes)
    force = set(force or ())
    marked = []
    for n in nodes:
        if (not n.children or n.status != "done" or n.fix_for or n.unjudged or _does_not_hold(n)
                or (not (n.acceptance or "").strip() and not n.checks)):
            continue
        below = _descendants(n, by_id.get)
        if any(d.status not in ("done", "cancelled") for d in below):
            continue
        look = _to_look_at(n, by_id.get, set(), set(), basis)
        if n.id not in force and (look is None or not _own_results(n)):
            continue
        fresh = get_node(n.id)
        if fresh is None or fresh.unjudged:
            continue
        fresh.unjudged = _WAITS_ON_A_NO if (look is not None and look[4]) else why
        write_node(fresh)
        marked.append(n.id)
    return marked


def ancestors(node_id, get_node) -> list[str]:
    """The ids above a task, nearest first."""
    out, seen = [], set()
    node = get_node(node_id)
    while node is not None and node.parent and node.parent not in seen:
        seen.add(node.parent)
        out.append(node.parent)
        node = get_node(node.parent)
    return out


def _fix_rounds(node) -> int:
    """How many times a task has already been added to make this milestone hold."""
    return int(getattr(node, "fix_rounds", 0) or 0)
