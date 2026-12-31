import json, pytest
from glyph.improve.sources import (parse_ruff, parse_bandit, parse_npm_audit, parse_pnpm_audit,
                                   parse_yarn_audit, parse_pip_audit, run_scanners, SCANNERS, scan)

def test_parse_ruff():
    out = json.dumps([{"code": "F401", "message": "`os` imported but unused",
                       "filename": "/proj/pkg/a.py", "location": {"row": 3, "column": 1}}])
    f = parse_ruff(out, root="/proj")
    assert len(f) == 1 and f[0].category == "bugfix" and f[0].rule_id == "F401"
    assert f[0].file == "pkg/a.py" and f[0].line == 3

def test_parse_bandit_maps_severity():
    out = json.dumps({"results": [{"filename": "/proj/x.py", "test_id": "B105",
                                    "issue_severity": "HIGH", "issue_text": "hardcoded password",
                                    "line_number": 7}]})
    f = parse_bandit(out, root="/proj")
    assert f[0].category == "security" and f[0].severity == "high" and f[0].line == 7

def test_parse_npm_audit_v7():
    out = json.dumps({"vulnerabilities": {"lodash": {"severity": "high", "via": [{"title": "Prototype Pollution"}]}}})
    f = parse_npm_audit(out)
    assert f[0].category == "dependencies" and f[0].rule_id == "lodash" and f[0].severity == "high"

def test_parse_pnpm_audit_advisories():
    out = json.dumps({"advisories": {
        "1105444": {"module_name": "brace-expansion", "severity": "low", "title": "ReDoS"},
        "1109534": {"module_name": "tar-fs", "severity": "high", "title": "Path traversal"},
        "1109535": {"module_name": "tar-fs", "severity": "high", "title": "dup advisory, same pkg"},
    }, "metadata": {"vulnerabilities": {"low": 1, "high": 2}}})
    f = parse_pnpm_audit(out)
    mods = {x.rule_id for x in f}
    assert mods == {"brace-expansion", "tar-fs"}          # deduped per package
    assert all(x.category == "dependencies" and x.tool == "pnpm-audit" for x in f)
    assert next(x for x in f if x.rule_id == "tar-fs").severity == "high"


def test_pnpm_project_uses_pnpm_audit_not_npm(tmp_path):
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
    by = {sc.tool: sc.detect(str(tmp_path)) for sc in SCANNERS if sc.category == "dependencies"}
    assert by["pnpm-audit"] is True
    assert by["npm-audit"] is False                       # npm audit must NOT run on a pnpm project


def test_parse_yarn_audit_v1_ndjson():
    # yarn classic v1: newline-delimited events
    out = "\n".join([
        json.dumps({"type": "auditAdvisory", "data": {"advisory": {"module_name": "minimist", "severity": "moderate", "title": "Prototype Pollution"}}}),
        json.dumps({"type": "auditAdvisory", "data": {"advisory": {"module_name": "minimist", "severity": "moderate", "title": "dup"}}}),
        json.dumps({"type": "auditSummary", "data": {"vulnerabilities": {"moderate": 1}}}),
    ])
    f = parse_yarn_audit(out)
    assert [x.rule_id for x in f] == ["minimist"]         # deduped, summary ignored
    assert f[0].tool == "yarn-audit" and f[0].severity == "med"


def test_parse_yarn_audit_berry_object():
    # yarn berry: a single advisories object (npm shape)
    out = json.dumps({"advisories": {"1": {"module_name": "lodash", "severity": "high", "title": "PP"}}})
    f = parse_yarn_audit(out)
    assert f[0].rule_id == "lodash" and f[0].severity == "high" and f[0].tool == "yarn-audit"


def test_yarn_project_uses_yarn_audit_not_npm(tmp_path):
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "yarn.lock").write_text("# yarn lockfile v1\n")
    by = {sc.tool: sc.detect(str(tmp_path)) for sc in SCANNERS if sc.category == "dependencies"}
    assert by["yarn-audit"] is True and by["npm-audit"] is False and by["pnpm-audit"] is False


def test_bad_output_yields_empty():
    assert parse_ruff("not json", root="/proj") == []
    assert parse_bandit("", root="/proj") == []
    assert parse_pnpm_audit("not json") == []
    assert parse_yarn_audit("not json") == []

@pytest.mark.asyncio
async def test_run_scanners_performance_category_uses_ruff_perf(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n")
    seen = []

    async def fake_run(argv, cwd):
        seen.append(argv)
        if argv[0] == "ruff" and "PERF" in argv:
            return json.dumps([{"code": "PERF401", "message": "use a list comprehension",
                                "filename": str(tmp_path / "a.py"), "location": {"row": 2, "column": 1}}])
        raise FileNotFoundError(argv[0])
    findings = await run_scanners(str(tmp_path), {"performance"}, fake_run)
    assert any(["ruff", "check", ".", "--select", "PERF"] == a[:5] for a in seen)   # PERF ruleset invoked
    assert findings and findings[0].category == "performance"                        # stamped, not "bugfix"
    assert findings[0].rule_id == "PERF401"


@pytest.mark.asyncio
async def test_run_scanners_skips_absent_tools_and_injects_run_command(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n")
    calls = []
    async def fake_run(argv, cwd):
        calls.append(argv[0])
        if argv[0] == "ruff":
            return json.dumps([{"code": "F401", "message": "m", "filename": str(tmp_path / "a.py"),
                                "location": {"row": 1, "column": 1}}])
        raise FileNotFoundError(argv[0])          # simulate tool not installed
    findings = await run_scanners(str(tmp_path), {"bugfix", "security"}, fake_run)
    assert "ruff" in calls                        # python project → ruff attempted
    assert any(x.rule_id == "F401" for x in findings)  # ruff parsed
    # bandit raised FileNotFoundError → contributed nothing, did not crash

def test_parsers_never_raise_on_wrong_shape_json():
    assert parse_ruff(json.dumps([1, 2, 3]), root="/proj") == []
    assert parse_bandit(json.dumps({"results": [1, 2, 3]}), root="/proj") == []
    assert parse_bandit(json.dumps({"results": "oops"}), root="/proj") == []
    assert parse_npm_audit(json.dumps({"vulnerabilities": {"lodash": "not-a-dict"}})) == []
    assert parse_pip_audit(json.dumps({"dependencies": [1, 2, 3]})) == []


@pytest.mark.asyncio
async def test_scan_puts_a_missing_scanner_in_failed_not_ran(tmp_path):
    """The exact contract evaluate_fix's whole "did anything verify the fix" guarantee rests on
    (see ScanRun's docstring): a scanner whose binary can't even be spawned must land in `failed`,
    never silently in `ran` with zero findings — the latter is what would certify a fix nothing
    ever looked at. `run_command` raising is what makes this branch reachable at all (see
    server.py's `_run_command`, whose contract this integration pins from the sources.py side)."""
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]")     # ruff's detect() matches
    async def raising_run_command(argv, cwd):
        raise FileNotFoundError(f"no such file or directory: '{argv[0]}'")   # a missing binary
    run = await scan(str(tmp_path), {"bugfix"}, raising_run_command)
    assert "bugfix" not in run.ran
    assert "bugfix" in run.failed
    assert run.findings == []


@pytest.mark.asyncio
async def test_scan_puts_a_working_scanner_in_ran_not_failed(tmp_path):
    """The other half of the same contract: a scanner that DOES run (even with zero findings)
    belongs in `ran`, not `failed` — the two must not both react the same way to "no findings"."""
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]")
    async def fake_run_command(argv, cwd):
        return "[]"        # ruff, genuinely clean
    run = await scan(str(tmp_path), {"bugfix"}, fake_run_command)
    assert "bugfix" in run.ran
    assert "bugfix" not in run.failed


@pytest.mark.asyncio
async def test_real_run_command_wired_into_real_scan_fails_a_missing_binary_correctly(tmp_path, monkeypatch):
    """The two halves of R0's contract (server._run_command raises on a spawn failure; sources.scan()
    turns that raise into `failed`, not `ran`) were previously joined only by a docstring on each
    side — nothing wired the REAL implementations together. This fails if either regresses."""
    from glyph import server
    from glyph.improve import sources
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]")
    monkeypatch.setattr(sources.SCANNERS[0], "command", ["definitely-not-a-real-binary-xyz-123"])
    run = await sources.scan(str(tmp_path), {"bugfix"}, server._run_command)
    assert "bugfix" in run.failed
    assert "bugfix" not in run.ran


@pytest.mark.asyncio
@pytest.mark.parametrize("output", [
    "",
    "not json",
    json.dumps({"error": "registry unreachable"}),
    json.dumps({"vulnerabilities": {"lodash": "not-a-dict"}}),
])
async def test_unreadable_npm_audit_is_unverified_not_clean(tmp_path, output):
    (tmp_path / "package.json").write_text("{}")

    async def failed_audit(argv, cwd):
        return output

    run = await scan(str(tmp_path), {"dependencies"}, failed_audit)
    assert "dependencies" not in run.ran
    assert "dependencies" in run.failed
    assert run.findings == []


@pytest.mark.asyncio
async def test_clean_npm_audit_is_still_verified(tmp_path):
    (tmp_path / "package.json").write_text("{}")

    async def clean_audit(argv, cwd):
        return json.dumps({"vulnerabilities": {}})

    run = await scan(str(tmp_path), {"dependencies"}, clean_audit)
    assert "dependencies" in run.ran
    assert "dependencies" not in run.failed


@pytest.mark.asyncio
async def test_nonzero_scanner_exit_is_unverified_not_clean(tmp_path, monkeypatch):
    """The production runner must preserve a failing exit status for scan(), without changing its
    string-like result for the many other callers that only need stdout."""
    from glyph import server
    from glyph.improve import sources

    (tmp_path / "package.json").write_text("{}")
    npm = next(sc for sc in sources.SCANNERS if sc.tool == "npm-audit")
    monkeypatch.setattr(
        npm, "command",
        ["/bin/sh", "-c", "printf '%s' '{\"vulnerabilities\":{}}'; exit 7"])
    run = await sources.scan(str(tmp_path), {"dependencies"}, server._run_command)
    assert "dependencies" not in run.ran
    assert "dependencies" in run.failed
    assert "exit" in run.failed["dependencies"]
    assert run.findings == []


# ---- "found something" is not "failed" ------------------------------------------------------------
# ruff, bandit and every audit tool exit 1 WHEN THEY FIND SOMETHING. Reading any non-zero exit as a
# broken scanner emptied every scan of a project with problems in it.

@pytest.mark.asyncio
async def test_a_real_linter_that_finds_something_is_a_result(tmp_path):
    from glyph import server
    from glyph.improve import sources
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\nversion='0'\n")
    (tmp_path / "a.py").write_text("import os\n")
    run = await sources.scan(str(tmp_path), {"bugfix"}, server._run_command)
    assert "F401" in {f.rule_id for f in run.findings} and run.ran == {"bugfix"} and not run.failed
    assert await sources.run_scanners(str(tmp_path), {"bugfix"}, server._run_command)


@pytest.mark.asyncio
@pytest.mark.parametrize("marker,output,code,found", [
    ("package.json", {"vulnerabilities": {"lodash": {"severity": "high"}}}, 1, True),
    ("pnpm-lock.yaml", {"advisories": {"1": {"module_name": "lodash", "severity": "high"}}}, 1, True),
    ("yarn.lock", {"type": "auditAdvisory", "data": {"advisory": {"module_name": "lodash", "severity": "high"}}}, 8, True),
    ("requirements.txt", {"dependencies": [{"name": "x", "vulns": [{"id": "CVE-1"}]}]}, 1, True),
    ("pnpm-lock.yaml", {"error": {"code": "ERR_PNPM_AUDIT_BAD_RESPONSE"}}, 1, False),
    ("requirements.txt", {}, 1, False),
    ("requirements.txt", {"dependencies": [{"name": "x", "vulns": [{"id": "CVE-1"}]}]}, 2, False),
])
async def test_an_audit_that_exits_nonzero_counts_only_with_findings_to_show(tmp_path, marker, output, code, found):
    from glyph.improve.sources import CommandFailed
    (tmp_path / marker).write_text("{}")

    async def audit(argv, cwd):
        return CommandFailed(json.dumps(output), code)
    run = await scan(str(tmp_path), {"dependencies"}, audit)
    assert bool(run.findings) is found
    assert ("dependencies" in run.ran) is found and ("dependencies" in run.failed) is not found
