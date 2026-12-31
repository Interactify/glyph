"""A correct dependency fix could not pass the gate.

Live case: the tar-fs fix added a `pnpm.overrides` entry, ran `pnpm install`, proved the lockfile
moved 2.1.2 → 2.1.4, and wrote a regression test it verified RED on the old lockfile and GREEN on the
new — the strongest evidence this loop can produce. The gate rejected it on `no_new_findings` and
`scoped_diff`, and neither had anything to do with the fix:

* every dependency advisory carries `file == ""`, so "no NEW finding in the same file" matched all 15
  OTHER pre-existing advisories in the repo. Unpassable by construction in any project with more than
  one advisory.
* the dependency scope check allows manifest filenames only — while the Harden directive the run is
  given explicitly asks for a regression test. Following the instructions guaranteed rejection.
"""
import json

import pytest

import glyph.improve.execute as ex
from glyph.improve.execute import evaluate_fix
from glyph.agent.locks import RepoLocks


async def _passed():
    return {"passed": True, "output": ""}


def _dep_proposal():
    return {"category": "dependencies", "tier": "verifiable", "area": "package.json",
            "title": "bump lodash",
            "source": {"rule_id": "lodash", "file": "", "tool": "npm-audit"}}

_PROP = {"id": "d1", "category": "dependencies", "area": "", "title": "[pnpm-audit] tar-fs",
         "rationale": "r", "planned_change": "c", "tier": "verifiable",
         "source": {"tool": "pnpm-audit", "rule_id": "tar-fs", "file": "", "line": None,
                    "severity": "high"}}

#: What the repo's audit returns AFTER the fix: tar-fs gone, the other advisories still there.
_AFTER = json.dumps({"advisories": {
    str(i): {"module_name": name, "severity": "high", "title": name}
    for i, name in enumerate(["brace-expansion", "@eslint/plugin-kit", "glob", "next"])}})


def _prop(**source):
    p = json.loads(json.dumps(_PROP))
    p["source"].update(source)
    return p


def _run_command(changed):
    async def rc(argv, cwd):
        if argv[0] == "pnpm":
            return _AFTER
        if argv[:2] == ["git", "diff"]:
            return "".join(c + "\n" for c in changed) if "--name-only" in argv else " x | 1 +\n"
        return ""
    return rc


@pytest.fixture(autouse=True)
def _green(monkeypatch, tmp_path):
    (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")

    async def ok(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(ex, "_run_test_suite", ok)
    monkeypatch.setattr(ex, "_run_build_suite", ok)


_MANIFESTS = ["package.json", "pnpm-lock.yaml"]
_WITH_TEST = _MANIFESTS + ["tests/tar-fs-version.test.js"]


async def test_the_other_advisories_that_were_already_there_are_not_blamed_on_the_fix(tmp_path):
    baseline = ["brace-expansion", "@eslint/plugin-kit", "glob", "next", "tar-fs"]
    res = await evaluate_fix(str(tmp_path), _prop(baseline_findings=baseline),
                             run_command=_run_command(_MANIFESTS), base_ref="b")
    assert res["checks"]["no_new_findings"] is True
    assert res["passed"] is True


async def test_a_vulnerability_the_fix_actually_introduced_is_still_caught(tmp_path):
    """Bumping a package can pull in a new vulnerable one — that must still fail."""
    baseline = ["glob", "tar-fs"]                       # the others appeared only after the fix
    res = await evaluate_fix(str(tmp_path), _prop(baseline_findings=baseline),
                             run_command=_run_command(_MANIFESTS), base_ref="b")
    assert res["checks"]["no_new_findings"] is False
    assert res["passed"] is False


async def test_the_finding_itself_being_gone_is_still_the_oracle(tmp_path):
    still_there = json.dumps({"advisories": {"1": {"module_name": "tar-fs", "severity": "high",
                                                   "title": "t"}}})

    async def rc(argv, cwd):
        if argv[0] == "pnpm":
            return still_there
        if argv[:2] == ["git", "diff"]:
            return "package.json\n" if "--name-only" in argv else " x | 1 +\n"
        return ""
    res = await evaluate_fix(str(tmp_path), _prop(baseline_findings=["tar-fs"]),
                             run_command=rc, base_ref="b")
    assert res["checks"]["finding_gone"] is False and res["passed"] is False


async def test_without_a_baseline_the_check_is_dropped_rather_than_failed(tmp_path):
    """An older proposal recorded no baseline, so pre-existing and new cannot be told apart. Asserting
    either way would be a guess — so it is not gated, and its absence is visible."""
    res = await evaluate_fix(str(tmp_path), _prop(), run_command=_run_command(_MANIFESTS),
                             base_ref="b")
    assert "no_new_findings" not in res["checks"]
    assert res["passed"] is True


async def test_a_manifest_assertion_test_is_out_of_scope_for_a_dependency_fix(tmp_path):
    """The directive no longer asks for one. A dependency advisory has no behaviour to test, so the
    only "test" that can be written asserts a version number in the lockfile — a weaker, staler copy
    of the scanner that already gates this fix. A dependency fix touches manifests, nothing else.

    (This reverses an earlier allowance: the scope check used to admit test files because the Harden
    directive demanded a RED regression test, and obeying it otherwise guaranteed rejection. The
    directive was the half that was wrong.)"""
    res = await evaluate_fix(str(tmp_path), _prop(baseline_findings=["tar-fs"]),
                             run_command=_run_command(_WITH_TEST), base_ref="b")
    assert res["checks"]["scoped_diff"] is False


async def test_manifests_of_other_ecosystems_are_in_scope(tmp_path):
    """The manifest list is what makes the scope check work outside npm — a composer or bundler
    advisory fix must not be rejected for touching its own lockfile."""
    for manifests in (["composer.json", "composer.lock"], ["Gemfile", "Gemfile.lock"],
                      ["mix.exs", "mix.lock"]):
        res = await evaluate_fix(str(tmp_path), _prop(baseline_findings=["tar-fs"]),
                                 run_command=_run_command(manifests), base_ref="b")
        assert res["checks"]["scoped_diff"] is True, manifests


async def test_unrelated_source_files_are_still_out_of_scope(tmp_path):
    res = await evaluate_fix(str(tmp_path), _prop(baseline_findings=["tar-fs"]),
                             run_command=_run_command(_MANIFESTS + ["src/app/page.tsx"]),
                             base_ref="b")
    assert res["checks"]["scoped_diff"] is False


async def test_a_finding_with_a_real_file_keeps_the_old_same_file_rule(tmp_path):
    """Unchanged for lint/security findings, where "a new finding in this file" is meaningful."""
    ruff = json.dumps([{"code": "E501", "message": "long", "filename": str(tmp_path / "a.py"),
                        "location": {"row": 2}}])
    (tmp_path / "pyproject.toml").write_text("")
    (tmp_path / "a.py").write_text("x = 1\n")

    async def rc(argv, cwd):
        if argv[0] == "ruff":
            return ruff
        if argv[:2] == ["git", "diff"]:
            return "a.py\n" if "--name-only" in argv else " a.py | 1 +\n"
        return ""
    prop = {"category": "bugfix", "area": "a.py", "tier": "verifiable", "title": "t",
            "rationale": "r", "source": {"tool": "ruff", "rule_id": "F401", "file": "a.py"}}
    res = await evaluate_fix(str(tmp_path), prop, run_command=rc, base_ref="b")
    assert res["checks"]["no_new_findings"] is False     # E501 is new in the same file


# --- and the baseline has to be captured before the fix touches anything --------------------------

class _Engine:
    def __init__(self):
        import asyncio
        self.repo_locks = RepoLocks()
        self.enqueued = []

    async def enqueue(self, *a, **kw):
        self.enqueued.append(a)


class _DB:
    def __init__(self, root):
        self._root = root

    async def list_parts(self, project_id):

        return []          # these doubles model a single-repository project


    async def get_project(self, pid):
        return {"id": pid, "root_dir": self._root}

    async def list_sessions(self, pid):
        return []

    async def get_session(self, sid):
        return None

    async def create_session(self, *a, **kw):
        pass

    async def set_session_working_dir(self, *a, **kw):
        pass


async def _dispatch(tmp_path, monkeypatch, *, file=""):
    from glyph.knowledge.improve import Proposal, ProposalStore
    import glyph.improve.dispatch as d
    root = tmp_path / "repo"; root.mkdir()
    (root / "package.json").write_text('{"scripts": {"build": "b"}}')
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="dependencies", area="", title="t", rationale="r", planned_change="c",
        tier="verifiable", source={"tool": "pnpm-audit", "rule_id": "tar-fs", "file": file},
        est_risk="high", status="proposed")])
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))

    async def ok_build(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(d, "baseline_build_state", ok_build)

    seen = []

    async def fake_scan(wd, cats, rc, **kw):
        from glyph.knowledge.improve import Finding
        seen.append(cats)
        return [Finding(category="dependencies", tool="pnpm-audit", rule_id=n, file="", line=None,
                        message="m", severity="high") for n in ("tar-fs", "glob", "next")]
    monkeypatch.setattr(d, "run_scanners", fake_scan)

    state = {"branch": "main"}

    async def rc(argv, cwd):
        a = argv[1:]
        if a[:1] == ["checkout"]:
            state["branch"] = a[1]; return ""
        if a[:2] == ["rev-parse", "--abbrev-ref"]:
            return state["branch"] + "\n"
        return ""
    res = await d.dispatch_fix_run(_DB(str(root)), _Engine(), "p1", "p1", run_command=rc)
    assert res["ok"] is True, res
    return ProposalStore(str(pdir)).load()[0], seen


async def test_dispatch_records_what_was_already_vulnerable(tmp_path, monkeypatch):
    p, seen = await _dispatch(tmp_path, monkeypatch)
    assert p.source["baseline_findings"] == ["glob", "next", "tar-fs"]     # sorted, stable
    assert seen == [{"dependencies"}]


async def test_a_finding_with_a_file_needs_no_baseline_and_pays_for_no_scan(tmp_path, monkeypatch):
    """The same-file rule works for those, and a category re-scan is not free — npm audit hits the
    network, bandit walks the tree."""
    p, seen = await _dispatch(tmp_path, monkeypatch, file="a.py")
    assert "baseline_findings" not in p.source
    assert seen == []


# ---------------------------------------------------------------------------
# "The finding is gone" is only proof if something looked.
#
# Every scanner failure is swallowed into an empty list that reads exactly like a clean project.
# At SCAN time that is harmless — no findings, no proposals. At GATE time it certified a
# vulnerability nobody had touched, merged it onto the integration branch, and recorded an all-green
# gate as the evidence. Reproduced against the real repo: `npm audit` against an unreachable
# registry returns an error envelope, `parse_npm_audit` returns [], and the gate passed.
# ---------------------------------------------------------------------------

async def test_a_scanner_that_could_not_run_is_not_a_pass(tmp_path, monkeypatch):
    from glyph.improve.execute import evaluate_fix
    from glyph.improve.sources import ScanRun

    async def no_scanner(working_dir, categories, run_command, **kw):
        return ScanRun(findings=[], ran=set(),
                       failed={"dependencies": "`npm` could not run: [Errno 2] No such file"})
    monkeypatch.setattr("glyph.improve.sources.scan", no_scanner)
    monkeypatch.setattr("glyph.improve.execute._run_test_suite",
                        _ok := (lambda wd: _passed()))
    monkeypatch.setattr("glyph.improve.execute._run_build_suite", lambda wd: _passed())

    async def rc(argv, cwd):
        return "package-lock.json\n" if "--name-only" in argv else " package-lock.json | 2 +-\n"

    res = await evaluate_fix(str(tmp_path), _dep_proposal(), run_command=rc, base_ref="b")
    assert res["passed"] is False
    assert "npm" in res["reason"] and "could not verify" in res["reason"]
    assert res["checks"].get("finding_gone") is None      # not judged, not assumed


async def test_an_unreadable_npm_audit_fails_the_verification_gate(tmp_path, monkeypatch):
    """An audit error envelope is not an empty vulnerability list: the gate must refuse to judge."""
    (tmp_path / "pnpm-lock.yaml").unlink()       # the autouse fixture selects pnpm; this case is npm
    (tmp_path / "package.json").write_text("{}")
    monkeypatch.setattr("glyph.improve.execute._run_test_suite", lambda wd: _passed())
    monkeypatch.setattr("glyph.improve.execute._run_build_suite", lambda wd: _passed())

    async def rc(argv, cwd):
        if argv[0] == "npm":
            return json.dumps({"error": "registry unreachable"})
        if argv[:2] == ["git", "diff"]:
            return "package-lock.json\n" if "--name-only" in argv else " package-lock.json | 2 +-\n"
        return ""

    res = await evaluate_fix(str(tmp_path), _dep_proposal(), run_command=rc, base_ref="b")
    assert res["passed"] is False
    assert "finding_gone" not in res["checks"]
    assert "could not verify" in res["reason"]


async def test_a_scanner_that_ran_and_found_nothing_is_still_a_pass(tmp_path, monkeypatch):
    """The honest half: an audit that actually ran and reports the advisory gone IS the oracle."""
    from glyph.improve.execute import evaluate_fix
    from glyph.improve.sources import ScanRun

    async def clean(working_dir, categories, run_command, **kw):
        return ScanRun(findings=[], ran={"dependencies"}, failed={})
    monkeypatch.setattr("glyph.improve.sources.scan", clean)
    monkeypatch.setattr("glyph.improve.execute._run_test_suite", lambda wd: _passed())
    monkeypatch.setattr("glyph.improve.execute._run_build_suite", lambda wd: _passed())

    async def rc(argv, cwd):
        return "package-lock.json\n" if "--name-only" in argv else " package-lock.json | 2 +-\n"

    res = await evaluate_fix(str(tmp_path), _dep_proposal(), run_command=rc, base_ref="b")
    assert res["passed"] is True and res["checks"]["finding_gone"] is True


# ---------------------------------------------------------------------------
# `npm init` writes `"test": "echo \"Error: no test specified\" && exit 1"`, and two of the four
# repositories on the real board still carry it. `has_verification` sees a test script and lets the
# fix be dispatched; the suite then fails on a tree the fix never touched.
# ---------------------------------------------------------------------------

async def _red():
    return {"passed": False, "output": "Error: no test specified"}


async def test_a_suite_that_was_never_green_does_not_reject_the_fix(tmp_path, monkeypatch):
    from glyph.improve.execute import evaluate_fix
    from glyph.improve.sources import ScanRun

    async def clean(working_dir, categories, run_command, **kw):
        return ScanRun(findings=[], ran={"dependencies"}, failed={})
    monkeypatch.setattr("glyph.improve.sources.scan", clean)
    monkeypatch.setattr("glyph.improve.execute._run_test_suite", lambda wd: _red())
    monkeypatch.setattr("glyph.improve.execute._run_build_suite", lambda wd: _passed())

    async def rc(argv, cwd):
        return "package-lock.json\n" if "--name-only" in argv else " package-lock.json | 2 +-\n"

    p = _dep_proposal()
    p["source"]["baseline_suite"] = {"passed": False, "output": "Error: no test specified"}
    res = await evaluate_fix(str(tmp_path), p, run_command=rc, base_ref="b")
    assert res["passed"] is True
    assert res["inherited_suite_failure"] is True
    assert "suite" not in res["checks"]          # dropped from the gating set, not faked green


async def test_a_suite_the_fix_broke_still_rejects_it(tmp_path, monkeypatch):
    from glyph.improve.execute import evaluate_fix
    from glyph.improve.sources import ScanRun

    async def clean(working_dir, categories, run_command, **kw):
        return ScanRun(findings=[], ran={"dependencies"}, failed={})
    monkeypatch.setattr("glyph.improve.sources.scan", clean)
    monkeypatch.setattr("glyph.improve.execute._run_test_suite", lambda wd: _red())
    monkeypatch.setattr("glyph.improve.execute._run_build_suite", lambda wd: _passed())

    async def rc(argv, cwd):
        return "package-lock.json\n" if "--name-only" in argv else " package-lock.json | 2 +-\n"

    p = _dep_proposal()
    p["source"]["baseline_suite"] = {"passed": True, "output": ""}    # it WAS green before
    res = await evaluate_fix(str(tmp_path), p, run_command=rc, base_ref="b")
    assert res["passed"] is False and res["checks"]["suite"] is False


async def test_without_a_measurement_the_suite_still_gates(tmp_path, monkeypatch):
    """An older proposal carries no baseline. Conservative: judge it as before."""
    from glyph.improve.execute import evaluate_fix
    from glyph.improve.sources import ScanRun

    async def clean(working_dir, categories, run_command, **kw):
        return ScanRun(findings=[], ran={"dependencies"}, failed={})
    monkeypatch.setattr("glyph.improve.sources.scan", clean)
    monkeypatch.setattr("glyph.improve.execute._run_test_suite", lambda wd: _red())
    monkeypatch.setattr("glyph.improve.execute._run_build_suite", lambda wd: _passed())

    async def rc(argv, cwd):
        return "package-lock.json\n" if "--name-only" in argv else " package-lock.json | 2 +-\n"

    res = await evaluate_fix(str(tmp_path), _dep_proposal(), run_command=rc, base_ref="b")
    assert res["passed"] is False and res["checks"]["suite"] is False


# ---------------------------------------------------------------------------
# A gate that could judge nothing must say so rather than show green ticks.
# ---------------------------------------------------------------------------

async def _subjective_in_a_repo_with_nothing_runnable(tmp_path, monkeypatch, *, baseline_red=True):
    from glyph.improve.execute import evaluate_fix
    from glyph.improve.sources import ScanRun

    async def clean(working_dir, categories, run_command, **kw):
        return ScanRun(findings=[], ran={"ui"}, failed={})
    monkeypatch.setattr("glyph.improve.sources.scan", clean)
    monkeypatch.setattr("glyph.improve.execute._run_test_suite", lambda wd: _red())
    monkeypatch.setattr("glyph.improve.execute._run_build_suite", lambda wd: _no_build())
    # The repository as it really is: a placeholder `npm test` script and no build command.
    monkeypatch.setattr("glyph.improve.execute._test_checks", lambda wd: ["npm test"])
    monkeypatch.setattr("glyph.improve.execute._build_checks", lambda wd: [])

    async def rc(argv, cwd):
        return "src/a.ts\n" if "--name-only" in argv else " src/a.ts | 2 +-\n"

    p = {"category": "ui", "tier": "subjective", "area": "src", "part": "", "title": "t",
         "rationale": "r", "planned_change": "c",
         "source": {"baseline_suite": {"passed": not baseline_red, "output": ""}}}
    return await evaluate_fix(str(tmp_path), p, run_command=rc, base_ref="b")


async def _no_build():
    return {"passed": True, "output": ""}          # nothing to run is vacuously green


async def test_a_fix_nothing_could_check_is_not_presented_as_verified(tmp_path, monkeypatch):
    """`npm init`'s placeholder test script means the suite is dropped as inherited; there is no
    build and no boot smoke for that repository, and the counterfactual cannot run. The fix then
    passed on the SHAPE of its diff alone, and the board showed a row of green ticks as evidence."""
    res = await _subjective_in_a_repo_with_nothing_runnable(tmp_path, monkeypatch)
    assert res["passed"] is True                    # a human still reviews the branch
    assert res["judged_by"] == []
    assert "nothing could check this automatically" in res["unverified"]


async def test_a_fix_something_did_check_says_what(tmp_path, monkeypatch):
    res = await _subjective_in_a_repo_with_nothing_runnable(tmp_path, monkeypatch, baseline_red=False)
    assert "suite" in res["judged_by"]
    assert "unverified" not in res


async def test_a_scope_rejection_names_the_file_that_broke_it(tmp_path):
    """`gate_feedback` builds the self-repair prompt from `failures`, and scope was never in it — the
    retry was told "gate failed: scoped_diff" and nothing about which file. Now that a dependency fix
    is manifests-only, an unasked-for test file is the likely rejection, and a retry that cannot see
    the cause writes the same file again."""
    res = await evaluate_fix(str(tmp_path), _prop(baseline_findings=["tar-fs"]),
                             run_command=_run_command(_WITH_TEST), base_ref="b")
    assert res["checks"]["scoped_diff"] is False
    assert "tests/tar-fs-version.test.js" in res["failures"]["scoped_diff"]
    assert "package.json" not in res["failures"]["scoped_diff"]   # the in-scope files aren't blamed
