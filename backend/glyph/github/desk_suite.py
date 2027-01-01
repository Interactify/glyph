"""The gate before a merge: what passed on the branch must still pass with the fix.

Code decides, not a model. Every check the repository declares runs in a scratch tree of the fix; one
that does not pass there runs on the branch too, and the failing TESTS are compared by name — so a
branch that already has failures can still tell a new one apart. Three answers:

    broken    the fix fails something the branch passes → back to the Worker, with the names
    untested  a test suite gave no result to compare    → a person merges; it is never read as a pass
    neither   nothing new fails

31/12: the gate this replaces skipped every check that did not pass on the branch. Glyph's own suite
timed out or could not start there, so 19 fixes were merged with nothing compared, and one of them
broke four tests."""
from __future__ import annotations

import asyncio
import os
import re
import shlex
from dataclasses import dataclass

from glyph.github.desk_policy import categories
from glyph.github.desk_proof import (_all_checks, _drop_scratch, _resolve_check_cmd, _scratch, _take, changed_files)
from glyph.github.desk_recipe import build, env_at

#: A whole suite, not one check: Glyph's own takes ~8 minutes on one core.
SUITE_TIMEOUT_S = int(os.environ.get("GLYPH_SUITE_TIMEOUT_S", "1200"))
#: The checks whose silence matters. A lint that cannot run says nothing about whether the code works.
_TEST_CHECKS = {"npm test", "npm test:all", "npm verify:all", "npm verify", "npm tests", "pytest", "pest tests",
                "phpunit tests", "artisan test"}
_MAX_NAMED = 20

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_FAILING = (re.compile(r"^(?:FAILED|ERROR)\s+(\S+?\.py(?:::.*?)?)(?:\s+-\s+(?![^\[]*\]).*)?$"),   # pytest
            re.compile(r"^\s*(?:FAIL|×|✕|✗|●)\s+(.+?)(?:\s+\(?[\d.]+\s*m?s\)?)?$"),                # vitest, jest
            re.compile(r"^\d+\)\s+(\S+::\S.*)$"),                                                  # phpunit
            re.compile(r"^\s*not ok \d+ - (.+)$"))                                                 # TAP, node --test


@dataclass
class SuiteResult:
    broken: str = ""
    untested: str = ""


@dataclass
class _Run:
    code: int | None            # None: timed out
    output: str = ""

    @property
    def passed(self) -> bool:
        return self.code == 0

    @property
    def tail(self) -> str:
        return self.output.strip()[-1200:]


def failing_tests(output: str) -> set[str]:
    """The tests a runner's output names as failing."""
    names = set()
    for line in _ANSI.sub("", output or "").splitlines():
        for rx in _FAILING:
            m = rx.match(line.rstrip())
            if m:
                names.add(m.group(1).strip())
                break
    return names


def _base_name(check: dict) -> str:
    return (check.get("name") or "").split(" (", 1)[0]


def _comparable(check: dict, run: _Run) -> bool:
    """Did the run get through its tests, so that its failures are ALL its failures? pytest says so
    itself: 1 is "tests failed"; 2–5 are "interrupted", "could not start", "nothing collected"."""
    if run.code is None:
        return False
    if run.passed:
        return True
    if _base_name(check) == "pytest" and run.code != 1:
        return False
    return bool(failing_tests(run.output))


#: (copy without its --fix-N, sha, check) → the branch's result. Rounds of a fix share their base.
_BASE_RESULTS: dict[tuple[str, str, str], _Run] = {}


async def _run(path: str, sha: str, check: dict, *, overlay: dict[str, str], run, only: set[str] | None = None) -> _Run | None:
    """`check` in a scratch tree of `sha`; None when the tree does not have it."""
    where = await _scratch(path, sha)
    try:
        await _take(where, overlay)
        chosen = next((c for c in _all_checks(where, include_build=True) if c["name"] == check["name"]), None)
        if chosen is None:
            return None
        cmd = _resolve_check_cmd(where, chosen["name"], chosen["cmd"])
        env = env_at(path, where)
        if _base_name(chosen) == "pytest":
            cmd += " -rfE"
            if only:
                cmd += " " + shlex.join(sorted(only))
            elif _has_xdist(env):
                cmd += " -n auto"
        try:
            async with asyncio.timeout(SUITE_TIMEOUT_S):
                code, output = await build(where, path, run)
                if code == 0:
                    code, output = await (run(cmd, cwd=where, env=env) if env else run(cmd, cwd=where))
                elif _base_name(chosen) == "pytest":
                    code = 2                          # not "tests failed": they never ran
        except TimeoutError:
            return _Run(None, f"did not finish in {SUITE_TIMEOUT_S}s")
        output = output or ""
        for folder in (where, os.path.realpath(where), path, os.path.realpath(path)):
            output = output.replace(folder + "/", "").replace(folder, ".")     # it may be posted in the issue
        return _Run(code, output)
    finally:
        await _drop_scratch(path, where)


def _has_xdist(env: dict[str, str]) -> bool:
    import glob
    import shutil
    exe = shutil.which("pytest", path=env["PATH"]) if env else None
    return bool(exe and glob.glob(os.path.join(os.path.dirname(os.path.dirname(exe)),
                                               "lib", "python*", "site-packages", "xdist")))


async def regressions(path: str, base: str, head: str, *, run=None) -> SuiteResult:
    """What the fix (`head`) breaks that worked on the branch (`base`). Check definitions come from
    `base`, so a fix cannot pass by rewriting what a check runs."""
    if run is None:
        from glyph.tools.captured import run_shell_captured as run
    changed = await changed_files(path, base, head)
    definitions = {f: base for f in changed if "check-definition" in categories([f])}
    untested = []
    for check in _all_checks(path, include_build=True):
        name = check["name"]
        after = await _run(path, head, check, overlay=definitions, run=run)
        if after is None or after.passed:
            continue
        key = (path.split("--fix-", 1)[0], base, name)
        before = _BASE_RESULTS.get(key) or await _run(path, base, check, overlay={}, run=run)
        if before is None:
            continue
        if before.code is not None:                      # a timeout may be the machine's: ask again
            _BASE_RESULTS[key] = before
        if not _comparable(check, before):
            if before.code is None or _base_name(check) in _TEST_CHECKS:
                why = before.output if before.code is None else f"gave no result on the branch: {before.tail[-400:]}"
                untested.append(f"`{name}` {why}")
            continue
        if after.code is None:
            return SuiteResult(broken=f"`{name}` finishes on the branch and did not finish with the fix.")
        if not _comparable(check, after):
            return SuiteResult(broken=f"`{name}` gets through on the branch and fails with the fix.\n\n{after.tail}")
        new = failing_tests(after.output) - failing_tests(before.output)
        if new:
            new, shown_run = await _confirmed(path, base, head, check, new, definitions, run)
        if new:
            shown = "\n".join(f"- {t}" for t in sorted(new)[:_MAX_NAMED])
            more = f"\n- and {len(new) - _MAX_NAMED} more" if len(new) > _MAX_NAMED else ""
            return SuiteResult(broken=f"These pass on the branch and fail with the fix (`{name}`):\n{shown}{more}"
                                      f"\n\n{shown_run.tail}")
    return SuiteResult(untested="; ".join(untested))


async def _confirmed(path, base, head, check, new: set[str], definitions, run) -> tuple[set[str], _Run]:
    """`new`, less what fails only sometimes: it must fail again with the fix, and not on the branch.
    Also the run that shows it — for pytest the suspects alone, without the branch's own failures."""
    only = new if _base_name(check) == "pytest" else None
    again = await _run(path, head, check, overlay=definitions, run=run, only=only)
    if again is None or again.passed:
        return set(), _Run(0)
    if _comparable(check, again):
        new = new & failing_tests(again.output)
    if new and only:
        before = await _run(path, base, check, overlay={}, run=run, only=new)
        if before is not None and _comparable(check, before):
            new = new - failing_tests(before.output)
    return new, again
