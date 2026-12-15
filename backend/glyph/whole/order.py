"""Ordered cross-repository change: an order in which every intermediate state still works, CHECKED
by running each state — never inferred.

What others depend on lands first (docs/harness.md Ring 2): for every seam a change touches, a changed
part that PRODUCES it goes before a changed part that CONSUMES it — and for a seam the change REMOVED
(seen only in the base scan), the consumer that stops using it goes first and the producer that
removes it last (spec §4 staging: add, move, remove). Parts that each consume what the other changed
are one joint step. With no seam linking the changed parts, the steps follow the project's part order
and every verdict says the order rests on no seam evidence.

Then every state is RUN: for k in 0..n, the parts of the first k steps at their tip and every other
part at its base, each materialised with `git archive` into Glyph's own work dir (the person's
checkouts are only ever read), the whole system started from those trees, and every seam test declared
in those trees plus the detected checks of the parts changed so far run against it. Three outcomes
(spec §3.1): `deployable`, `not_deployable`, `not_measured` — and a state where nothing ran, or where a
part would not start, is `not_measured`, never `deployable`. A test red at the base and red again is
not charged to the state (spec §2.4).

The record (`order.json`) is informational: it never gates, merges or delivers.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tarfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from glyph.whole.run import _last_line

CHECK_BOUND = 600.0


# ---- materialisation ---------------------------------------------------------
def materialize(root: str, sha: str, dest: str) -> str:
    """`sha`'s committed tree of `root`, extracted into `dest`. "" on success, else the reason.
    Nothing but `git archive` (a read) runs in `root`."""
    tar = f"{dest}.tar"
    try:
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
        res = subprocess.run(["git", "-C", root, "archive", "--format=tar", "-o", tar, sha],
                             capture_output=True, text=True, timeout=300, env=env,
                             stdin=subprocess.DEVNULL)
        if res.returncode != 0:
            return f"git archive of {sha[:12]} failed: {_last_line(res.stderr) or res.returncode}"
        os.makedirs(dest, exist_ok=True)
        with tarfile.open(tar) as tf:
            tf.extractall(dest, filter="data")
        return ""
    except (OSError, subprocess.SubprocessError, tarfile.TarError) as e:
        return f"could not materialise {sha[:12]}: {e}"
    finally:
        try:
            os.unlink(tar)
        except OSError:
            pass


_LFS = b"version https://git-lfs.github.com/spec/v1"


def tree_notes(root: str, sha: str, dest: str) -> list[str]:
    """Where a materialised tree differs from a checkout at the same commit, in plain words:
    submodules `git archive` leaves out, tracked paths marked `export-ignore`, and Git LFS
    pointers in place of their content. A state can pass or fail for these reasons rather than the
    change's, so the verdict names them. Read-only; [] when nothing differs."""
    try:
        env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
        res = subprocess.run(["git", "-C", root, "ls-tree", "-r", "-z", sha], capture_output=True,
                             timeout=120, env=env, stdin=subprocess.DEVNULL)
        if res.returncode != 0:
            return []
        subs, missing, lfs = [], [], []
        for entry in res.stdout.decode("utf-8", "replace").split("\0"):
            meta, _, path = entry.partition("\t")
            if not path:
                continue
            kind = meta.split(" ")[1] if len(meta.split(" ")) > 1 else ""
            full = Path(dest) / path
            if kind == "commit":
                subs.append(path)
            elif kind == "blob" and not full.exists() and not full.is_symlink():
                missing.append(path)
            elif kind == "blob" and full.is_file() and full.stat().st_size < 1024:
                with open(full, "rb") as fh:
                    if fh.read(len(_LFS)) == _LFS:
                        lfs.append(path)
        out = []
        if subs:
            out.append(f"its committed tree lacks submodule{'s' if len(subs) > 1 else ''} "
                       f"{', '.join(subs[:3])}")
        if missing:
            out.append(f"{len(missing)} tracked path{'s are' if len(missing) > 1 else ' is'} left "
                       f"out by export-ignore (e.g. {missing[0]})")
        if lfs:
            out.append(f"{len(lfs)} file{'s are' if len(lfs) > 1 else ' is'} a Git LFS pointer, "
                       f"not its content (e.g. {lfs[0]})")
        return out
    except (OSError, subprocess.SubprocessError):
        return []


# ---- the order ---------------------------------------------------------------
@dataclass
class Step:
    parts: list[str]
    because: list[str] = field(default_factory=list)
    joint: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _key(edge: dict) -> tuple[str, str, str]:
    return (str(edge.get("kind") or ""), str(edge.get("method") or "").upper(),
            str(edge.get("canonical") or ""))


def _label(edge: dict) -> str:
    k, m, c = _key(edge)
    return f"{m} {c}" if k == "http" else f"{k} {c}"


def union_edges(base_scan: dict, live_scan: dict) -> list[dict]:
    """Every live edge — marked `new` when the base scan has no seam of that key — plus each base
    edge whose seam no part produces any more (`removed`)."""
    base = [dict(e) for e in (base_scan or {}).get("edges") or []]
    base_keys = {_key(e) for e in base}
    live = [{**e, **({"new": True} if _key(e) not in base_keys else {})}
            for e in (live_scan or {}).get("edges") or []]
    produced_live = {_key(e) for e in live if e.get("producers")}
    out = list(live)
    for e in base:
        if e.get("producers") and _key(e) not in produced_live:
            out.append({**e, "removed": True})
    return out


def _sccs(nodes: list[str], succ: dict[str, set[str]]) -> list[list[str]]:
    """Tarjan's strongly connected components, iteratively."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on: set[str] = set()
    stack: list[str] = []
    out: list[list[str]] = []
    counter = 0
    for root in nodes:
        if root in index:
            continue
        work = [(root, iter(sorted(succ.get(root, ()), key=nodes.index)))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on.add(root)
        while work:
            v, it = work[-1]
            nxt = next(it, None)
            if nxt is not None:
                if nxt not in index:
                    index[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on.add(nxt)
                    work.append((nxt, iter(sorted(succ.get(nxt, ()), key=nodes.index))))
                elif nxt in on:
                    low[v] = min(low[v], index[nxt])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[v])
            if low[v] == index[v]:
                comp = []
                while True:
                    w = stack.pop()
                    on.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                out.append(sorted(comp, key=nodes.index))
    return out


def _link(succ, why, a: str, b: str, text: str) -> None:
    succ[a].add(b)
    why.setdefault((a, b), [])
    if text not in why[(a, b)]:
        why[(a, b)].append(text)


def order_parts(span: dict, edges: list[dict], part_order: list[str]) -> tuple[list[Step], bool]:
    """The steps a change lands in, and whether any seam evidence ordered them."""
    changed = [p for p in part_order if span.get(p) is not None and getattr(span[p], "files", None)]
    if not changed:
        return [], False
    touched = {(p, f) for p in changed for f in span[p].files}
    succ: dict[str, set[str]] = {p: set() for p in changed}
    why: dict[tuple[str, str], list[str]] = {}
    # Three strengths. A seam the change ADDS orders its producer first; one it REMOVES orders the
    # consumer that stops using it first, unless an added seam orders the pair the other way (a
    # rename: the states then show the two must go together, or the new seam be added first). A
    # seam that exists before and after, in a file the change touched, orders producer first only
    # where neither of those says otherwise — a file touched for another reason is weak evidence.
    added: list[tuple[str, str, str]] = []
    removed: list[tuple[str, str, str]] = []
    weak: list[tuple[str, str, str]] = []
    for e in edges:
        prods = [s for s in e.get("producers") or []]
        cons = [s for s in e.get("consumers") or []]
        if not any((s.get("part"), s.get("file")) in touched for s in [*prods, *cons]):
            continue
        p_parts = sorted({str(s.get("part")) for s in prods if s.get("part") in changed},
                         key=part_order.index)
        c_parts = sorted({str(s.get("part")) for s in cons if s.get("part") in changed},
                         key=part_order.index)
        for p in p_parts:
            for c in c_parts:
                if p == c:
                    continue
                if e.get("removed"):
                    removed.append((c, p, f"{c} stops using {_label(e)}, which {p} removes"))
                elif e.get("new"):
                    added.append((p, c, f"{p} produces {_label(e)}, which {c} consumes"))
                else:
                    weak.append((p, c, f"{p} produces {_label(e)}, which {c} consumes"))
    for a, b, text in added:
        _link(succ, why, a, b, text)
    for a, b, text in removed:
        if a not in succ.get(b, set()):
            _link(succ, why, a, b, text)
    for a, b, text in weak:
        if a not in succ.get(b, set()):
            _link(succ, why, a, b, text)
    evidence = any(succ.values())
    comps = _sccs(changed, succ)
    comp_of = {p: i for i, comp in enumerate(comps) for p in comp}
    indeg = {i: 0 for i in range(len(comps))}
    cedges: dict[int, set[int]] = {i: set() for i in range(len(comps))}
    for a, bs in succ.items():
        for b in bs:
            ca, cb = comp_of[a], comp_of[b]
            if ca != cb and cb not in cedges[ca]:
                cedges[ca].add(cb)
                indeg[cb] += 1
    rank = {i: min(part_order.index(p) for p in comps[i]) for i in range(len(comps))}
    ready = sorted((i for i in indeg if indeg[i] == 0), key=rank.get)
    steps: list[Step] = []
    while ready:
        i = ready.pop(0)
        comp = comps[i]
        because = [t for (a, b), ts in why.items() if b in comp for t in ts]
        if len(comp) > 1:
            because = [f"{' and '.join(comp)} each consume what the other changed",
                       *[t for (a, b), ts in why.items() if a in comp and b in comp for t in ts]]
        steps.append(Step(parts=list(comp), because=because, joint=len(comp) > 1))
        for j in sorted(cedges[i], key=rank.get):
            indeg[j] -= 1
            if indeg[j] == 0:
                ready.append(j)
        ready.sort(key=rank.get)
    return steps, evidence


# ---- checking every state -------------------------------------------------------
@dataclass
class StateResult:
    k: int
    parts_at_tip: list[str]
    verdict: str                        # "deployable" | "not_deployable" | "not_measured"
    failed: list[str] = field(default_factory=list)       # charged to this state
    output: str = ""
    ran: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)
    inherited: list[str] = field(default_factory=list)    # red at the base too: not charged
    reason: str = ""
    seam_tests: int = 0                 # seam tests that passed AND are proven to cross
    checks: int = 0                     # checks that ran
    uncounted: list[str] = field(default_factory=list)    # passed, but not proven to cross
    shared: list[str] = field(default_factory=list)       # the person's own containers, as they are
    notes: list[str] = field(default_factory=list)        # where a materialised tree differs
    counted: list[str] = field(default_factory=list)      # ids of the evidence that counted

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class OrderResult:
    steps: list[Step]
    states: list[StateResult]
    deploy_plan: list[list[str]]
    reasons: list[str]
    unproven: list[bool]
    evidence: bool
    change_broken: bool
    verdict: str

    def to_dict(self) -> dict:
        return {"steps": [s.to_dict() for s in self.steps],
                "states": [s.to_dict() for s in self.states],
                "deploy_plan": self.deploy_plan, "reasons": self.reasons,
                "unproven": self.unproven, "evidence": self.evidence,
                "change_broken": self.change_broken, "verdict": self.verdict}


def _shaped(text: str) -> str:
    from glyph.knowledge.gaps import mask_secrets
    from glyph.tools.captured import shape_tail
    return mask_secrets(shape_tail(text or "", limit=800, line_cap=300)[-800:])


def _producer_for(test, urls: dict[str, str], state_scan: dict, edges: list[dict]) -> str:
    """The part whose printed address the test is handed: the part producing the seam in THIS
    state, else the part that produced it in the base or live scan (so a renamed route is asked of
    the part that renamed it, and answers 404 rather than nothing). "" when none printed one."""
    from glyph.whole.seams import producers_of
    candidates = producers_of(test, state_scan)
    candidates += [p for p in producers_of(test, {"edges": edges}) if p not in candidates]
    return next((p for p in candidates if urls.get(p)), "")


async def to_completion(fn, *args):
    """Run blocking `fn` in a thread and never leave it behind: a cancel waits for the thread to
    finish (so a `finally` that removes its output cannot race it), then re-raises."""
    fut = asyncio.get_running_loop().run_in_executor(None, fn, *args)
    try:
        return await asyncio.shield(fut)
    except asyncio.CancelledError:
        try:
            await asyncio.shield(fut)
        except BaseException:                          # noqa: BLE001 - cancelled again: go
            pass
        raise


def _test_key(t, sha: str) -> str:
    """One seam test as written at one commit of its part: what "proven to cross" is keyed on."""
    return f"{t.part}/{t.file}@{sha}"


async def _run_state(k: int, at_tip: list[str], usable: list[tuple[str, str]], span: dict, *,
                     project_id: str, work_dir: str, smoke, run_command, facts, live: dict,
                     edges: list[dict], red0: set[str] | None, check_parts: list[str],
                     proven: dict[str, str]) -> tuple[StateResult, set[str]]:
    from glyph.agent.accept_runner import detect_project_checks_for
    from glyph.improve.integration_scan import scan
    from glyph.tools.captured import run_shell_captured
    from glyph.whole.ask import part_fingerprints, remembered_leave_out
    from glyph.whole.run import whole_system
    from glyph.whole.seams import load_seam_tests, run_one
    res = StateResult(k=k, parts_at_tip=list(at_tip), verdict="not_measured")
    state_dir = os.path.join(work_dir, f"state-{k}")
    await to_completion(shutil.rmtree, state_dir, True)      # fresh per state: services may write
    trees: dict[str, str] = {}
    shas: dict[str, str] = {}
    for p, root in usable:
        sp = span.get(p)
        sha = ""
        if sp is not None and sp.examined:
            sha = sp.tip if p in at_tip else sp.base
        elif sp is not None:
            sha = sp.tip
        if not sha:
            res.reason = f"{p} has no commit to start from ({getattr(sp, 'reason', '') or 'not examined'})"
            return res, set()
        dest = os.path.join(state_dir, p)
        why = await to_completion(materialize, root, sha, dest)
        if why:
            res.reason = f"{p} could not be materialised — {why}"
            return res, set()
        res.notes += [f"{p}: {n}" for n in await to_completion(tree_notes, root, sha, dest)]
        trees[p], shas[p] = dest, sha
    state_parts = [(p, trees[p]) for p, _r in usable]
    skip = {}
    for p, fp in part_fingerprints(state_parts).items():
        said = remembered_leave_out(facts, p, fp) if facts is not None else ""
        if said:
            skip[p] = said
    res.left_out = sorted(skip)
    at_tip_out = [p for p in at_tip if p in skip]
    if at_tip_out:
        # A step whose own changed part did not run proves nothing about that step.
        p = at_tip_out[0]
        res.reason = f"{p} is left out of test runs ({skip[p]}), so its tip never ran"
        return res, set()
    failed: set[str] = set()
    outputs: dict[str, str] = {}
    names: dict[str, str] = {}
    async with whole_system(project_id, state_parts, project_dir=work_dir, smoke=smoke,
                            run_command=run_command, gaps=None, live_roots=live,
                            skip_parts=skip) as run:
        down = {**run.down(), **run.blocked()}
        if down:
            p, rows = next(iter(down.items()))
            last = rows[0].reason if rows[0].state == "port-in-use" else (
                _last_line(rows[0].reason) or rows[0].state)
            others = [q for q in down if q != p]
            res.reason = (f"{p} would not start from its committed files alone — {last}"
                          if rows[0].state != "port-in-use" else f"{p} could not start — {last}")
            res.reason += f" (and {', '.join(others)})" if others else ""
            return res, set()
        for r in run.services:
            if r.state in ("shared", "not-started") and r.part in at_tip:
                res.reason = (f"{r.part}'s {r.name.split('/', 1)[-1]} runs in the person's own "
                              f"containers, which a test run does not switch to {r.part}'s tip")
                return res, set()
            if r.state == "shared":
                res.shared.append(r.part)
        res.shared = sorted(set(res.shared))
        tests, _problems = load_seam_tests(trees)
        state_scan = await to_completion(scan, trees) if tests else {"edges": []}
        urls = run.urls()
        passed: list[tuple[object, str, str, dict]] = []      # (test, id, producer, env)
        for t in tests:
            tid = f"seam {t.part}/{t.file}"
            names[tid] = f"'{t.name}'"
            producer = _producer_for(t, urls, state_scan, edges)
            env = {"GLYPH_PRODUCER_URL": urls.get(producer, ""), "GLYPH_URLS": json.dumps(urls)}
            ok, out = await run_one(t, env)
            res.ran.append(tid)
            if not ok:
                failed.add(tid)
                outputs[tid] = out
            else:
                passed.append((t, tid, producer, env))
        # A pass counts only for a test proven, in THIS run, to fail without its producer — the
        # rule `seams` applies. Proven once per test as written at its part's commit.
        todo: dict[str, list] = {}
        for t, tid, producer, env in passed:
            key = _test_key(t, shas.get(t.part, ""))
            if key in proven:
                continue
            if not producer:
                proven[key] = "no part printed an address for its seam"
                continue
            todo.setdefault(producer, []).append((t, key, env))
        for producer, items in todo.items():
            await run.stop_part(producer)
            for t, key, env in items:
                ok, _out = await run_one(t, env)
                proven[key] = "crosses" if not ok else f"passes with {producer} stopped"
            await run.restart_part(producer)
        for t, tid, _producer, _env in passed:
            verdict = proven.get(_test_key(t, shas.get(t.part, "")), "")
            if verdict == "crosses":
                res.counted.append(tid)
                res.seam_tests += 1
            else:
                res.uncounted.append(f"{names[tid]} ({verdict})")
        checks = [c for c in detect_project_checks_for({p: trees[p] for p in check_parts
                                                        if p in trees})
                  if c.get("type") == "command" and c.get("cmd")]
        for c in checks:
            cid = f"check {c.get('part')}: {c.get('name')}"
            names[cid] = f"{c.get('part')}'s {c.get('name')}"
            try:
                async with asyncio.timeout(CHECK_BOUND):
                    code, out = await run_shell_captured(c["cmd"], cwd=trees.get(c.get("part")))
            except asyncio.TimeoutError:
                code, out = None, f"did not finish within {CHECK_BOUND:g}s"
            res.ran.append(cid)
            res.checks += 1
            if code != 0:
                failed.add(cid)
                outputs[cid] = out
            else:
                res.counted.append(cid)
    charged = sorted(f for f in failed if red0 is None or f not in red0)
    res.inherited = [names.get(f, f) for f in sorted(failed) if red0 is not None and f in red0]
    res.failed = [names.get(f, f) for f in charged]
    if charged:
        res.verdict = "not_deployable"
        res.output = _shaped(outputs.get(charged[0], ""))
    elif not res.counted:
        from glyph.whole.seams import CONTRACT
        if res.inherited and not res.uncounted:
            res.reason = "every test that ran was already red at the base"
        elif res.uncounted:
            res.reason = ("no test that passed is proven to cross its seam — "
                          + "; ".join(res.uncounted) + f". {CONTRACT}")
        else:
            res.reason = "no test crosses any seam and no changed part has checks"
    else:
        res.verdict = "deployable"
    return res, failed


def _gap_subject(step_parts: list[str]) -> str:
    return "+".join(step_parts)


async def check_order(project_id: str, parts: list[tuple[str, str]], span: dict, steps: list[Step],
                      *, work_dir: str, smoke, run_command, gaps=None, facts=None,
                      edges: list[dict] | None = None, evidence: bool = True,
                      live_roots: dict[str, str] | None = None, deadline: float | None = None,
                      progress=None, notes: list[str] | None = None) -> OrderResult:
    usable = [(str(n), str(r)) for n, r in (parts or []) if str(r or "").strip()]
    live = dict(live_roots or dict(usable))
    edges = list(edges or [])
    states: list[StateResult] = []
    red0: set[str] | None = None
    proven: dict[str, str] = {}
    changed = [p for s in steps for p in s.parts]
    n = len(steps)
    for k in range(0, n + 1):
        at_tip = [p for s in steps[:k] for p in s.parts]
        if progress is not None:
            try:
                progress(f"state {k}/{n}: {', '.join(at_tip) if at_tip else 'the base'}")
            except Exception:
                pass
        left = None if deadline is None else deadline - time.monotonic()
        if left is not None and left <= 0:
            states.append(StateResult(k=k, parts_at_tip=at_tip, verdict="not_measured",
                                      reason="the check ran out of time before this state"))
            continue
        # The base runs the checks of EVERY part the change will touch, so an old red — or one the
        # materialised tree causes (no installed dependencies) — is inherited, never charged.
        kw = dict(project_id=project_id, work_dir=work_dir, smoke=smoke, run_command=run_command,
                  facts=facts, live=live, edges=edges, red0=red0,
                  check_parts=changed if k == 0 else at_tip, proven=proven)
        try:
            if left is None:
                st, failed = await _run_state(k, at_tip, usable, span, **kw)
            else:
                async with asyncio.timeout(left):
                    st, failed = await _run_state(k, at_tip, usable, span, **kw)
        except asyncio.TimeoutError:
            st, failed = StateResult(k=k, parts_at_tip=at_tip, verdict="not_measured",
                                     reason="the check ran out of time in this state"), set()
        if k == 0:
            red0 = failed if st.ran else set()
        states.append(st)
        if gaps is not None and k > 0:
            subject = _gap_subject(steps[k - 1].parts)
            if st.verdict == "not_measured":
                gaps.record("state_not_measured", subject=subject, evidence=st.reason,
                            source="whole_system")
            else:
                gaps.resolve("state_not_measured", subject=subject, source="whole_system")
    return _conclude(steps, states, evidence, notes=notes)


def _and(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _conclude(steps: list[Step], states: list[StateResult], evidence: bool,
              notes: list[str] | None = None) -> OrderResult:
    n = len(steps)
    plan: list[list[str]] = []
    reasons: list[str] = []
    unproven: list[bool] = []
    cur: list[int] = []
    first_bad: StateResult | None = None
    after_gap = False
    for k in range(1, n + 1):
        cur.append(k - 1)
        st = states[k]
        if st.verdict == "not_deployable":
            first_bad = first_bad or st
            continue
        group = [p for i in cur for p in steps[i].parts]
        if st.verdict == "deployable":
            reasons.append(_joined_reason(steps, cur, first_bad) if len(cur) > 1 else "")
            unproven.append(after_gap)
            after_gap = False
        else:
            before = (f" (before that, with {_and(first_bad.parts_at_tip)} at the tip, "
                      f"{_why_failed(first_bad)})") if first_bad is not None else ""
            reasons.append(f"not measured — {st.reason}{before}")
            unproven.append(True)
            if len(unproven) > 1:
                unproven[-2] = True        # the group before a gap is unproven too
            after_gap = True
        plan.append(group)
        cur, first_bad = [], None
    change_broken = bool(cur) and states[n].verdict == "not_deployable"
    if cur:
        plan.append([p for i in cur for p in steps[i].parts])
        reasons.append("the change itself does not work")
        unproven.append(True)
    verdict = _verdict(steps, states, plan, reasons, unproven, evidence, change_broken,
                       notes=notes or [])
    return OrderResult(steps=steps, states=states, deploy_plan=plan, reasons=reasons,
                       unproven=unproven, evidence=evidence, change_broken=change_broken,
                       verdict=verdict)


def _why_failed(st: StateResult) -> str:
    name = st.failed[0] if st.failed else "a test"
    last = _last_line(st.output)
    return f"{name} fails" + (f" ({last})" if last else "")


def _joined_reason(steps: list[Step], cur: list[int], bad: StateResult | None) -> str:
    first = steps[cur[0]].parts
    later = [p for i in cur[1:] for p in steps[i].parts]
    group = [*first, *later]
    lead = f"with {_and(first)} alone, {_why_failed(bad)}" if bad is not None else ""
    return (f"{lead} — {_and(group)} must deploy together, or add first: keep the old seam until "
            f"{_and(later)} {'has' if len(later) == 1 else 'have'} moved").lstrip(" —")


def _counts(states: list[StateResult]) -> str:
    """Distinct evidence that counted across every step's state, not only the last."""
    ids = {c for st in states[1:] for c in st.counted}
    seams = len([i for i in ids if i.startswith("seam ")])
    checks = len([i for i in ids if i.startswith("check ")])
    return (f"{seams} seam test{'s' if seams != 1 else ''} proven to cross, "
            f"{checks} check{'s' if checks != 1 else ''}")


def _verdict(steps, states, plan, reasons, unproven, evidence, change_broken, *,
             notes: list[str]) -> str:
    if not steps:
        return "Nothing to order: no part has changed against its line."
    tail = "" if evidence else (" The order rests on no seam evidence: no seam links the changed "
                                "parts, so the steps follow the project's part order.")
    inherited = sorted({i for st in states[1:] for i in st.inherited})
    if inherited:
        tail += f" Already failing at the base, not charged to any step: {', '.join(inherited)}."
    shared = sorted({p for st in states for p in st.shared})
    if shared:
        tail += (f" {_and(shared)} ran as the person's own container{'s' if len(shared) > 1 else ''}"
                 " in every state — not switched between base and tip.")
    tree_notes_ = sorted({nt for st in states for nt in st.notes})
    for nt in [*notes, *tree_notes_]:
        tail += f" {nt.rstrip('.')}."
    if change_broken:
        return f"The change itself does not work: with every changed part at its tip, " \
               f"{_why_failed(states[-1])}." + tail
    unmeasured = [st for st in states[1:] if st.verdict == "not_measured"]
    if unmeasured:
        st = unmeasured[0]
        return (f"Step {st.k} could not be measured: {st.reason}. The order "
                f"{' then '.join(_and(g) for g in plan)} is unproven around it.") + tail
    counts = _counts(states)
    joint = [(g, r) for g, r in zip(plan, reasons) if len(g) > 1 and r]
    if not joint:
        order = ", then ".join(_and(g) for g in plan)
        return f"Deploy {order}: each step keeps the system working ({counts})." + tail
    bits = []
    for g, r in joint:
        lead, _, rest = r.partition(" — ")
        bits.append(f"{_and(g)} must deploy together — {lead}." if lead and rest else
                    f"{_and(g)} must deploy together.")
    order = ", then ".join(_and(g) + (" together" if len(g) > 1 else "") for g in plan)
    later = [r.split("keep the old seam until ", 1)[1] for _g, r in joint
             if "keep the old seam until " in r]
    add_first = f" Or add first: keep the old seam until {later[0]}." if later else ""
    return f"Deploy {order} ({counts}). " + " ".join(bits) + add_first + tail


# ---- the record -------------------------------------------------------------
def record_path(project_dir: str) -> str:
    return os.path.join(project_dir, "whole", "order.json")


def write_record(project_dir: str, *, line: str, span: dict, result: OrderResult) -> dict:
    record = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "line": line,
              "span": {p: {"base": s.base, "tip": s.tip} for p, s in span.items()},
              **result.to_dict()}
    path = Path(record_path(project_dir))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return record


def read_record(project_dir: str) -> dict | None:
    try:
        data = json.loads(Path(record_path(project_dir)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def order_status(record: dict, span_now: dict) -> str:
    """"fresh" while every part's base and tip are what the record checked, else "stale"."""
    then = record.get("span") or {}
    if set(then) != set(span_now):
        return "stale"
    for p, s in span_now.items():
        old = then.get(p) or {}
        if old.get("base") != s.base or old.get("tip") != s.tip:
            return "stale"
    return "fresh"
