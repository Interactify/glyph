import json
import pytest

from glyph.improve.execute import build_fix_directive, evaluate_fix
import glyph.improve.execute as ex

_PROP = {"id": "p1", "category": "bugfix", "area": "pkg/a.py", "title": "[F401] unused import",
         "rationale": "os imported but unused", "planned_change": "remove unused import",
         "tier": "verifiable", "source": {"tool": "ruff", "rule_id": "F401", "file": "pkg/a.py",
         "line": 1, "severity": "low"}, "est_risk": "low", "status": "in_progress"}


def test_build_fix_directive_mentions_finding():
    d = build_fix_directive(_PROP)
    assert "F401" in d and "pkg/a.py" in d and "branch" in d.lower()


@pytest.mark.asyncio
async def test_evaluate_fix_passes_when_finding_gone_suite_green_and_scoped(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text("")   # so run_scanners actually invokes the ruff scanner
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("def a(): return 1\n")

    async def run_command(argv, cwd):
        if argv[0] == "ruff":
            return "[]"                       # finding gone
        if argv[:2] == ["git", "diff"]:
            stat = " pkg/a.py | 2 +-\n"       # only the finding's file
            if "--name-only" in argv:          # paths now come from --name-only
                return "".join(l.split("|")[0].strip() + "\n"
                               for l in stat.splitlines() if "|" in l)
            return stat
        return ""

    async def fake_suite(wd):
        return {"passed": True, "output": "5 passed"}
    monkeypatch.setattr(ex, "_run_test_suite", fake_suite)

    res = await evaluate_fix(str(tmp_path), _PROP, run_command=run_command, base_ref="HEAD~1")
    assert res["passed"] is True
    assert res["checks"] == {"changed_something": True, "suite": True, "build": True,
                             "finding_gone": True, "no_new_findings": True, "scoped_diff": True}


@pytest.mark.asyncio
async def test_evaluate_fix_fails_when_finding_still_present(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text("")   # so run_scanners actually invokes the ruff scanner
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("import os\n")

    async def run_command(argv, cwd):
        if argv[0] == "ruff":
            return json.dumps([{"code": "F401", "message": "m", "filename": str(tmp_path / "pkg" / "a.py"),
                                "location": {"row": 1, "column": 1}}])   # finding STILL there
        if argv[:2] == ["git", "diff"]:
            stat = " pkg/a.py | 2 +-\n"
            if "--name-only" in argv:          # paths now come from --name-only
                return "".join(l.split("|")[0].strip() + "\n"
                               for l in stat.splitlines() if "|" in l)
            return stat
        return ""

    async def fake_suite(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(ex, "_run_test_suite", fake_suite)

    res = await evaluate_fix(str(tmp_path), _PROP, run_command=run_command, base_ref="HEAD~1")
    assert res["passed"] is False and res["checks"]["finding_gone"] is False


_SUBJ = {"id": "s1", "category": "ux", "area": "pkg", "title": "add loading state", "rationale": "r",
         "planned_change": "c", "tier": "subjective", "source": {"area": "pkg"}, "est_risk": "med",
         "status": "in_progress"}


@pytest.mark.asyncio
async def test_evaluate_fix_subjective_passes_when_suite_green_and_within_area(tmp_path, monkeypatch):
    async def run_command(argv, cwd):
        if argv[:2] == ["git", "diff"]:
            stat = " pkg/a.py | 3 +-\n pkg/sub/b.py | 2 +-\n"          # all within area 'pkg'
            if "--name-only" in argv:          # paths now come from --name-only
                return "".join(l.split("|")[0].strip() + "\n"
                               for l in stat.splitlines() if "|" in l)
            return stat
        return ""

    async def fake_suite(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(ex, "_run_test_suite", fake_suite)

    res = await evaluate_fix(str(tmp_path), _SUBJ, run_command=run_command, base_ref="HEAD~1")
    assert res["passed"] is True
    # no finding-gone/no-new for subjective; `changed_something` gates every tier (an empty diff is
    # not a delivery — see test_improve_empty_delivery.py)
    assert res["checks"] == {"changed_something": True, "suite": True, "build": True,
                             "scoped_diff": True}


@pytest.mark.asyncio
async def test_evaluate_fix_subjective_fails_when_diff_escapes_area(tmp_path, monkeypatch):
    async def run_command(argv, cwd):
        if argv[:2] == ["git", "diff"]:
            stat = " pkg/a.py | 3 +-\n other/x.py | 9 +++++\n"         # escapes the area
            if "--name-only" in argv:          # paths now come from --name-only
                return "".join(l.split("|")[0].strip() + "\n"
                               for l in stat.splitlines() if "|" in l)
            return stat
        return ""

    async def fake_suite(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(ex, "_run_test_suite", fake_suite)

    res = await evaluate_fix(str(tmp_path), _SUBJ, run_command=run_command, base_ref="HEAD~1")
    assert res["passed"] is False and res["checks"]["scoped_diff"] is False


@pytest.mark.asyncio
async def test_build_fix_directive_subjective_mentions_area_and_improve_skill():
    d = build_fix_directive(_SUBJ)
    assert "pkg" in d and "Improve code skill" in d and "branch" in d.lower()


@pytest.mark.asyncio
async def test_evaluate_fix_improvement_scope_is_advisory(tmp_path, monkeypatch):
    # #2: an 'improvement' is inherently cross-cutting — a diff escaping the area must NOT fail the gate
    # (the human reviews it). scoped_diff is recorded as advisory but does not gate.
    improvement = {"category": "improvement", "tier": "subjective", "area": "src", "source": {"area": "src"}}

    async def run_command(argv, cwd):
        if argv[:2] == ["git", "diff"]:
            stat = " src/a.ts | 3 +-\n tailwind.config.js | 8 ++++\n"   # touches a shared root config
            if "--name-only" in argv:          # paths now come from --name-only
                return "".join(l.split("|")[0].strip() + "\n"
                               for l in stat.splitlines() if "|" in l)
            return stat
        return ""

    async def fake_suite(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(ex, "_run_test_suite", fake_suite)

    res = await evaluate_fix(str(tmp_path), improvement, run_command=run_command, base_ref="HEAD~1")
    assert res["passed"] is True                          # not rejected for touching a file outside src
    assert res.get("scoped_diff") is False                # but it IS recorded, so the reviewer sees it
    assert "scoped_diff" not in res["checks"]             # and it never entered the gating checks


@pytest.mark.asyncio
async def test_evaluate_fix_ux_still_gates_on_scope(tmp_path, monkeypatch):
    # the relaxation is improvement-only: ui/ux/design still get auto-rejected for sprawling
    ux = {"category": "ux", "tier": "subjective", "area": "src", "source": {"area": "src"}}

    async def run_command(argv, cwd):
        if argv[:2] == ["git", "diff"]:
            stat = " src/a.ts | 3 +-\n other/x.ts | 8 ++++\n"
            if "--name-only" in argv:          # paths now come from --name-only
                return "".join(l.split("|")[0].strip() + "\n"
                               for l in stat.splitlines() if "|" in l)
            return stat
        return ""

    async def fake_suite(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(ex, "_run_test_suite", fake_suite)

    res = await evaluate_fix(str(tmp_path), ux, run_command=run_command, base_ref="HEAD~1")
    assert res["passed"] is False and res["checks"]["scoped_diff"] is False


@pytest.mark.asyncio
async def test_evaluate_fix_floor_only_ignores_scope(tmp_path, monkeypatch):
    # An initiative is a feature spanning many files — floor_only must PASS on a broad diff (no
    # scoped-diff / finding-gone), as long as the suite + build are green.
    initiative = {"category": "initiative", "tier": "subjective", "area": "", "source": {}}

    async def run_command(argv, cwd):
        if argv[:2] == ["git", "diff"]:
            stat = " a.py | 3 +-\n b.py | 20 ++++\n c/d.tsx | 40 +++++\n"   # sprawls everywhere
            if "--name-only" in argv:          # paths now come from --name-only
                return "".join(l.split("|")[0].strip() + "\n"
                               for l in stat.splitlines() if "|" in l)
            return stat
        return ""

    async def fake_suite(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(ex, "_run_test_suite", fake_suite)

    res = await evaluate_fix(str(tmp_path), initiative, run_command=run_command, base_ref="HEAD~1",
                             floor_only=True)
    assert res["passed"] is True and "scoped_diff" not in res["checks"]   # no scope gate at all


@pytest.mark.asyncio
async def test_evaluate_fix_rejects_unrelated_file_change(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text("")

    async def run_command(argv, cwd):
        if argv[0] == "ruff":
            return "[]"                                   # finding gone
        if argv[:2] == ["git", "diff"]:
            stat = " pkg/a.py | 2 +-\n other/unrelated.py | 9 +++++++\n"   # sprawled beyond the target
            if "--name-only" in argv:          # paths now come from --name-only
                return "".join(l.split("|")[0].strip() + "\n"
                               for l in stat.splitlines() if "|" in l)
            return stat
        return ""

    async def fake_suite(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(ex, "_run_test_suite", fake_suite)

    res = await evaluate_fix(str(tmp_path), _PROP, run_command=run_command, base_ref="HEAD~1")
    assert res["passed"] is False and res["checks"]["scoped_diff"] is False


@pytest.mark.asyncio
async def test_evaluate_fix_dependency_scope_is_manifest_only(tmp_path, monkeypatch):
    (tmp_path / "package.json").write_text("{}")
    dep = {**_PROP, "category": "dependencies",
           "source": {"tool": "npm-audit", "rule_id": "lodash", "file": "", "line": None, "severity": "high"}}

    async def fake_suite(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(ex, "_run_test_suite", fake_suite)

    async def rc_manifest(argv, cwd):
        if argv[0] == "npm":
            return '{"vulnerabilities": {}}'               # valid clean audit after the fix
        if argv[:2] == ["git", "diff"]:
            stat = " package-lock.json | 4 +--\n"
            if "--name-only" in argv:          # paths now come from --name-only
                return "".join(l.split("|")[0].strip() + "\n"
                               for l in stat.splitlines() if "|" in l)
            return stat
        return ""
    ok = await evaluate_fix(str(tmp_path), dep, run_command=rc_manifest, base_ref="HEAD~1")
    assert ok["checks"]["scoped_diff"] is True

    async def rc_code(argv, cwd):
        if argv[0] == "npm":
            return '{"vulnerabilities": {}}'
        if argv[:2] == ["git", "diff"]:
            stat = " src/app.py | 20 ++++\n"              # touched code, not a manifest
            if "--name-only" in argv:          # paths now come from --name-only
                return "".join(l.split("|")[0].strip() + "\n"
                               for l in stat.splitlines() if "|" in l)
            return stat
        return ""
    bad = await evaluate_fix(str(tmp_path), dep, run_command=rc_code, base_ref="HEAD~1")
    assert bad["checks"]["scoped_diff"] is False


# ---- Phase 1: stronger gate (build/typecheck + boot smoke) ------------------

async def _diff_only(argv, cwd):
    if argv[:2] == ["git", "diff"]:
        stat = " pkg/a.py | 2 +-\n"     # scoped to the subjective area 'pkg'
        if "--name-only" in argv:          # paths now come from --name-only
            return "".join(l.split("|")[0].strip() + "\n"
                           for l in stat.splitlines() if "|" in l)
        return stat
    return ""


@pytest.mark.asyncio
async def test_build_failure_rejects_a_suite_green_fix(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "_run_test_suite", lambda wd: _ok())
    async def bad_build(wd):
        return {"passed": False, "output": "[tsc] error TS2322: Type 'x' is not assignable"}
    monkeypatch.setattr(ex, "_run_build_suite", bad_build)
    res = await evaluate_fix(str(tmp_path), _SUBJ, run_command=_diff_only, base_ref="HEAD~1")
    assert res["passed"] is False and res["checks"]["build"] is False
    assert "build" in res["failures"] and "TS2322" in res["failures"]["build"]   # tail fed to self-repair


@pytest.mark.asyncio
async def test_smoke_failure_rejects_a_suite_and_build_green_fix(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "_run_test_suite", lambda wd: _ok())
    monkeypatch.setattr(ex, "_run_build_suite", lambda wd: _ok())
    async def dead_smoke():
        return {"passed": False, "output": "GET http://localhost:5173 failed: ConnectError"}
    res = await evaluate_fix(str(tmp_path), _SUBJ, run_command=_diff_only, base_ref="HEAD~1", smoke=dead_smoke)
    assert res["passed"] is False and res["checks"]["smoke"] is False


@pytest.mark.asyncio
async def test_smoke_is_skipped_when_not_provided(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "_run_test_suite", lambda wd: _ok())
    monkeypatch.setattr(ex, "_run_build_suite", lambda wd: _ok())
    res = await evaluate_fix(str(tmp_path), _SUBJ, run_command=_diff_only, base_ref="HEAD~1")  # no smoke
    assert res["passed"] is True and "smoke" not in res["checks"]


def _ok():
    async def _c():
        return {"passed": True, "output": "ok"}
    return _c()


@pytest.mark.asyncio
async def test_http_boot_smoke_empty_url_is_a_pass():
    from glyph.improve.smoke import http_boot_smoke
    assert (await http_boot_smoke(""))["passed"] is True


def test_build_fix_directive_appends_repair_feedback():
    p = {**_PROP, "source": {**_PROP["source"], "repair_feedback": "REJECTED: build — tsc TS2322"}}
    d = build_fix_directive(p)
    assert "self-repair retry" in d and "TS2322" in d


def test_dependency_directive_is_package_manager_aware():
    dep = {"category": "dependencies", "tier": "verifiable", "title": "brace-expansion ReDoS",
           "rationale": "r", "source": {"tool": "pnpm-audit", "rule_id": "brace-expansion", "file": ""}}
    pnpm = build_fix_directive(dep, pkg_manager="pnpm")
    assert "pnpm.overrides" in pnpm and "IGNORED by pnpm" in pnpm
    yarn = build_fix_directive(dep, pkg_manager="yarn")
    assert "resolutions" in yarn
    npm = build_fix_directive(dep, pkg_manager="npm")
    assert "overrides" in npm and "package-lock.json" in npm
    # a non-dependency finding gets no package-manager hint
    assert "pnpm.overrides" not in build_fix_directive(_PROP, pkg_manager="pnpm")


def test_detect_pkg_manager(tmp_path):
    import glyph.improve.execute as ex
    (tmp_path / "package.json").write_text("{}")
    assert ex.detect_pkg_manager(str(tmp_path)) == "npm"
    (tmp_path / "yarn.lock").write_text("")
    assert ex.detect_pkg_manager(str(tmp_path)) == "yarn"
    (tmp_path / "pnpm-lock.yaml").write_text("")
    assert ex.detect_pkg_manager(str(tmp_path)) == "pnpm"        # pnpm wins when multiple present


# ---------------------------------------------------------------------------
# A proposal's area is addressed project-level (`<part>/<path>`) so the board knows which
# repository it names. Everything that runs INSIDE a checkout needs the other half.
# ---------------------------------------------------------------------------

def _sub(area, part=""):
    return {"tier": "subjective", "category": "ui", "area": area, "part": part,
            "title": "t", "rationale": "r", "planned_change": "c", "source": {}}


def test_the_part_prefix_is_stripped_for_work_inside_the_repository():
    from glyph.improve.execute import area_in_repo
    assert area_in_repo(_sub("acme.example/src", "acme.example")) == "src"


def test_a_single_repository_area_is_untouched():
    from glyph.improve.execute import area_in_repo
    assert area_in_repo(_sub("src")) == "src"
    assert area_in_repo(_sub("src", "")) == "src"


def test_a_folder_that_merely_starts_like_the_part_name_is_not_stripped():
    from glyph.improve.execute import area_in_repo
    assert area_in_repo(_sub("srcfoo", "src")) == "srcfoo"


def test_the_whole_part_as_an_area_means_the_repository_root():
    from glyph.improve.execute import area_in_repo
    assert area_in_repo(_sub("web", "web")) == ""


def test_the_directive_names_a_folder_that_exists_in_the_checkout():
    """The agent was told to work in `acme.example/src` — a path that repository does not have."""
    from glyph.improve.execute import build_fix_directive
    text = build_fix_directive(_sub("acme.example/src", "acme.example"))
    assert "`src`" in text or " src " in text
    assert "acme.example/src" not in text


# A dependency advisory has no behaviour to observe: the defect is "the manifest resolves a
# version the scanner flags". The only test you can write for that re-implements the scanner
# against a hardcoded range, and its RED has to be staged by checking out the old manifest —
# which proves a file changed, not that the code works. The re-scan is the oracle; the build is
# what catches the real risk, that forcing the new version through the tree breaks the project.
def test_dependency_directive_does_not_ask_for_a_regression_test():
    dep = {"category": "dependencies", "tier": "verifiable", "title": "lodash prototype pollution",
           "rationale": "r", "source": {"tool": "npm-audit", "rule_id": "lodash", "file": ""}}
    d = build_fix_directive(dep)
    assert "regression test" not in d.lower()
    assert "re-scan" in d.lower()
    assert "build" in d.lower()


def test_dependency_directive_forbids_asserting_a_version_number():
    dep = {"category": "dependencies", "tier": "verifiable", "title": "lodash",
           "rationale": "r", "source": {"tool": "npm-audit", "rule_id": "lodash", "file": ""}}
    d = build_fix_directive(dep).lower()
    assert "do not write a test" in d


def test_a_behavioural_finding_still_asks_for_a_regression_test():
    assert "regression test" in build_fix_directive(_PROP).lower()
