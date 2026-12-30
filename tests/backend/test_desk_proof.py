"""Proving a fix in Glyph's copy: commit what the Worker changed, measure it, and run the repository's
own check twice — with only the fix's tests on the branch (must fail), and with the whole fix (must
pass). Check definitions always come from the branch, so a fix cannot prove itself by rewriting them.

Real git in tmp_path; the check runner is a fake that reads the tree it is run in."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from glyph.github.desk_proof import checks_still_pass, checks_still_pass_detail, commit_fix, diff_stats, prove

AUTHOR = "Glyph <glyph@example.invalid>"


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(cwd), *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def _repo(tmp_path) -> tuple[Path, str]:
    r = tmp_path / "copy"
    (r / "src").mkdir(parents=True)
    (r / "package.json").write_text(json.dumps({"scripts": {"test": "node t.js"}}))
    (r / "src" / "a.js").write_text("module.exports = 'bug'\n")
    _git(tmp_path, "init", "-q", str(r))
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    return r, _git(r, "rev-parse", "HEAD")


async def fake_run(cmd, cwd=None):
    """Passes unless the tree has the test AND still has the bug; a test script `true` always passes."""
    root = Path(cwd)
    script = json.loads((root / "package.json").read_text())["scripts"].get("test")
    if script == "true":
        return 0, "ok"
    broken = (root / "tests" / "x.test.js").exists() and "bug" in (root / "src" / "a.js").read_text()
    return (1, "FAIL x.test.js: expected fixed") if broken else (0, "PASS")


async def test_commit_fix_none_when_clean(tmp_path):
    r, _base = _repo(tmp_path)
    assert await commit_fix(str(r), "Fix #1: x", author=AUTHOR) is None


async def test_commit_fix_returns_sha(tmp_path):
    r, base = _repo(tmp_path)
    (r / "src" / "a.js").write_text("module.exports = 'fixed'\n")
    sha = await commit_fix(str(r), "Fix #1: x", author=AUTHOR)
    assert sha and sha != base
    assert _git(r, "log", "-1", "--format=%an <%ae>|%s") == "Glyph <glyph@example.invalid>|Fix #1: x"


async def test_diff_stats_counts_lines_and_files(tmp_path):
    r, base = _repo(tmp_path)
    (r / "src" / "a.js").write_text("module.exports = 'fixed'\n// more\n")
    (r / "tests").mkdir()
    (r / "tests" / "x.test.js").write_text("a\nb\nc\n")
    head = await commit_fix(str(r), "f", author=AUTHOR)
    stats = await diff_stats(str(r), base, head)
    assert sorted(stats.files) == ["src/a.js", "tests/x.test.js"] and stats.lines == 6


async def _fix_with_test(r):
    (r / "src" / "a.js").write_text("module.exports = 'fixed'\n")
    (r / "tests").mkdir()
    (r / "tests" / "x.test.js").write_text("expect fixed\n")
    return await commit_fix(str(r), "f", author=AUTHOR)


async def test_prove_fail_before_pass_after(tmp_path):
    r, base = _repo(tmp_path)
    head = await _fix_with_test(r)
    proof = await prove(str(r), base, head, "npm test", run=fake_run)
    assert proof.ran and proof.failed_before and proof.passed_after and proof.ok
    assert not list(tmp_path.glob("copy-proof*")), "the scratch worktree was not removed"


async def test_prove_rejects_rewritten_test_script(tmp_path):
    r, base = _repo(tmp_path)
    (r / "package.json").write_text(json.dumps({"scripts": {"test": "true"}}))
    (r / "tests").mkdir()
    (r / "tests" / "x.test.js").write_text("expect fixed\n")      # a test that still fails on base code
    head = await commit_fix(str(r), "f", author=AUTHOR)
    proof = await prove(str(r), base, head, "npm test", run=fake_run)
    assert proof.ok is False and proof.passed_after is False


async def test_prove_without_check_name_did_not_run(tmp_path):
    r, base = _repo(tmp_path)
    head = await _fix_with_test(r)
    assert (await prove(str(r), base, head, "", run=fake_run)).ran is False
    assert (await prove(str(r), base, head, "no such check", run=fake_run)).ran is False


async def test_checks_still_pass_detects_new_failure(tmp_path):
    r, base = _repo(tmp_path)
    head = await _fix_with_test(r)
    assert await checks_still_pass(str(r), base, head, run=fake_run) is True
    (r / "src" / "a.js").write_text("module.exports = 'bug again'\n")
    worse = await commit_fix(str(r), "g", author=AUTHOR)
    assert await checks_still_pass(str(r), base, worse, run=fake_run) is False


async def test_commit_fix_runs_no_hooks_or_fsmonitor(tmp_path):
    """C4: a hook or an fsmonitor command in the copy must never run from Glyph's own git."""
    r, _base = _repo(tmp_path)
    marker = tmp_path / "ran"
    hook = r / ".git" / "hooks" / "pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    _git(r, "config", "core.fsmonitor", f"touch {marker}-fs; true")
    (r / "src" / "a.js").write_text("module.exports = 'fixed'\n")
    assert await commit_fix(str(r), "f", author=AUTHOR)
    assert not marker.exists() and not (tmp_path / "ran-fs").exists()


async def test_a_timed_out_before_run_is_no_proof(tmp_path, monkeypatch):
    """I7: a check that timed out did not fail — it did not run, and skips the after-run."""
    import asyncio
    from glyph.github import desk_proof
    r, base = _repo(tmp_path)
    head = await _fix_with_test(r)
    calls = []

    async def slow_before(cmd, cwd=None):
        calls.append(cwd)
        if len(calls) == 1:
            await asyncio.sleep(5)
        return await fake_run(cmd, cwd=cwd)
    monkeypatch.setattr(desk_proof, "CHECK_TIMEOUT_S", 0.2)
    proof = await prove(str(r), base, head, "npm test", run=slow_before)
    assert proof.ok is False and proof.ran is False
    assert len(calls) == 1


def test_resolve_check_cmd_uses_local_venv_and_narrows_pytest(tmp_path):
    from glyph.github.desk_proof import _resolve_check_cmd
    venv_pytest = tmp_path / "backend" / ".venv" / "bin" / "pytest"
    venv_pytest.parent.mkdir(parents=True)
    venv_pytest.write_text("#!/bin/sh\n")
    test_file = tmp_path / "tests" / "test_auth.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("def test_ok(): pass\n")
    cmd = _resolve_check_cmd(str(tmp_path), "pytest", "pytest -q", test_files=["tests/test_auth.py", "src/a.js"])
    assert str(venv_pytest) in cmd and cmd.endswith("tests/test_auth.py") and "src/a.js" not in cmd


async def test_only_the_files_the_fix_names_are_committed_and_the_rest_is_put_back(tmp_path):
    """30/11: a few-line fix went out as 13,224 lines — `npm run` rebuilt two tracked CSS bundles."""
    r, base = _repo(tmp_path)
    (r / "public").mkdir()
    (r / "public" / "app.css").write_text("compiled v1\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "bundle")
    base = _git(r, "rev-parse", "HEAD")
    (r / "src" / "a.js").write_text("module.exports = 'fixed'\n")
    (r / "tests").mkdir()
    (r / "tests" / "x.test.js").write_text("// new test\n")
    (r / "public" / "app.css").write_text("compiled v2, thousands of lines\n")      # build output
    (r / "scratch.log").write_text("a command's leftovers\n")
    sha = await commit_fix(str(r), "Fix #1: x", author=AUTHOR, files=["src/a.js", "tests/x.test.js"])
    assert sorted(_git(r, "diff", "--name-only", base, sha).splitlines()) == ["src/a.js", "tests/x.test.js"]
    assert (r / "public" / "app.css").read_text() == "compiled v1\n"              # the tested tree is the commit
    assert not (r / "scratch.log").exists()
    assert _git(r, "status", "--porcelain") == ""


async def test_named_files_that_did_not_change_commit_nothing(tmp_path):
    r, _base = _repo(tmp_path)
    (r / "public.css").write_text("only build output changed\n")
    assert await commit_fix(str(r), "Fix #1: x", author=AUTHOR, files=["src/a.js"]) is None


async def test_a_deleted_file_named_by_the_fix_is_committed(tmp_path):
    r, base = _repo(tmp_path)
    (r / "src" / "a.js").unlink()
    sha = await commit_fix(str(r), "Fix #1: x", author=AUTHOR, files=["src/a.js"])
    assert _git(r, "diff", "--name-status", base, sha) == "D\tsrc/a.js"


async def test_a_dotfile_named_by_the_fix_keeps_its_name(tmp_path):
    r, base = _repo(tmp_path)
    (r / ".env.example").write_text("A=1\n")
    (r / "env.example").write_text("not this one\n")
    sha = await commit_fix(str(r), "Fix #1: x", author=AUTHOR, files=["./.env.example"])
    assert _git(r, "diff", "--name-only", base, sha) == ".env.example"


async def test_checks_still_pass_catches_broken_build_and_reports_detail(tmp_path):
    r, _base = _repo(tmp_path)
    (r / "package.json").write_text(json.dumps({"scripts": {"test": "node t.js", "production": "vite build"}}))
    _git(r, "add", "package.json")
    _git(r, "commit", "-qm", "add build")
    base = _git(r, "rev-parse", "HEAD")
    (r / "src" / "a.js").write_text("SYNTAX_ERROR\n")
    head = await commit_fix(str(r), "Fix #1: break build", author=AUTHOR)

    async def build_run(cmd, cwd=None):
        if "production" in cmd:
            if "SYNTAX_ERROR" in (Path(cwd) / "src" / "a.js").read_text():
                return 1, "Build failed: unexpected token in src/a.js"
            return 0, "built in 1.2s"
        return 0, "PASS"

    ok, detail = await checks_still_pass_detail(str(r), base, head, run=build_run)
    assert ok is False
    assert "`npm production`" in detail and "unexpected token" in detail
    assert await checks_still_pass(str(r), base, head, run=build_run) is False
