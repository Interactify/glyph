"""The gate before a merge: what passed on the branch must still pass with the fix.

31/12: 19 fixes went into beta past a gate that never once compared anything — a check that failed or
timed out on the branch was skipped, and Glyph's own suite did both. One of the 19 broke four tests.
Real git in tmp_path; the runner is a fake that reads the tree it is run in."""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from glyph.github import desk_suite
from glyph.github.desk_suite import failing_tests, regressions


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(cwd), *args],
                          capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture(autouse=True)
def no_cache():
    desk_suite._BASE_RESULTS.clear()


@pytest.fixture
def repo(tmp_path):
    """`base` and `head` commits of a Python repository; the tree's own `result` file says which run it is."""
    r = tmp_path / "copy"
    (r / "tests").mkdir(parents=True)
    (r / "tests" / "test_a.py").write_text("def test_a(): pass\n")
    (r / "side").write_text("base")
    _git(tmp_path, "init", "-q", str(r))
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    base = _git(r, "rev-parse", "HEAD")
    (r / "side").write_text("head")
    _git(r, "commit", "-qam", "fix")
    return str(r), base, _git(r, "rev-parse", "HEAD")


def pytest_out(*failed):
    lines = "\n".join(f"FAILED {f} - AssertionError: no" for f in failed)
    return (1 if failed else 0), f"...\n{lines}\n{len(failed)} failed, 9 passed in 1s"


class Runner:
    """Answers per side: a list is used up run by run, its last entry repeating."""
    def __init__(self, **answers):
        self.answers, self.calls = answers, []

    async def __call__(self, cmd, cwd=None, env=None):
        side = (Path(cwd) / "side").read_text()
        self.calls.append((side, cmd))
        mine = self.answers[side]
        got = mine.pop(0) if len(mine) > 1 else mine[0]
        if got == "hang":
            await asyncio.sleep(30)
        return got


OLD, NEW = "tests/test_a.py::test_old", "tests/test_a.py::test_new[a b]"


async def test_a_new_failure_blocks_even_when_the_branch_already_fails(repo):
    run = Runner(base=[pytest_out(OLD), pytest_out()], head=[pytest_out(OLD, NEW), pytest_out(NEW)])
    got = await regressions(*repo, run=run)
    assert NEW in got.broken and OLD not in got.broken and not got.untested


async def test_failures_the_branch_already_has_do_not_block(repo):
    got = await regressions(*repo, run=Runner(base=[pytest_out(OLD)], head=[pytest_out(OLD)]))
    assert not got.broken and not got.untested


async def test_a_flake_does_not_block(repo):
    run = Runner(base=[pytest_out()], head=[pytest_out(NEW), pytest_out()])
    got = await regressions(*repo, run=run)
    assert not got.broken and not got.untested
    side, again = run.calls[-1]
    assert side == "head" and "test_new[a b]" in again and "test_old" not in again   # only the suspects rerun


async def test_a_test_that_also_fails_on_the_branch_when_rerun_is_not_the_fixs(repo):
    run = Runner(base=[pytest_out(OLD), pytest_out(NEW)], head=[pytest_out(OLD, NEW), pytest_out(NEW)])
    got = await regressions(*repo, run=run)
    assert not got.broken and not got.untested


async def test_a_passing_suite_needs_no_run_of_the_branch(repo):
    run = Runner(base=["never"], head=[pytest_out()])
    got = await regressions(*repo, run=run)
    assert not got.broken and not got.untested and [s for s, _c in run.calls] == ["head"]


async def test_a_suite_that_times_out_is_untested_not_passed(repo, monkeypatch):
    monkeypatch.setattr(desk_suite, "SUITE_TIMEOUT_S", 0.2)
    got = await regressions(*repo, run=Runner(base=["hang"], head=["hang"]))
    assert "pytest" in got.untested and not got.broken


async def test_a_fix_that_makes_a_finishing_suite_hang_is_broken(repo, monkeypatch):
    monkeypatch.setattr(desk_suite, "SUITE_TIMEOUT_S", 0.5)
    got = await regressions(*repo, run=Runner(base=[pytest_out(OLD)], head=["hang"]))
    assert "did not finish" in got.broken


async def test_a_suite_that_cannot_start_on_either_side_is_untested(repo):
    """Glyph's own copies: pytest died in 0.05 s on "No module named 'glyph'" and that read as fine."""
    dead = (2, "ERROR tests/backend - ModuleNotFoundError: No module named 'glyph'\nInterrupted: 1 error")
    got = await regressions(*repo, run=Runner(base=[dead], head=[dead]))
    assert "pytest" in got.untested and "No module named 'glyph'" in got.untested and not got.broken


async def test_a_fix_that_stops_the_suite_from_starting_is_broken(repo):
    dead = (2, "ERROR tests/test_a.py - SyntaxError\nInterrupted: 1 error during collection")
    got = await regressions(*repo, run=Runner(base=[pytest_out(OLD)], head=[dead]))
    assert "SyntaxError" in got.broken


async def test_what_goes_in_the_issue_names_no_folder_of_this_machine(repo):
    """`broken` is posted on GitHub; pytest prints the absolute path of the tree it ran in."""
    async def run(cmd, cwd=None):
        if (Path(cwd) / "side").read_text() == "base":
            return pytest_out()
        return 1, f"{cwd}/tests/test_a.py:3: AssertionError\n{repo[0]}/x.py\n{pytest_out(NEW)[1]}"
    got = await regressions(*repo, run=run)
    assert "tests/test_a.py:3" in got.broken and str(Path(repo[0]).parent) not in got.broken


async def test_the_branchs_result_is_kept_for_the_next_round(repo):
    run = Runner(base=[pytest_out(OLD)], head=[pytest_out(OLD)])
    await regressions(*repo, run=run)
    await regressions(*repo, run=run)
    assert [s for s, _c in run.calls].count("base") == 1


async def test_a_lint_that_already_fails_on_the_branch_neither_blocks_nor_waits(tmp_path):
    import json
    r = tmp_path / "copy"
    r.mkdir()
    (r / "package.json").write_text(json.dumps({"scripts": {"lint": "eslint ."}}))
    (r / "side").write_text("base")
    _git(tmp_path, "init", "-q", str(r))
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    base = _git(r, "rev-parse", "HEAD")
    (r / "side").write_text("head")
    _git(r, "commit", "-qam", "fix")
    got = await regressions(str(r), base, "HEAD", run=Runner(base=[(1, "12 problems")], head=[(1, "12 problems")]))
    assert not got.broken and not got.untested


async def test_the_suite_runs_in_parallel_when_the_project_can(repo):
    from glyph.github.desk_recipe import Recipe, install
    path = Path(repo[0])
    await install(str(path), Recipe(path=[".venv/bin"], install=[{"cmd": (
        "mkdir -p .venv/bin && printf '#!/bin/sh\\n' > .venv/bin/pytest && chmod +x .venv/bin/pytest")}]))
    run = Runner(head=[pytest_out()])
    await regressions(*repo, run=run)
    assert "-n auto" not in run.calls[-1][1]
    (path / ".venv" / "lib" / "python3.12" / "site-packages" / "xdist").mkdir(parents=True)
    await regressions(*repo, run=run)
    assert "-n auto" in run.calls[-1][1]


@pytest.mark.parametrize("output,names", [
    ("FAILED tests/a.py::test_x[1 - b] - assert\nERROR tests/b.py::test_y - boom", {"tests/a.py::test_x[1 - b]", "tests/b.py::test_y"}),
    (" FAIL  src/a.test.ts > suite > works\n   × works 12ms", {"src/a.test.ts > suite > works", "works"}),
    ("FAIL src/a.test.js (5.1 s)\n  ● suite › works", {"src/a.test.js", "suite › works"}),
    ("1) Tests\\Unit\\ATest::testWorks\nFailed asserting", {"Tests\\Unit\\ATest::testWorks"}),
    ("\x1b[31mFAILED\x1b[0m tests/a.py::test_x", {"tests/a.py::test_x"}),
    ("all good", set()),
])
def test_failing_tests_are_read_off_the_runners_output(output, names):
    assert failing_tests(output) == names


async def test_the_scratch_trees_own_code_is_what_pytest_imports(tmp_path):
    """A linked `.venv` holds an editable install of the COPY, i.e. the fix: without the scratch tree
    first on the path, the branch's side would run the fix's code and nothing could ever differ."""
    from glyph.github.desk_proof import _resolve_check_cmd
    (tmp_path / "backend" / "src").mkdir(parents=True)
    (tmp_path / "backend" / "pyproject.toml").write_text("[project]\nname='x'\n")
    cmd = _resolve_check_cmd(str(tmp_path), "pytest", "pytest -q")
    assert f"PYTHONPATH={tmp_path}/backend/src:{tmp_path}/backend" in cmd
