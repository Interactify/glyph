import json
import shlex

from glyph.agent.accept_runner import (
    accept_verdict,
    detect_project_checks,
    detect_project_checks_for,
    extract_path_check,
    format_results,
    run_checks,
    run_project_regression,
    synthesized_smoke_should_fall_through,
)

# ---------------------------------------------------------------------------
# Task 6: verification floor — extract_path_check (file_exists smoke synthesis)
# ---------------------------------------------------------------------------

def test_extract_path_check_finds_relative_path():
    """Acceptance text naming a file → synthesized file_exists check."""
    check = extract_path_check("File src/main.py must exist and be importable")
    assert check is not None
    assert check["type"] == "file_exists"
    assert check["path"] == "src/main.py"


def test_extract_path_check_finds_path_without_directory():
    check = extract_path_check("index.html should be present")
    assert check is not None
    assert check["path"] == "index.html"


def test_extract_path_check_returns_none_for_plain_prose():
    """No file path in acceptance → None (don't over-extract)."""
    assert extract_path_check("The button should be clickable") is None
    assert extract_path_check("Tests pass and build is green") is None
    assert extract_path_check("") is None


def test_extract_path_check_returns_none_for_urls():
    """URLs are not file paths."""
    assert extract_path_check("http://localhost:3000 should return 200") is None


def test_extract_path_check_returns_none_for_single_words():
    """Bare words without extension or slash are not paths."""
    assert extract_path_check("README should be updated") is None


def _r(type_, passed, name=None):
    return {"type": type_, "name": name or type_, "passed": passed, "output": ""}


def test_structural_fail_passes_when_a_functional_check_passes():
    # the real pge-crawler shape: file_exists matcher.py fails, pytest passes
    results = [_r("file_exists", False, "file_exists"), _r("command", True, "pytest")]
    passed, warnings, _independent = accept_verdict(results)
    assert passed is True
    assert any("file_exists" in w for w in warnings)


def test_structural_fail_blocks_when_no_functional_check():
    results = [_r("file_exists", False)]            # the only signal
    passed, warnings, _independent = accept_verdict(results)
    assert passed is False


def test_functional_fail_always_blocks():
    results = [_r("file_exists", True), _r("command", False, "pytest")]
    passed, _, _ = accept_verdict(results)
    assert passed is False


def test_all_pass():
    assert accept_verdict([_r("file_exists", True), _r("command", True)]) == (True, [], True)


def test_empty_results_pass():
    assert accept_verdict([]) == (True, [], True)


async def _noop_cmd(cmd): return (0, "")
async def _noop_http(url): return 200


async def test_command_check_passes_and_fails(tmp_path):
    async def cmd(c): return (0, "ok") if "good" in c else (1, "boom")
    out = await run_checks(
        [{"type": "command", "cmd": "good", "name": "g"},
         {"type": "command", "cmd": "bad", "name": "b"}],
        str(tmp_path), run_command=cmd, http_get=_noop_http)
    assert out["ran"] == 2 and out["ok"] is False
    assert out["results"][0]["passed"] is True and out["results"][1]["passed"] is False
    assert "boom" in out["results"][1]["output"]


async def test_file_exists_and_contains(tmp_path):
    (tmp_path / "index.html").write_text("<h1>Mina</h1>", encoding="utf-8")
    out = await run_checks(
        [{"type": "file_exists", "path": "index.html"},
         {"type": "file_exists", "path": "missing.css"},
         {"type": "file_contains", "path": "index.html", "text": "Mina"}],
        str(tmp_path), run_command=_noop_cmd, http_get=_noop_http)
    assert [r["passed"] for r in out["results"]] == [True, False, True]


async def test_file_contains_binary_file_returns_failed_check(tmp_path):
    (tmp_path / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\xff")
    (tmp_path / "index.html").write_text("<h1>Mina</h1>", encoding="utf-8")
    out = await run_checks(
        [{"type": "file_contains", "path": "image.png", "text": "Mina"},
         {"type": "file_contains", "path": "index.html", "text": "Mina"}],
        str(tmp_path), run_command=_noop_cmd, http_get=_noop_http)
    assert out["ran"] == 2 and out["ok"] is False
    assert out["results"][0]["passed"] is False
    assert "could not read image.png" in out["results"][0]["output"]
    assert out["results"][1]["passed"] is True


async def test_http_ok(tmp_path):
    async def http(url): return None if "down" in url else 200
    out = await run_checks(
        [{"type": "http_ok", "url": "http://up"}, {"type": "http_ok", "url": "http://down"}],
        str(tmp_path), run_command=_noop_cmd, http_get=http)
    assert out["results"][0]["passed"] is True and out["results"][1]["passed"] is False


async def test_no_checks_is_ok_zero_ran(tmp_path):
    out = await run_checks([], str(tmp_path), run_command=_noop_cmd, http_get=_noop_http)
    assert out["ran"] == 0 and out["ok"] is True


def test_detect_project_checks_reads_package_scripts(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": "vitest", "build": "vite build"}}), encoding="utf-8")
    names = [c["name"] for c in detect_project_checks(str(tmp_path))]
    assert "npm test" in names and "npm build" in names and "npm lint" not in names


def test_detect_project_checks_none_for_empty(tmp_path):
    assert detect_project_checks(str(tmp_path)) == []
    assert detect_project_checks("") == []


def test_format_results_marks_pass_fail():
    s = format_results({"results": [{"name": "g", "passed": True, "output": ""},
                                    {"name": "b", "passed": False, "output": "boom"}]})
    assert "✓ g" in s and "✗ b" in s and "boom" in s


async def test_run_project_regression_after_pass():
    """after-pass → pass regardless of baseline"""
    async def run_after(cmd): return (0, "ok")
    async def run_baseline(cmd): return (1, "broken")
    out = await run_project_regression(
        [{"cmd": "pytest -q", "name": "pytest"}],
        run_after=run_after, run_baseline=run_baseline)
    assert out["ok"] is True and out["ran"] == 1
    assert out["results"][0]["passed"] is True


async def test_run_project_regression_after_fail_baseline_pass():
    """after-fail + baseline-pass → regression fail"""
    async def run_after(cmd): return (1, "boom")
    async def run_baseline(cmd): return (0, "")
    out = await run_project_regression(
        [{"cmd": "pytest -q", "name": "pytest"}],
        run_after=run_after, run_baseline=run_baseline)
    assert out["ok"] is False and out["ran"] == 1
    assert out["results"][0]["passed"] is False
    assert "REGRESSION" in out["results"][0]["output"]


async def test_run_project_regression_after_fail_baseline_fail():
    """after-fail + baseline-fail → SKIPPED (pre-existing failure: not this task's regression,
    but it must not vouch for the leaf either — it used to count as a passing functional check)"""
    async def run_after(cmd): return (1, "boom")
    async def run_baseline(cmd): return (1, "also broken")
    out = await run_project_regression(
        [{"cmd": "pytest -q", "name": "pytest"}],
        run_after=run_after, run_baseline=run_baseline)
    assert out["ok"] is True and out["ran"] == 1
    assert out["results"][0]["passed"] is None


async def test_run_project_regression_after_fail_baseline_none():
    """after-fail + baseline None → SKIPPED (no baseline establishable; must not vouch)"""
    async def run_after(cmd): return (1, "boom")
    async def run_baseline(cmd): return None
    out = await run_project_regression(
        [{"cmd": "pytest -q", "name": "pytest"}],
        run_after=run_after, run_baseline=run_baseline)
    assert out["ok"] is True and out["ran"] == 1
    assert out["results"][0]["passed"] is None


# ---------------------------------------------------------------------------
# Fix 1(ext-ordering): _KNOWN_EXT ordering must not truncate multi-char extensions
# ---------------------------------------------------------------------------

def test_extract_path_check_does_not_truncate_multichar_extensions():
    """Longer extensions must not be truncated to a shorter prefix extension.
    e.g. output.json must not become output.js, index.tsx must not become index.ts."""
    assert extract_path_check("output.json must exist")["path"] == "output.json"
    assert extract_path_check("index.tsx should exist")["path"] == "index.tsx"
    assert extract_path_check("app.jsx file")["path"] == "app.jsx"
    assert extract_path_check("main.cpp present")["path"] == "main.cpp"
    assert extract_path_check("page.html exists")["path"] == "page.html"
    assert extract_path_check("styles.scss exists")["path"] == "styles.scss"


def test_extract_path_check_shorter_extensions_still_work_after_reorder():
    """After reordering, shorter extensions that are prefixes of longer ones still match correctly."""
    assert extract_path_check("script.js present")["path"] == "script.js"
    assert extract_path_check("module.ts present")["path"] == "module.ts"
    assert extract_path_check("main.c present")["path"] == "main.c"
    assert extract_path_check("header.h present")["path"] == "header.h"


# ---------------------------------------------------------------------------
# Fix 1(a): _PATH_RE allowlist + lowercase-stem guard — no false positives
# ---------------------------------------------------------------------------

def test_extract_path_check_no_false_positive_for_prose_abbreviation():
    """Prose with dotted abbreviations not in extension allowlist → no extraction."""
    assert extract_path_check("Set up CI/CD pipeline") is None  # uppercase-start slash path
    assert extract_path_check("e.g. the test passes") is None   # ext 'g' not in allowlist
    assert extract_path_check("a user.name column") is None     # ext 'name' not in allowlist
    assert extract_path_check("run on Node.js 18") is None      # uppercase stem 'Node'


def test_extract_path_check_still_finds_real_paths():
    """Known-extension paths in prose are still extracted correctly."""
    c = extract_path_check("Create index.html in the root")
    assert c is not None and c["path"] == "index.html"
    c2 = extract_path_check("Output should be at dist/bundle.js")
    assert c2 is not None and "bundle.js" in c2["path"]
    c3 = extract_path_check("File src/main.py must exist")
    assert c3 is not None and c3["path"] == "src/main.py"


# ---------------------------------------------------------------------------
# Fix 1(b): synthesized smoke fail → fall through to verifier, not block
# Tests use the real synthesized_smoke_should_fall_through() helper that
# verify_leaf in engine.py now calls, so the tests exercise the shared code
# path rather than re-implementing the branching inline.
# ---------------------------------------------------------------------------

def test_synthesized_smoke_should_fall_through_when_only_smoke_fails():
    """synthesized_smoke_should_fall_through returns True exactly when:
    - synthesized_smoke=True, rg_out["ran"]==0, ex_out has 1 failed result.
    This is the real guard engine.verify_leaf uses, so testing it proves the
    engine wiring will also fall through when these conditions hold."""
    ex_out = {"ran": 1, "results": [{"type": "file_exists", "name": "file_exists:output.json",
                                      "passed": False, "output": "missing: output.json"}]}
    rg_out = {"ran": 0, "results": []}
    assert synthesized_smoke_should_fall_through(True, ex_out, rg_out) is True


def test_synthesized_smoke_should_not_fall_through_when_smoke_passes():
    """Smoke pass → fall-through guard must return False (normal accept_verdict path)."""
    ex_out = {"ran": 1, "results": [{"type": "file_exists", "name": "file_exists:index.html",
                                      "passed": True, "output": ""}]}
    rg_out = {"ran": 0, "results": []}
    assert synthesized_smoke_should_fall_through(True, ex_out, rg_out) is False


def test_synthesized_smoke_should_not_fall_through_when_rg_also_ran():
    """When regression checks also ran, there is enough signal → no fall-through."""
    ex_out = {"ran": 1, "results": [{"type": "file_exists", "name": "file_exists:x.py",
                                      "passed": False, "output": ""}]}
    rg_out = {"ran": 1, "results": [{"type": "command", "name": "pytest", "passed": True, "output": ""}]}
    assert synthesized_smoke_should_fall_through(True, ex_out, rg_out) is False


def test_synthesized_smoke_should_not_fall_through_when_not_synthesized():
    """Explicit (non-synthesized) checks are authoritative — no fall-through."""
    ex_out = {"ran": 1, "results": [{"type": "file_exists", "name": "file_exists:x.py",
                                      "passed": False, "output": ""}]}
    rg_out = {"ran": 0, "results": []}
    assert synthesized_smoke_should_fall_through(False, ex_out, rg_out) is False


async def test_synthesized_smoke_fall_through_calls_verifier():
    """Integration: when synthesized_smoke_should_fall_through is True, the verifier
    must be invoked and its verdict returned.  Uses the same helper the engine uses."""
    ex_out = {"ran": 1, "results": [{"type": "file_exists", "name": "file_exists:output.json",
                                      "passed": False, "output": "missing: output.json"}]}
    rg_out = {"ran": 0, "results": []}

    verifier_calls = []

    async def fake_verifier(messages):
        verifier_calls.append(messages)
        return True, "verifier says ok"

    result = "task result"
    if synthesized_smoke_should_fall_through(True, ex_out, rg_out):
        ok, report = await fake_verifier([{"role": "assistant", "content": result}])
        final = (ok, report)
    else:
        final = (False, "blocked — guard did not trigger")

    assert verifier_calls, "verifier must be called when the guard triggers"
    assert final == (True, "verifier says ok")


async def test_run_checks_accepts_both_cmd_and_command_keys():
    """Regression: model-written checks use the key 'command' (per the skills) while auto-detected
    checks use 'cmd'. run_checks must run BOTH — previously only 'cmd' was read, so a 'command' check
    ran an empty string and trivially 'passed', producing false 'done'."""
    ran = []
    async def run_command(cmd):
        ran.append(cmd)
        return (0, "ok")
    async def http_get(url):
        return 200
    res = await run_checks(
        [{"type": "command", "name": "build", "command": "make build"},   # model key
         {"type": "command", "name": "test", "cmd": "pytest -q"}],          # auto key
        "/tmp", run_command=run_command, http_get=http_get)
    assert set(ran) == {"make build", "pytest -q"}
    assert res["ok"] is True and all(r["passed"] for r in res["results"])


async def test_run_checks_empty_command_fails_not_passes():
    """An empty/missing command must FAIL, not trivially pass (the root of the false-'done' bug)."""
    async def run_command(cmd):
        return (0, "")   # even if it "succeeds", an empty check is not a real verification
    async def http_get(url):
        return 200
    res = await run_checks([{"type": "command", "name": "bogus"}], "/tmp",
                           run_command=run_command, http_get=http_get)
    assert res["ok"] is False and res["results"][0]["passed"] is False


# ---------------------------------------------------------------------------
# The laundering fix: skips never vouch, mis-detected ecosystems don't launder
# ---------------------------------------------------------------------------
def test_a_skipped_functional_check_does_not_launder_a_structural_failure():
    """The concrete failure: leaf promises src/api/routes.ts, creates nothing; the build is red on
    both sides (pre-existing). The old code counted "also failed on baseline" as a PASSING
    functional check, which demoted the missing-file failure to a warning. It must block."""
    ok, warnings, _independent = accept_verdict([
        {"type": "command", "name": "npm build", "passed": None,
         "output": "(skipped: also failed on baseline)"},
        {"type": "file_exists", "name": "file_exists:src/api/routes.ts", "passed": False,
         "output": "missing: src/api/routes.ts"},
    ])
    assert ok is False


def test_a_genuinely_green_functional_check_still_softens_structural_guesses():
    ok, warnings, _independent = accept_verdict([
        {"type": "command", "name": "npm test", "passed": True, "output": ""},
        {"type": "file_exists", "name": "file_exists:guessed/path.ts", "passed": False,
         "output": "missing"},
    ])
    assert ok is True and warnings          # guessed-path miss stays a warning when tests are green


def test_detect_project_checks_js_tests_dir_gets_no_pytest(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "app.spec.ts").write_text("it('x', () => {})")
    names = [c["name"] for c in detect_project_checks(str(tmp_path))]
    assert "pytest" not in names


def test_detect_project_checks_python_markers_keep_pytest(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("def test_a(): pass")
    assert "pytest" in [c["name"] for c in detect_project_checks(str(tmp_path))]
    for f in (tmp_path / "tests").iterdir():
        f.unlink()
    (tmp_path / "tests" / "conftest.py").write_text("")
    assert "pytest" in [c["name"] for c in detect_project_checks(str(tmp_path))]


def test_format_results_renders_skips_distinctly():
    out = format_results({"results": [
        {"type": "command", "name": "pytest", "passed": None, "output": "(skipped: no baseline)"},
        {"type": "command", "name": "npm test", "passed": True, "output": ""},
    ]})
    assert "~ pytest" in out and "(skipped: no baseline)" in out
    assert "✓ npm test" in out


# ---- prose that merely CONTAINS a slash is not a promised file --------------------------------
# A real session ("Super Tetris", 2026-08-18) ran for 11 hours, produced a working, building
# project, and was then blocked with "files its own acceptance criteria promised do not exist".
# The "missing files" were update/render., filled/empty, shows/hides — English, not paths. The
# slash branch of the path regex accepted any word/word, so any acceptance sentence containing a
# slash could block a finished plan.

def test_slashed_english_is_not_read_as_a_path():
    for prose in (
        "Grid correctly tracks filled/empty cells.",
        "UI controller that shows/hides screens based on state.",
        "Game loop drives update/render.",
        "Handles start/stop and pause/resume transitions.",
        "Supports light/dark themes.",
    ):
        assert extract_path_check(prose) is None, prose


def test_real_paths_are_still_found():
    for prose, expected in (
        ("File src/main.py must exist and be importable", "src/main.py"),
        ("src/main.ts exists and compiles.", "src/main.ts"),
        ("The file docs/plan.md is written.", "docs/plan.md"),
        ("index.html should be present", "index.html"),
        ("Writes src/renderer/board.tsx for the grid.", "src/renderer/board.tsx"),
    ):
        check = extract_path_check(prose)
        assert check is not None, prose
        assert check["path"] == expected, prose


# ---- two file names joined by a slash are two files, not one path ---------------------------------
# Measured (session b2ee5bda, "Milestone 3"): the acceptance said "regions.js/alliances.js render
# modules present". It was read as ONE file, `regions.js/alliances.js`, which exists nowhere, and the
# census blocked a finished milestone whose regions.js and alliances.js were both on disk. A folder
# is not named like a file; a name that is only a path when read that way is not taken as one.

def test_file_names_joined_by_a_slash_are_prose():
    for prose in (
        "npm run verify:all passes with new Layer 1 checks: validate:regions, build:regions "
        "geometry, regions.js/alliances.js render modules present + no Math.random",
        "Either index.html/main.js boots the app.",
        "src/regions.js/alliances.js are wired into the map.",
    ):
        assert extract_path_check(prose) is None, prose


def test_prose_before_a_real_path_does_not_hide_it():
    check = extract_path_check(
        "regions.js/alliances.js render modules present; src/sim/world.js exposes the state API")
    assert check["path"] == "src/sim/world.js"


def test_a_backticked_path_is_taken_as_written():
    check = extract_path_check("Creates `vendor/chart.js/index.js` with the bundled chart.")
    assert check["path"] == "vendor/chart.js/index.js"


def test_a_build_script_under_another_name_still_counts_as_a_build_check(tmp_path):
    # Laravel Mix calls it "production", not "build". Nothing detected a build command, so a
    # dependency pin that forced a major version through the tree was delivered with the compile
    # step never run.
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"production": "mix --production", "watch": "mix watch"}}),
        encoding="utf-8")
    cmds = [c["cmd"] for c in detect_project_checks(str(tmp_path))]
    assert "npm run production" in cmds
    assert "npm run watch" not in cmds        # long-running: would hang the gate


def test_only_one_build_command_is_detected_when_a_project_has_aliases(tmp_path):
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"build": "vite build", "prod": "npm run build",
                                "production": "npm run build"}}), encoding="utf-8")
    cmds = [c["cmd"] for c in detect_project_checks(str(tmp_path))]
    assert cmds == ["npm run build"]


def test_each_repository_contributes_its_own_checks(tmp_path):
    """Checks run in the repository the work happened in.

    `detect_project_checks` takes one directory. On a task that changed two repositories, that means one
    side's suite decides and the other's never runs — and a suite that never ran must never read as a
    pass (spec §3.1)."""
    def _node_project(root, script="jest"):
        root.mkdir(parents=True, exist_ok=True)
        (root / "package.json").write_text(json.dumps({"scripts": {"test": script}}))

    _node_project(tmp_path / "api")
    _node_project(tmp_path / "site")
    checks = detect_project_checks_for({"api": str(tmp_path / "api"), "site": str(tmp_path / "site")})
    assert sorted({c["part"] for c in checks}) == ["api", "site"]
    assert all(c.get("cwd") for c in checks)


def test_a_parts_check_runs_in_that_parts_directory(tmp_path):
    """`run_checks` runs a command check through the session-bound `run_command(cmd)` and never
    reads `cwd`. A check that only carried the directory as a field would run part B's suite inside
    part A and come back green — so the command itself has to reach the repository."""
    def _node_project(root, script="jest"):
        root.mkdir(parents=True, exist_ok=True)
        (root / "package.json").write_text(json.dumps({"scripts": {"test": script}}))

    _node_project(tmp_path / "api")
    _node_project(tmp_path / "site")
    by_part = {c["part"]: c for c in detect_project_checks_for(
        {"api": str(tmp_path / "api"), "site": str(tmp_path / "site")})}
    for part in ("api", "site"):
        cmd = by_part[part]["cmd"]
        assert cmd.startswith(f"cd {shlex.quote(str(tmp_path / part))} && "), cmd
        assert cmd.endswith("npm test")
        # The attribution stays on the dict beside the command that does the work.
        assert by_part[part]["cwd"] == str(tmp_path / part)


async def test_a_parts_check_is_run_verbatim_by_the_runner(tmp_path):
    """The command the runner is handed is the whole of what runs: nothing in `run_checks` adds the
    directory back, so whatever reaches the shell must already contain it."""
    def _node_project(root, script="jest"):
        root.mkdir(parents=True, exist_ok=True)
        (root / "package.json").write_text(json.dumps({"scripts": {"test": script}}))

    _node_project(tmp_path / "api")
    checks = detect_project_checks_for({"api": str(tmp_path / "api"), "site": str(tmp_path / "api")})
    ran: list[str] = []

    async def run_command(cmd):
        ran.append(cmd)
        return 0, ""

    await run_checks(checks, str(tmp_path), run_command=run_command, http_get=None)
    assert ran and all(str(tmp_path / "api") in c for c in ran)


def test_a_repository_with_no_detectable_command_contributes_no_check(tmp_path):
    """NOT a passing check. A part with nothing to run yields nothing, and the caller is what makes
    sure nothing does not read as a pass."""
    def _node_project(root, script="jest"):
        root.mkdir(parents=True, exist_ok=True)
        (root / "package.json").write_text(json.dumps({"scripts": {"test": script}}))

    _node_project(tmp_path / "api")
    (tmp_path / "empty").mkdir()
    checks = detect_project_checks_for({"api": str(tmp_path / "api"), "empty": str(tmp_path / "empty")})
    assert {c["part"] for c in checks} == {"api"}


def test_a_single_unnamed_repository_is_byte_identical_to_today(tmp_path):
    """Backward compatibility: a single unnamed repository must behave byte-identically."""
    def _node_project(root, script="jest"):
        root.mkdir(parents=True, exist_ok=True)
        (root / "package.json").write_text(json.dumps({"scripts": {"test": script}}))

    _node_project(tmp_path / "api")
    one = detect_project_checks(str(tmp_path / "api"))
    via = detect_project_checks_for({"": str(tmp_path / "api")})
    assert [{k: v for k, v in c.items() if k not in ("part", "cwd")} for c in via] == one
