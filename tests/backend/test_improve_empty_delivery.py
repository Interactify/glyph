"""A fix that changed nothing cannot be a delivery.

Live case: a run produced no output at all for 50 minutes and committed nothing, and the proposal
still came out `delivered` with reason "accepted". Pressing "Open PR" then failed, because there were
no commits between main and the fix branch — there was nothing to publish.

Three things had to line up, and did. The run changed nothing. Its `base_ref` had been lost to a
concurrent write, so the gate silently diffed against `HEAD~1` — a guess. And every scope check in
the gate reads `all(...) if changed else True`, so an EMPTY changeset satisfies all of them: nothing
was out of scope because nothing happened.

Two rules follow: an empty diff is never an acceptance, and a gate with no baseline to diff against
says so instead of guessing."""
import json

import pytest

import glyph.improve.execute as ex
from glyph.improve.execute import evaluate_fix
from glyph.knowledge.improve import Proposal, ProposalStore


@pytest.fixture(autouse=True)
def _green(monkeypatch):
    async def ok(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(ex, "_run_test_suite", ok)
    monkeypatch.setattr(ex, "_run_build_suite", ok)


def _rc(changed):
    async def rc(argv, cwd):
        if argv[0] == "pnpm":
            return json.dumps({"advisories": {}})          # the finding is gone
        if argv[0] == "ruff":
            return "[]"
        if argv[:2] == ["git", "diff"]:
            return "".join(c + "\n" for c in changed) if "--name-only" in argv else " x | 1 +\n"
        return ""
    return rc


_DEP = {"id": "d1", "category": "dependencies", "area": "", "title": "t", "rationale": "r",
        "planned_change": "c", "tier": "verifiable",
        "source": {"tool": "pnpm-audit", "rule_id": "tar-fs", "file": "",
                   "baseline_findings": ["tar-fs"]}}


async def test_an_empty_diff_is_not_an_acceptance(tmp_path):
    (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
    res = await evaluate_fix(str(tmp_path), _DEP, run_command=_rc([]), base_ref="base")
    assert res["checks"]["changed_something"] is False
    assert res["passed"] is False


async def test_a_real_change_still_passes(tmp_path):
    (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
    res = await evaluate_fix(str(tmp_path), _DEP,
                             run_command=_rc(["package.json", "pnpm-lock.yaml"]), base_ref="base")
    assert res["checks"]["changed_something"] is True
    assert res["passed"] is True


async def test_a_change_under_docs_atlas_counts_as_a_change(tmp_path):
    """`docs/atlas` was dropped from `changed` while Glyph generated it, so a diff of only those
    files read as "changed nothing". Nothing generates it now, and `dev_env.changed_paths` — the
    component gate reading the same tree — counts it, so this must not disagree."""
    (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
    res = await evaluate_fix(str(tmp_path), _DEP,
                             run_command=_rc(["docs/atlas/manifest.json"]), base_ref="base")
    assert res["checks"]["changed_something"] is True


async def test_it_applies_to_a_subjective_delivery_too(tmp_path):
    subj = {"id": "s1", "category": "improvement", "area": "src", "tier": "subjective",
            "title": "t", "rationale": "r", "planned_change": "c", "source": {}}
    res = await evaluate_fix(str(tmp_path), subj, run_command=_rc([]), base_ref="base")
    assert res["passed"] is False


async def test_it_applies_to_an_initiative_build(tmp_path):
    init = {"id": "i1", "category": "initiative", "area": "", "tier": "verifiable",
            "title": "t", "rationale": "r", "planned_change": "c", "source": {}}
    res = await evaluate_fix(str(tmp_path), init, run_command=_rc([]), base_ref="base",
                             floor_only=True)
    assert res["passed"] is False


# --- no baseline to diff against → say so, don't guess ---------------------------------------------

async def test_finalize_refuses_when_the_baseline_was_lost(tmp_path, monkeypatch):
    """`base_ref` used to fall back to "HEAD~1", which is a guess about which commit the fix started
    from — and a wrong guess produces a diff that is too big, too small, or empty."""
    import glyph.improve.finalize as f
    from glyph.improve.finalize import finalize_fix
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="dependencies", area="", title="t", rationale="r", planned_change="c",
        tier="verifiable", source={"tool": "pnpm-audit", "rule_id": "x", "orig_branch": "main"},
        est_risk="high", status="in_progress")])
    monkeypatch.setattr(f, "project_dir", lambda pid: str(pdir))

    gated = {"ran": False}

    async def should_not_run(*a, **kw):
        gated["ran"] = True
        return {"passed": True, "reason": "", "checks": {}, "diff_stat": ""}
    monkeypatch.setattr(f, "evaluate_fix", should_not_run)

    async def rc(argv, cwd):
        return ""

    class DB:
        async def get_session_proposal(self, sid):
            return "p1"

        async def get_session(self, sid):
            return {"id": sid, "project_id": "p1"}

        async def get_project(self, pid):
            return {"id": pid, "preview_url": ""}

        async def get_messages(self, sid):
            return []
    res = await finalize_fix(DB(), "s1", str(tmp_path / "code"), run_command=rc)
    assert res["passed"] is False
    assert gated["ran"] is False                       # never judged on a guessed baseline
    p = ProposalStore(str(pdir)).load()[0]
    assert p.status == "needs_manual"
    assert "baseline" in (p.source.get("manual_reason") or "").lower()
