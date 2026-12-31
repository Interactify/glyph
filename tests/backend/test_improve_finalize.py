import asyncio

import pytest

from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.improve.finalize import finalize_fix


class FakeDB:
    def __init__(self, pid, prop_id):
        self._pid = pid
        self._prop = prop_id

    async def get_session(self, sid):
        return {"id": sid, "project_id": self._pid}

    async def get_session_proposal(self, sid):
        return self._prop

    async def get_project(self, pid):
        return {"id": pid, "preview_url": ""}     # no preview URL → gate runs without a boot smoke


def _seed(pdir):
    ProposalStore(pdir).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="t", rationale="r",
        planned_change="c", tier="verifiable",
        source={"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1, "severity": "low",
                "base_ref": "abc123"},
        est_risk="low", status="in_progress")])


@pytest.mark.asyncio
async def test_finalize_marks_delivered_when_gate_passes(tmp_path, monkeypatch):
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    async def fake_eval(wd, prop, **kw):
        return {"passed": True, "reason": "accepted", "checks": {}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", fake_eval)

    res = await finalize_fix(FakeDB("p1", "p1"), "s1", str(tmp_path / "code"), run_command=None)
    assert res["passed"] is True
    assert ProposalStore(str(pdir)).load()[0].status == "delivered"


@pytest.mark.asyncio
async def test_finalize_marks_failed_when_gate_fails(tmp_path, monkeypatch):
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    async def fake_eval(wd, prop, **kw):
        return {"passed": False, "reason": "gate failed: suite", "checks": {}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", fake_eval)

    res = await finalize_fix(FakeDB("p1", "p1"), "s1", str(tmp_path / "code"), run_command=None)
    assert res["passed"] is False
    assert ProposalStore(str(pdir)).load()[0].status == "failed"


@pytest.mark.asyncio
async def test_finalize_restores_original_branch(tmp_path, monkeypatch):
    pdir = tmp_path / "app"; pdir.mkdir()
    # seed a proposal carrying the captured baseline + original branch
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="t", rationale="r", planned_change="c",
        tier="verifiable",
        source={"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1, "severity": "low",
                "base_ref": "abc123", "orig_branch": "main"},
        est_risk="low", status="in_progress")])
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    seen = {}

    async def fake_eval(wd, prop, **kw):
        seen["base_ref"] = kw.get("base_ref")
        return {"passed": True, "reason": "accepted", "checks": {}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", fake_eval)

    calls = []

    async def rc(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "rev-parse"]:
            return "improve/fix-x\n"
        return ""
    res = await finalize_fix(FakeDB("p1", "p1"), "s1", str(tmp_path / "code"), run_command=rc)
    assert res["passed"] is True
    assert seen["base_ref"] == "abc123"                       # used the captured baseline, not HEAD~1
    assert ["git", "checkout", "main"] in calls               # restored the user's branch
    loaded = ProposalStore(str(pdir)).load()[0]
    assert loaded.status == "delivered"
    # DERIVED from the proposal id, not read off HEAD — the fake above returns "improve/fix-x" to
    # stand in for a tree some other dispatch has moved. See test_improve_queued_fixes.py.
    assert loaded.source.get("fix_branch") == "improve/fix-p1"  # recorded for diff/merge


@pytest.mark.asyncio
async def test_finalize_commits_leftover_before_restoring_a_dirty_tree(tmp_path, monkeypatch):
    # A fix session left an uncommitted lock file (e.g. `pnpm install` regenerated pnpm-lock.yaml).
    # finalize must commit that leftover onto the fix branch, then switch back — otherwise checkout fails
    # on the dirty tree, HEAD sticks on the fix branch, and the autopilot pauses on the next dispatch.
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="dependencies", area="", title="t", rationale="r", planned_change="c",
        tier="verifiable",
        source={"tool": "npm-audit", "rule_id": "brace-expansion", "file": "", "line": None,
                "severity": "high", "base_ref": "abc123", "orig_branch": "main"},
        est_risk="high", status="in_progress")])
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))
    async def fake_eval(wd, prop, **kw):
        return {"passed": True, "reason": "accepted", "checks": {}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", fake_eval)

    calls = []
    async def rc(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "rev-parse"]:
            return "improve/brace-expansion-fix\n"
        if argv[:2] == ["git", "status"]:
            return " M pnpm-lock.yaml\n"                  # dirty leftover
        return ""
    res = await finalize_fix(FakeDB("p1", "p1"), "s1", str(tmp_path / "code"), run_command=rc)
    assert res["passed"] is True
    assert ["git", "add", "-A"] in calls
    assert any("commit" in c for c in calls)
    assert ["git", "checkout", "main"] in calls
    assert calls.index(["git", "add", "-A"]) < calls.index(["git", "checkout", "main"])  # commit, THEN switch


@pytest.mark.asyncio
async def test_finalize_commits_a_leftover_under_docs_atlas_too(tmp_path, monkeypatch):
    """`docs/atlas/` was read past here while the atlas existed. Nothing generates it now, so a
    change sitting there is an ordinary dirty file: left uncommitted, `git checkout <orig>` fails
    on the dirty tree and HEAD sticks on the fix branch — the exact stuck state this step exists
    to prevent."""
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="dependencies", area="", title="t", rationale="r", planned_change="c",
        tier="verifiable",
        source={"tool": "npm-audit", "rule_id": "x", "file": "", "line": None, "severity": "high",
                "base_ref": "abc123", "orig_branch": "main"},
        est_risk="high", status="in_progress")])
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    async def fake_eval(wd, prop, **kw):
        return {"passed": True, "reason": "accepted", "checks": {}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", fake_eval)

    calls = []
    async def rc(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "rev-parse"]:
            return "improve/x-fix\n"
        if argv[:2] == ["git", "status"]:
            return " M docs/atlas/manifest.json\n"        # the ONLY leftover
        return ""

    res = await finalize_fix(FakeDB("p1", "p1"), "s1", str(tmp_path / "code"), run_command=rc)
    assert res["passed"] is True
    assert ["git", "add", "-A"] in calls, "an atlas-only leftover was left in the tree"
    assert calls.index(["git", "add", "-A"]) < calls.index(["git", "checkout", "main"])


@pytest.mark.asyncio
async def test_finalize_persists_why_on_terminal_failure(tmp_path, monkeypatch):
    # A gate-failed proposal with no engine → terminal 'failed'. The WHY must be persisted (last_gate)
    # so the UI can show the reason + failing checks and the user can Retry / take over.
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    async def fail_eval(wd, prop, **kw):
        return {"passed": False, "reason": "gate failed: build", "checks": {"suite": True, "build": False},
                "failures": {"build": "tsc error TS2322 in a.py"}, "diff_stat": "a.py | 3 +-"}
    monkeypatch.setattr(f, "evaluate_fix", fail_eval)

    res = await finalize_fix(FakeDB("p1", "p1"), "s1", str(tmp_path / "code"), run_command=None)  # no engine
    assert res["passed"] is False
    p = ProposalStore(str(pdir)).load()[0]
    assert p.status == "failed"
    lg = p.source.get("last_gate")
    assert lg and lg["reason"] == "gate failed: build"
    assert lg["checks"] == {"suite": True, "build": False} and "tsc error TS2322" in lg["failures"]["build"]


@pytest.mark.asyncio
async def test_finalize_initiative_uses_floor_gate_and_marks_delivered(tmp_path, monkeypatch):
    # An initiative build that passes the FLOOR gate → delivered + its branch captured (the deliver
    # step then flips it to "review"). evaluate_fix must be called with floor_only=True.
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="i1", category="initiative", area="", title="Add a contact form", rationale="r",
        planned_change="c", tier="subjective",
        source={"base_ref": "abc", "orig_branch": "main", "initiative_branch": "initiative/i1"},
        est_risk="med", status="in_progress")])
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    seen = {}
    async def fake_eval(wd, prop, **kw):
        seen["floor_only"] = kw.get("floor_only")
        return {"passed": True, "reason": "built and boots", "checks": {"build": True}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", fake_eval)

    calls = []
    async def rc(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "rev-parse"]:
            return "initiative/i1\n"                            # we're on the built branch at finalize
        return ""
    res = await finalize_fix(FakeDB("p1", "i1"), "s1", str(tmp_path / "code"), run_command=rc)
    assert res["passed"] is True
    assert seen["floor_only"] is True                          # floor gate, not scoped-diff
    p = ProposalStore(str(pdir)).load()[0]
    assert p.status == "delivered" and p.source["initiative_branch"] == "initiative/i1"


@pytest.mark.asyncio
async def test_finalize_unresolvable_dependency_marks_needs_manual_without_self_repair(tmp_path, monkeypatch):
    # #3: a dependency vuln still present after the fix (finding_gone False) usually needs a major bump —
    # mark it needs_manual with a reason, DON'T burn a self-repair attempt, DON'T re-surface as rejected.
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="d1", category="dependencies", area="", title="[pnpm-audit] next: DoS", rationale="r",
        planned_change="c", tier="verifiable",
        source={"tool": "pnpm-audit", "rule_id": "next", "file": "package.json", "base_ref": "abc",
                "orig_branch": "main"}, est_risk="high", status="in_progress")])
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    dispatched = {"n": 0}
    async def fail_eval(wd, prop, **kw):
        # `changed_something` is always present in a real result (`_finish` writes it first), and
        # it is True here: this fix DID change the manifest and the advisory survived it. That is
        # the case the shortcut exists for.
        return {"passed": False, "reason": "gate failed: finding_gone",
                "checks": {"changed_something": True, "suite": True, "build": True,
                           "finding_gone": False, "no_new_findings": True},
                "failures": {}, "diff_stat": " package.json | 2 +-"}
    monkeypatch.setattr(f, "evaluate_fix", fail_eval)
    async def spy_dispatch(*a, **k):
        dispatched["n"] += 1
        return {"ok": True}
    monkeypatch.setattr("glyph.improve.dispatch.dispatch_fix_run", spy_dispatch)

    res = await finalize_fix(FakeDB("p1", "d1"), "s1", str(tmp_path / "code"),
                             run_command=_norc, engine=object(), max_attempts=2)
    assert res.get("needs_manual") is True
    assert dispatched["n"] == 0                            # no self-repair attempt was made
    p = ProposalStore(str(pdir)).load()[0]
    assert p.status == "needs_manual" and p.source.get("manual_reason")


@pytest.mark.asyncio
async def test_finalize_noop_when_no_proposal(tmp_path):
    res = await finalize_fix(FakeDB("p1", None), "s1", str(tmp_path), run_command=None)
    assert res is None


# ---- Phase 2: bounded self-repair -------------------------------------------

async def _norc(argv, cwd):
    return ""


def _seed_attempts(pdir, attempts):
    ProposalStore(pdir).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="t", rationale="r", planned_change="c",
        tier="verifiable",
        source={"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1, "severity": "low",
                "attempts": attempts, "orig_branch": "", "base_ref": "abc123"},
        est_risk="low", status="in_progress")])


@pytest.mark.asyncio
async def test_finalize_self_repairs_on_gate_failure(tmp_path, monkeypatch):
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))                                  # no attempts key → counts as attempt 1
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    async def fail_eval(wd, prop, **kw):
        return {"passed": False, "reason": "gate failed: build", "checks": {"build": False},
                "failures": {"build": "tsc error TS2322"}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", fail_eval)

    seen = {}
    async def fake_dispatch(db, engine, project_id, proposal_id, *, run_command, self_repair=False,
                            unattended=False):
        seen["args"] = (project_id, proposal_id)
        seen["self_repair"] = self_repair
        return {"ok": True, "session_id": "s2", "status": "in_progress"}
    monkeypatch.setattr("glyph.improve.dispatch.dispatch_fix_run", fake_dispatch)

    res = await finalize_fix(FakeDB("p1", "p1"), "s1", str(tmp_path / "code"),
                             run_command=_norc, engine=object(), max_attempts=2)
    assert res["self_repair"] is True and res["attempt"] == 2
    # the re-dispatch must say it is the loop retrying itself, or it would be handed a fresh attempt
    # budget and never converge
    assert seen["self_repair"] is True
    assert seen["args"] == ("p1", "p1")
    p = ProposalStore(str(pdir)).load()[0]
    assert p.status == "proposed" and p.source["attempts"] == 2      # re-opened for the retry
    assert "tsc error" in p.source["repair_feedback"]                # failure fed back to the model


@pytest.mark.asyncio
async def test_finalize_gives_up_after_max_attempts(tmp_path, monkeypatch):
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed_attempts(str(pdir), attempts=2)            # already at the cap
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    async def fail_eval(wd, prop, **kw):
        return {"passed": False, "reason": "gate failed: suite", "checks": {"suite": False},
                "failures": {"suite": "1 failed"}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", fail_eval)

    async def boom_dispatch(*a, **k):
        raise AssertionError("must not re-dispatch after the cap")
    monkeypatch.setattr("glyph.improve.dispatch.dispatch_fix_run", boom_dispatch)

    res = await finalize_fix(FakeDB("p1", "p1"), "s1", str(tmp_path / "code"),
                             run_command=_norc, engine=object(), max_attempts=2)
    assert res.get("self_repair") is not True
    p = ProposalStore(str(pdir)).load()[0]
    assert p.status == "failed" and "repair_feedback" not in p.source


@pytest.mark.asyncio
async def test_finalize_marks_failed_when_redispatch_refused(tmp_path, monkeypatch):
    pdir = tmp_path / "app"; pdir.mkdir()
    _seed(str(pdir))
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    async def fail_eval(wd, prop, **kw):
        return {"passed": False, "reason": "gate failed: build", "checks": {"build": False},
                "failures": {"build": "err"}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", fail_eval)

    async def refused(db, engine, project_id, proposal_id, *, run_command, self_repair=False,
                      unattended=False):
        return {"ok": False, "status": "dirty", "error": "working tree dirty"}
    monkeypatch.setattr("glyph.improve.dispatch.dispatch_fix_run", refused)

    res = await finalize_fix(FakeDB("p1", "p1"), "s1", str(tmp_path / "code"),
                             run_command=_norc, engine=object(), max_attempts=2)
    assert res["self_repair"] is False
    assert ProposalStore(str(pdir)).load()[0].status == "failed"


# ---------------------------------------------------------------------------
# "It likely needs a major version upgrade" is an explanation. It has to be true.
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_dependency_fix_that_changed_nothing_is_not_blamed_on_a_major_upgrade(tmp_path,
                                                                                      monkeypatch):
    """`finding_gone` is false for free when nothing changed — a run the user stopped, or one that
    produced no commit. Seen on a real board: a paused shift left the item advising a major upgrade
    by hand, which is a confident explanation of something that never happened. It belongs on the
    ordinary gate-failure path, where self-repair retries it with the reason fed back."""
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="d1", category="dependencies", area="", title="[npm-audit] @nivo/bar", rationale="r",
        planned_change="c", tier="verifiable",
        source={"tool": "npm-audit", "rule_id": "@nivo/bar", "file": "", "base_ref": "abc",
                "orig_branch": "main"}, est_risk="high", status="in_progress")])
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    async def stopped_eval(wd, prop, **kw):
        return {"passed": False, "reason": "gate failed: changed_something, finding_gone",
                "checks": {"changed_something": False, "suite": True, "build": True,
                           "finding_gone": False},
                "failures": {}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", stopped_eval)

    dispatched = {"n": 0}
    async def spy_dispatch(*a, **k):
        dispatched["n"] += 1
        return {"ok": True}
    monkeypatch.setattr("glyph.improve.dispatch.dispatch_fix_run", spy_dispatch)

    res = await finalize_fix(FakeDB("p1", "d1"), "s1", str(tmp_path / "code"),
                             run_command=_norc, engine=object(), max_attempts=2)
    assert not res.get("needs_manual")
    assert dispatched["n"] == 1, "nothing-changed is retried, not handed to a human as a major bump"
    p = ProposalStore(str(pdir)).load()[0]
    assert "major version upgrade" not in (p.source.get("manual_reason") or "")


@pytest.mark.asyncio
async def test_a_fix_that_changed_a_sibling_repository_is_not_delivered(tmp_path, monkeypatch):
    """Its own gate can be entirely green — the gate looks only at the session's working directory
    and cannot see the damage. A fix for `api` that also committed inside `web` goes to a human
    with the repository named, because that is not something to retry blind."""
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="d1", category="dependencies", area="package.json", title="Pin @nivo/legends",
        rationale="r", planned_change="c", tier="verifiable",
        source={"tool": "npm-audit", "rule_id": "@nivo/legends", "file": "", "base_ref": "abc",
                "orig_branch": "main",
                "sibling_state": {"api": "aaa\n", "web": "bbb\n"}},
        est_risk="high", status="in_progress", part="api")])
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    async def green(wd, prop, **kw):
        return {"passed": True, "reason": "accepted",
                "checks": {"changed_something": True, "suite": True, "finding_gone": True},
                "failures": {}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", green)

    async def rc(argv, cwd):
        if argv[:2] == ["git", "rev-parse"]:
            return "ccc\n" if cwd.endswith("web") else "aaa\n"   # web moved
        return ""

    class _DB(FakeDB):
        async def list_parts(self, project_id):
            return [{"name": "api", "root_dir": "/x/api"}, {"name": "web", "root_dir": "/x/web"}]

    res = await finalize_fix(_DB("p1", "d1"), "s1", "/x/api", run_command=rc, engine=object(),
                             max_attempts=2)
    assert res["passed"] is False and res["touched_siblings"] == ["web"]
    p = ProposalStore(str(pdir)).load()[0]
    assert p.status == "needs_manual"
    assert "web" in p.source["manual_reason"]


@pytest.mark.asyncio
async def test_a_fix_that_stayed_in_its_own_repository_is_delivered(tmp_path, monkeypatch):
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="d1", category="dependencies", area="package.json", title="Pin @nivo/legends",
        rationale="r", planned_change="c", tier="verifiable",
        source={"tool": "npm-audit", "rule_id": "@nivo/legends", "file": "", "base_ref": "abc",
                "orig_branch": "main",
                "sibling_state": {"api": "aaa\n", "web": "bbb\n"}},
        est_risk="high", status="in_progress", part="api")])
    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    async def green(wd, prop, **kw):
        return {"passed": True, "reason": "accepted",
                "checks": {"changed_something": True, "suite": True, "finding_gone": True},
                "failures": {}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", green)

    async def rc(argv, cwd):
        if argv[:2] == ["git", "rev-parse"]:
            return "zzz\n" if cwd.endswith("api") else "bbb\n"   # only the fix's own repo moved
        return ""

    class _DB(FakeDB):
        async def list_parts(self, project_id):
            return [{"name": "api", "root_dir": "/x/api"}, {"name": "web", "root_dir": "/x/web"}]

    res = await finalize_fix(_DB("p1", "d1"), "s1", "/x/api", run_command=rc, engine=object(),
                             max_attempts=2)
    assert res["passed"] is True
    assert ProposalStore(str(pdir)).load()[0].status == "delivered"


@pytest.mark.asyncio
@pytest.mark.parametrize("dismissed_id", ["p1", "p2"])
@pytest.mark.parametrize("passed", [True, False])
async def test_finalize_preserves_dismissals_that_land_while_the_gate_runs(
        tmp_path, monkeypatch, dismissed_id, passed):
    """The gate snapshot must not write old statuses back over a user's decision."""
    pdir = tmp_path / "app"
    pdir.mkdir()
    store = ProposalStore(str(pdir))
    _seed(str(pdir))
    other = Proposal(
        id="p2", category="bugfix", area="b.py", title="other", rationale="r",
        planned_change="c", tier="verifiable", source={"base_ref": "def456"},
        est_risk="low", status="proposed")
    store.save([*store.load(), other])

    import glyph.improve.finalize as f
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_eval(wd, prop, **kw):
        started.set()
        await release.wait()
        return {"passed": passed, "reason": "accepted" if passed else "gate failed",
                "checks": {}, "diff_stat": ""}

    monkeypatch.setattr(f, "evaluate_fix", slow_eval)
    running = asyncio.create_task(finalize_fix(
        FakeDB("p1", "p1"), "s1", str(tmp_path / "code"), run_command=None))
    await started.wait()
    store.update(dismissed_id, status="dismissed", dismissed_reason="keep dismissed")
    release.set()
    await running

    loaded = {p.id: p for p in store.load()}
    assert loaded[dismissed_id].status == "dismissed"
    assert loaded[dismissed_id].dismissed_reason == "keep dismissed"
    other_id = "p2" if dismissed_id == "p1" else "p1"
    assert loaded[other_id].status == (
        "proposed" if dismissed_id == "p1" else ("delivered" if passed else "failed"))
