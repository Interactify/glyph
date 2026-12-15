"""A build that was ALREADY red before the fix cannot judge the fix.

Observed on a live repo: `next build` failed on a missing `unified` type declaration that had nothing
to do with the dependency bump under test. The gate reported `gate failed: build`, the agent correctly
answered "pre-existing, unrelated to my change" — and the loop rejected and retried it anyway. So the
gate measures the build on the untouched tree at dispatch and refuses to blame the fix for inherited
breakage, while still gating normally on a build the fix actually broke."""
import json

import pytest

import glyph.improve.execute as ex
from glyph.improve.execute import evaluate_fix, gate_summary

_PROP = {"id": "p1", "category": "bugfix", "area": "pkg/a.py", "title": "[F401] unused import",
         "rationale": "r", "planned_change": "c", "tier": "verifiable",
         "source": {"tool": "ruff", "rule_id": "F401", "file": "pkg/a.py", "line": 1,
                    "severity": "low"},
         "est_risk": "low", "status": "in_progress"}


def _prop(baseline):
    p = json.loads(json.dumps(_PROP))
    if baseline is not None:
        p["source"]["baseline_build"] = baseline
    return p


def _clean_repo(tmp_path):
    (tmp_path / "pyproject.toml").write_text("")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("def a(): return 1\n")

    async def run_command(argv, cwd):
        if argv[0] == "ruff":
            return "[]"                                   # the finding is gone
        if argv[:2] == ["git", "diff"]:
            return "pkg/a.py\n" if "--name-only" in argv else " pkg/a.py | 2 +-\n"
        return ""
    return run_command


@pytest.fixture
def green_suite(monkeypatch):
    async def ok(wd):
        return {"passed": True, "output": "5 passed"}
    monkeypatch.setattr(ex, "_run_test_suite", ok)


@pytest.fixture
def red_build(monkeypatch):
    async def bad(wd):
        return {"passed": False, "output": "[npm build] Cannot find module 'unified'"}
    monkeypatch.setattr(ex, "_run_build_suite", bad)


async def test_inherited_build_failure_does_not_gate(tmp_path, green_suite, red_build):
    res = await evaluate_fix(str(tmp_path), _prop({"passed": False, "output": "same error"}),
                             run_command=_clean_repo(tmp_path), base_ref="base")
    assert res["passed"] is True                          # everything the fix IS responsible for is green
    assert "build" not in res["checks"]                   # not counted for or against the fix
    assert res["build_baseline_red"] is True              # but surfaced, never silently swallowed


async def test_build_the_fix_broke_still_gates(tmp_path, green_suite, red_build):
    res = await evaluate_fix(str(tmp_path), _prop({"passed": True}),
                             run_command=_clean_repo(tmp_path), base_ref="base")
    assert res["passed"] is False
    assert res["checks"]["build"] is False
    assert "build" in res["failures"]                     # the output is fed back to self-repair
    assert res.get("build_baseline_red") is not True


async def test_no_baseline_recorded_keeps_the_old_conservative_gate(tmp_path, green_suite, red_build):
    """An older proposal dispatched before baselines existed has no measurement — assume the fix is
    responsible rather than waving a real breakage through."""
    res = await evaluate_fix(str(tmp_path), _prop(None),
                             run_command=_clean_repo(tmp_path), base_ref="base")
    assert res["passed"] is False and res["checks"]["build"] is False


async def test_a_fix_that_repairs_a_red_baseline_is_still_gated_on_the_green_build(tmp_path, green_suite):
    res = await evaluate_fix(str(tmp_path), _prop({"passed": False, "output": "was red"}),
                             run_command=_clean_repo(tmp_path), base_ref="base")
    assert res["passed"] is True
    assert res["checks"]["build"] is True                 # it builds now → the layer counts again
    assert res.get("build_baseline_red") is not True


async def test_gate_summary_persists_the_inherited_build_flag(tmp_path, green_suite, red_build):
    res = await evaluate_fix(str(tmp_path), _prop({"passed": False, "output": "same error"}),
                             run_command=_clean_repo(tmp_path), base_ref="base")
    assert gate_summary(res)["build_baseline_red"] is True


# --- the measurement itself: taken at dispatch, on the tree before the fix touches it -------------

class _Engine:
    def __init__(self):
        self.repo_locks = __import__("glyph.agent.locks", fromlist=["x"]).RepoLocks()
        self.enqueued = []

    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append(session_id)


class _DB:
    def __init__(self, root):
        self._root = root

    async def list_parts(self, project_id):

        return []          # these doubles model a single-repository project


    async def get_project(self, pid):
        return {"id": pid, "root_dir": self._root}

    async def list_sessions(self, pid):
        return []

    async def create_session(self, *a, **kw):
        pass

    async def set_session_working_dir(self, *a, **kw):
        pass


def _git(branch="main"):
    state = {"branch": branch}

    async def rc(argv, cwd):
        a = argv[1:]
        if a[:1] == ["checkout"]:
            state["branch"] = a[1]
            return ""
        if a[:2] == ["rev-parse", "--abbrev-ref"]:
            return state["branch"] + "\n"
        return ""
    return rc


async def _dispatch(tmp_path, monkeypatch, build_result):
    from glyph.knowledge.improve import Proposal, ProposalStore
    import glyph.improve.dispatch as d

    root = tmp_path / "repo"; root.mkdir()
    (root / "package.json").write_text('{"scripts": {"build": "next build"}}')
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="t", rationale="r", planned_change="c",
        tier="verifiable", source={"tool": "ruff", "rule_id": "F401", "file": "a.py"},
        est_risk="low", status="proposed")])
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))

    seen = {}
    async def fake_baseline(wd):
        seen["cwd"] = wd
        return build_result
    monkeypatch.setattr(d, "baseline_build_state", fake_baseline)

    res = await d.dispatch_fix_run(_DB(str(root)), _Engine(), "p1", "p1", run_command=_git())
    assert res["ok"] is True
    return ProposalStore(str(pdir)).load()[0], seen, str(root)


async def test_dispatch_records_a_red_baseline_on_the_proposal(tmp_path, monkeypatch):
    p, seen, root = await _dispatch(tmp_path, monkeypatch,
                                    {"passed": False, "output": "Cannot find module 'unified'"})
    assert p.source["baseline_build"]["passed"] is False
    assert "unified" in p.source["baseline_build"]["output"]
    assert seen["cwd"] == root                            # measured in the project tree, at base_ref


async def test_dispatch_records_a_green_baseline(tmp_path, monkeypatch):
    p, _, _ = await _dispatch(tmp_path, monkeypatch, {"passed": True, "output": "ok"})
    assert p.source["baseline_build"]["passed"] is True
