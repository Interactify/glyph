import os
import subprocess

import pytest

import glyph.improve.execute as ex
from glyph.improve.execute import _looks_test, build_fix_directive, regression_check


# --- test-file recognition must cover every stack Glyph works in ----------------------------------

@pytest.mark.parametrize("path", [
    "tests/test_thing.py", "app/thing_test.py", "src/a.test.ts", "src/a.spec.js",
    "pkg/login_test.go", "src/__tests__/Button.tsx", "spec/models/user_spec.rb",
    "src/test/java/AuthTest.java", "tests/integration/checkout.rs", "app/UserTests.cs",
])
def test_recognises_test_files_across_stacks(path):
    assert _looks_test(path), path


@pytest.mark.parametrize("path", [
    "src/attestation.py", "src/contest/index.ts", "lib/latest.js", "src/protest.go",
])
def test_does_not_mistake_lookalikes_for_tests(path):
    assert not _looks_test(path), path


# --- the oracle: real git, real worktree, no mocking of the dangerous parts -----------------------

def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@pytest.fixture
def repo(tmp_path):
    """A real git repo with a base commit, so worktree behaviour is exercised for real."""
    r = tmp_path / "proj"
    r.mkdir()
    _git("init", "-b", "main", cwd=r)
    _git("config", "user.email", "t@t.t", cwd=r)
    _git("config", "user.name", "t", cwd=r)
    (r / "src").mkdir()
    (r / "src" / "app.py").write_text("def add(a, b):\n    return a - b\n")   # the bug
    (r / "tests").mkdir()
    (r / "tests" / "test_existing.py").write_text("def test_existing():\n    assert True\n")
    _git("add", "-A", cwd=r)
    _git("commit", "-m", "base", cwd=r)
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=r, capture_output=True,
                          text=True).stdout.strip()
    return r, base


async def _runner(cmd, cwd):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return p.stdout


async def test_no_test_added_is_a_hard_no(repo):
    r, base = repo
    res = await regression_check(str(r), base, ["src/app.py"], _runner)
    assert res["ok"] is False and res["verdict"] == "no_test"


async def test_no_test_command_is_unknown_not_a_rejection(repo, monkeypatch):
    """A project with no test runner cannot be judged — it must not be rejected as unproven."""
    r, base = repo
    monkeypatch.setattr(ex, "_test_checks", lambda wd: [])
    res = await regression_check(str(r), base, ["src/app.py", "tests/test_app.py"], _runner)
    assert res["ok"] is True and res["verdict"] == "unknown"


async def test_a_load_bearing_test_is_proven_and_the_tree_is_untouched(repo, monkeypatch):
    r, base = repo
    # the fix + a test that only passes with it (uncommitted, as at real gate time)
    (r / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (r / "tests" / "test_app.py").write_text(
        "import sys; sys.path.insert(0, 'src')\n"
        "from app import add\n"
        "def test_add():\n    assert add(2, 2) == 4\n")
    _git("add", "-A", cwd=r)
    monkeypatch.setattr(ex, "_test_checks", lambda wd: [{"name": "pytest", "cmd": "python -m pytest -q"}])

    res = await regression_check(str(r), base, ["src/app.py", "tests/test_app.py"], _runner)

    assert res["verdict"] == "proven", res
    assert res["ok"] is True
    # the user's working tree still holds the fix — the counterfactual ran elsewhere
    assert (r / "src" / "app.py").read_text() == "def add(a, b):\n    return a + b\n"
    assert (r / "tests" / "test_app.py").exists()


async def test_a_test_that_passes_without_the_fix_is_refused(repo, monkeypatch):
    """The heart of the oracle: a test that stays green without the fix proves nothing."""
    r, base = repo
    (r / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (r / "tests" / "test_app.py").write_text("def test_nothing():\n    assert True\n")
    _git("add", "-A", cwd=r)
    monkeypatch.setattr(ex, "_test_checks", lambda wd: [{"name": "pytest", "cmd": "python -m pytest -q"}])

    res = await regression_check(str(r), base, ["src/app.py", "tests/test_app.py"], _runner)

    assert res["ok"] is False and res["verdict"] == "not_proving"
    assert "WITHOUT the fix" in res["reason"]


async def test_a_fix_that_adds_a_new_file_still_works(repo, monkeypatch):
    """Regression: the earlier in-place design hard-rejected any fix that introduced a new module."""
    r, base = repo
    (r / "src" / "helper.py").write_text("def double(x):\n    return x * 2\n")     # NEW file
    (r / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (r / "tests" / "test_app.py").write_text(
        "import sys; sys.path.insert(0, 'src')\n"
        "from app import add\n"
        "def test_add():\n    assert add(2, 2) == 4\n")
    _git("add", "-A", cwd=r)
    monkeypatch.setattr(ex, "_test_checks", lambda wd: [{"name": "pytest", "cmd": "python -m pytest -q"}])

    res = await regression_check(str(r), base,
                                 ["src/app.py", "src/helper.py", "tests/test_app.py"], _runner)

    assert res["verdict"] == "proven", res
    assert (r / "src" / "helper.py").exists()          # the new file survived


async def test_a_fix_that_deletes_a_file_does_not_lose_work(repo, monkeypatch):
    """Regression: the earlier design resurrected deleted files and left the tree reverted to base."""
    r, base = repo
    (r / "src" / "legacy.py").write_text("x = 1\n")
    _git("add", "-A", cwd=r)
    _git("commit", "-m", "add legacy", cwd=r)
    base2 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=r, capture_output=True,
                           text=True).stdout.strip()
    os.remove(r / "src" / "legacy.py")                 # the fix DELETES it
    (r / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (r / "tests" / "test_app.py").write_text(
        "import sys; sys.path.insert(0, 'src')\n"
        "from app import add\n"
        "def test_add():\n    assert add(2, 2) == 4\n")
    _git("add", "-A", cwd=r)
    monkeypatch.setattr(ex, "_test_checks", lambda wd: [{"name": "pytest", "cmd": "python -m pytest -q"}])

    await regression_check(str(r), base2,
                           ["src/app.py", "src/legacy.py", "tests/test_app.py"], _runner)

    assert not (r / "src" / "legacy.py").exists()      # deletion NOT resurrected
    assert (r / "src" / "app.py").read_text() == "def add(a, b):\n    return a + b\n"   # fix intact


async def test_unattributable_red_is_unknown_not_proof(repo, monkeypatch):
    """A pre-fix tree that fails for its own reasons must not certify a worthless test."""
    r, base = repo
    (r / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n")
    _git("add", "-A", cwd=r)

    async def unrelated_red(_wd):
        return {"passed": False, "output": "ImportError while collecting some_other_module.py"}
    monkeypatch.setattr(ex, "_test_checks", lambda wd: [{"name": "pytest", "cmd": "x"}])
    monkeypatch.setattr(ex, "_run_test_suite", unrelated_red)

    res = await regression_check(str(r), base, ["src/app.py", "tests/test_app.py"], _runner)
    assert res["ok"] is True and res["verdict"] == "unknown"
    assert "can't be judged" in res["reason"]


async def test_worktrees_are_cleaned_up(repo, monkeypatch):
    r, base = repo
    (r / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n")
    _git("add", "-A", cwd=r)
    monkeypatch.setattr(ex, "_test_checks", lambda wd: [{"name": "pytest", "cmd": "python -m pytest -q"}])

    await regression_check(str(r), base, ["src/app.py", "tests/test_app.py"], _runner)

    listed = subprocess.run(["git", "worktree", "list"], cwd=r, capture_output=True, text=True).stdout
    assert "glyph-oracle-" not in listed


# --- the directive actually asks for the red test -------------------------------------------------

def test_issue_directive_demands_a_failing_test_first():
    d = build_fix_directive({"category": "issue", "tier": "subjective", "area": "src",
                             "title": "Signup fails on mobile", "rationale": "taps do nothing"})
    assert "FAILS on the current code" in d
    assert "WITHOUT your fix" in d                 # the model is told how it will be judged


def test_other_subjective_work_still_asks_for_a_proving_test():
    d = build_fix_directive({"category": "design", "tier": "subjective", "area": "ui",
                             "title": "Tighten spacing", "rationale": "", "planned_change": ""})
    assert "FAILS without it" in d
