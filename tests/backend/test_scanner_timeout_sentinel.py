"""A scanner that TIMED OUT must never read as a scanner that found nothing.

`ScanRun`'s ran/failed split exists so `evaluate_fix` can tell "nothing is wrong" apart from
"nothing looked", because it reads the absence of a finding as proof a fix worked. Both docstrings
named "a 120s timeout" as one of the failures the split catches, and neither implementation
delivered it: `_run_command` returned a bare `""` on timeout, `scan()` routed only EXCEPTIONS to
`failed`, so a timed-out scanner landed in `ran` with zero findings and certified work nothing had
inspected. These pin the sentinel that closes it — and, just as importantly, pin that it did not
close it by treating every empty result as a failure, which would put every genuinely clean
scanner into `failed` and make the gate useless in the other direction."""
import asyncio

import pytest

from glyph.improve.sources import TimedOut, scan


@pytest.mark.asyncio
async def test_a_timed_out_scanner_lands_in_failed_not_ran(tmp_path):
    """The gap this closes. A timeout is a scanner that did NOT answer, so the category is
    unverified — exactly like a missing binary, and not at all like a clean result."""
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]")      # ruff's detect() matches
    async def timing_out(argv, cwd):
        return TimedOut()
    run = await scan(str(tmp_path), {"bugfix"}, timing_out)
    assert "bugfix" not in run.ran
    assert "bugfix" in run.failed
    assert "timed out" in run.failed["bugfix"]
    assert run.findings == []


@pytest.mark.asyncio
async def test_a_scanner_whose_real_output_is_empty_still_lands_in_ran(tmp_path):
    """The discriminator, and the reason the fix is a sentinel rather than a falsiness check.

    A plausible wrong fix — `if not stdout: failed` — passes the test above and breaks the gate
    the other way: a scanner that ran to completion and printed nothing is a CLEAN result, and
    marking it unverified would park every clean category in `failed` forever. Only the sentinel
    tells the two apart, because only one of them carries the fact that the process was killed."""
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]")
    async def clean_but_silent(argv, cwd):
        return ""                       # ran, exited, printed nothing
    run = await scan(str(tmp_path), {"bugfix"}, clean_but_silent)
    assert "bugfix" in run.ran
    assert "bugfix" not in run.failed


def test_the_sentinel_is_a_drop_in_for_the_empty_string():
    """Why this is safe to return from the shared `_run_command` that ~40 other call sites use.

    Those callers were written against `-> str` and must not change behaviour at all. Subclassing
    `str` is what buys that: the sentinel is falsy, compares equal to "", and supports every string
    operation, so only code that explicitly asks `isinstance(x, TimedOut)` can see the difference.
    An exception, or a tuple return, would have forced all of them to be audited."""
    t = TimedOut()
    assert t == ""
    assert not t
    assert isinstance(t, str)
    assert t.strip() == "" and (t or "fallback") == "fallback"
    assert "" == t and len(t) == 0
    assert not isinstance("", TimedOut)      # a plain "" must NOT be mistaken for a timeout


@pytest.mark.asyncio
async def test_run_command_returns_the_sentinel_when_the_command_outlives_its_timeout():
    """The production half. `sources.scan()` can only route a timeout it can SEE."""
    from glyph.server import _run_command
    out = await _run_command(["sleep", "5"], "/tmp", timeout=0.2)
    assert isinstance(out, TimedOut)


@pytest.mark.asyncio
async def test_run_command_still_raises_on_a_spawn_failure():
    """Regression pin for a documented prior regression, unpinned until now.

    A missing binary must RAISE so `scan()`'s `except` routes it to `failed`. A revision that ran
    this through a non-raising helper turned "npm is missing" into "dependencies: 0 findings, ran
    successfully" for every caller. Nothing but a falsely-certified fix would have noticed, which
    is precisely why the contract needs a test and not just a docstring."""
    from glyph.server import _run_command
    with pytest.raises(Exception):
        await _run_command(["glyph-no-such-binary-anywhere"], "/tmp", timeout=5)
