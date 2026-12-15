"""A gate layer that ran NOTHING looked exactly like a layer that ran and was green.

`_run_command_checks` returns `{"passed": True}` for an empty check list — deliberately, so a
project that genuinely has no tests is never falsely rejected — and `evaluate_fix` recorded that as
`common["suite"] = True`, byte-identical to a suite that executed and passed. On a real managed
board, 24 fixes were merged into a repository with no detectable test command at all, and every one
of them carried a green suite layer as its evidence.

The permission is right and stays: a vacuous layer must never become a rejection, or every
legitimate fix in a test-less repository is refused. What was wrong is that the state was
INVISIBLE. Same split as `ScanRun.ran` and the `TimedOut` sentinel one layer down: what could not
be checked is carried explicitly instead of inferred from a silence.

Recorded is only half of it. The record exists for the person deciding to merge, so the last section
here follows the count all the way out to the PR body and the issue comment they actually read.
"""
import glyph.improve.execute as ex
from glyph.improve import issues
from glyph.improve.execute import evaluate_fix

#: Real commands, run by the real `_run_command_checks` through a real subprocess. Only DETECTION is
#: injected — patching `_run_test_suite` instead would fake the very thing under test.
_PASS = {"name": "unit tests", "cmd": "exit 0"}
_FAIL = {"name": "unit tests", "cmd": "echo boom; exit 1"}
#: A check the project declares but which carries no command. `_run_command_checks` skips it, so
#: detection says "this repo has a suite" while nothing ran — the one case where the old, derived
#: answer and the observed one disagree.
_BLANK = {"name": "unit tests", "cmd": "   "}


async def _rc(argv, cwd):
    if argv[:2] == ["git", "diff"]:
        return "src/a.ts\n" if "--name-only" in argv else " src/a.ts | 2 +-\n"
    return ""


async def _gate(tmp_path, monkeypatch, *, tests, build=()):
    monkeypatch.setattr(ex, "_test_checks", lambda wd: list(tests))
    monkeypatch.setattr(ex, "_build_checks", lambda wd: list(build))
    p = {"category": "improvement", "tier": "subjective", "area": "src", "title": "t",
         "rationale": "r", "planned_change": "c", "source": {}}
    return await evaluate_fix(str(tmp_path), p, run_command=_rc, base_ref="b", floor_only=True)


# --- the runner itself -------------------------------------------------------------------------

async def test_a_layer_reports_how_many_checks_it_actually_executed(tmp_path):
    res = await ex._run_command_checks(str(tmp_path), [_PASS])
    assert res["passed"] is True
    assert res["ran"] == 1


async def test_a_layer_with_nothing_to_run_passes_but_says_it_ran_nothing(tmp_path):
    res = await ex._run_command_checks(str(tmp_path), [])
    assert res["passed"] is True          # never a false fail — that part was always right
    assert res["ran"] == 0


async def test_a_check_carrying_no_command_did_not_execute(tmp_path):
    """`ran` counts what was LAUNCHED, not what was listed: a declared check with a blank command is
    skipped by the runner, and counting the list would report it as having verified something."""
    res = await ex._run_command_checks(str(tmp_path), [_BLANK])
    assert res["ran"] == 0


async def test_a_failing_check_still_counts_as_having_run(tmp_path):
    """A red layer is the most verified a layer can be. Counting only the checks that PASSED would
    make a failing suite indistinguishable from an absent one — the same collapse, inverted."""
    res = await ex._run_command_checks(str(tmp_path), [_FAIL])
    assert res["passed"] is False
    assert res["ran"] == 1


async def test_a_check_that_could_not_even_spawn_counts_as_having_run(tmp_path, monkeypatch):
    """A fork failure or a timeout REJECTS the fix, so the layer did judge it. Reporting `ran: 0`
    beside `passed: False` would put "nothing ran" next to "and it failed" in the same record."""
    async def boom(*a, **kw):
        raise OSError("cannot fork")
    monkeypatch.setattr("asyncio.create_subprocess_shell", boom)
    res = await ex._run_command_checks(str(tmp_path), [_PASS])
    assert res["passed"] is False
    assert res["ran"] == 1


async def test_the_runner_stops_at_the_first_failure_and_counts_only_what_it_reached(tmp_path):
    res = await ex._run_command_checks(str(tmp_path), [_FAIL, _PASS])
    assert res["ran"] == 1


# --- carried through the gate ------------------------------------------------------------------

async def test_a_suite_that_ran_and_passed(tmp_path, monkeypatch):
    res = await _gate(tmp_path, monkeypatch, tests=[_PASS])
    assert res["passed"] is True
    assert res["checks"]["suite"] is True
    assert res["layers_ran"]["suite"] == 1
    assert "suite" in res["judged_by"]
    assert "unverified" not in res


async def test_a_suite_that_ran_and_failed(tmp_path, monkeypatch):
    res = await _gate(tmp_path, monkeypatch, tests=[_FAIL])
    assert res["passed"] is False
    assert res["checks"]["suite"] is False
    assert res["layers_ran"]["suite"] == 1
    assert "boom" in res["failures"]["suite"]


async def test_a_project_with_no_test_command_records_that_nothing_ran(tmp_path, monkeypatch):
    res = await _gate(tmp_path, monkeypatch, tests=[])
    assert res["checks"]["suite"] is True          # still permitted, still not a rejection
    assert res["layers_ran"]["suite"] == 0


async def test_the_vacuous_pass_is_distinguishable_from_the_real_one(tmp_path, monkeypatch):
    """The whole point. `checks` says exactly the same thing about both, which is why 24 fixes were
    merged on the strength of a suite layer nothing had run."""
    ran = await _gate(tmp_path, monkeypatch, tests=[_PASS])
    none = await _gate(tmp_path, monkeypatch, tests=[])
    assert ran["checks"] == none["checks"]                    # indistinguishable here — as before
    assert ran["layers_ran"] != none["layers_ran"]            # and distinguishable here
    assert none["judged_by"] == []
    assert "nothing could check this automatically" in none["unverified"]


async def test_a_declared_but_unrunnable_suite_does_not_certify_the_fix(tmp_path, monkeypatch):
    """Detection and execution disagree: the repository declares a test check, the runner launches
    nothing. `judged_by` is built from what RAN, so the verdict cannot lean on a suite that didn't."""
    res = await _gate(tmp_path, monkeypatch, tests=[_BLANK])
    assert res["passed"] is True
    assert res["layers_ran"]["suite"] == 0
    assert res["judged_by"] == []
    assert "nothing could check this automatically" in res["unverified"]


async def test_the_build_layer_is_recorded_the_same_way(tmp_path, monkeypatch):
    res = await _gate(tmp_path, monkeypatch, tests=[], build=[_PASS])
    assert res["layers_ran"] == {"suite": 0, "build": 1}
    assert res["judged_by"] == ["build"]


async def test_the_persisted_gate_summary_keeps_the_count(tmp_path, monkeypatch):
    """`gate_summary` is what the board and a later retry read; a count dropped there is a count the
    human reviewing the branch never sees."""
    res = await _gate(tmp_path, monkeypatch, tests=[])
    assert ex.gate_summary(res)["layers_ran"] == {"suite": 0, "build": 0}


# --- what a human is actually shown --------------------------------------------------------------
# The count above is only worth recording if it reaches the person deciding to merge. These go end to
# end through the REAL pipeline — evaluate_fix → gate_summary → the formatter — because a hand-built
# `last_gate` dict would prove the formatter reads a key I wrote in the same file, not that the gate
# ever puts it there.

async def _delivered(tmp_path, monkeypatch, **kw):
    """A proposal carrying the persisted summary of a real gate run, as `deliver` leaves it."""
    res = await _gate(tmp_path, monkeypatch, **kw)
    return {"category": "improvement", "tier": "subjective", "area": "src",
            "title": "tidy the header", "rationale": "r", "planned_change": "c",
            "source": {"last_gate": ex.gate_summary(res)}}, res


async def test_the_pr_body_does_not_tick_a_layer_that_launched_nothing(tmp_path, monkeypatch):
    """The ticks are the evidence a reviewer merges on. "✅ suite" for a suite that never existed is
    the same lie the gate record used to tell, one layer further out — and this is the layer a human
    reads."""
    p, _ = await _delivered(tmp_path, monkeypatch, tests=[])
    body = issues.format_pr(p)[1]
    assert "✅ suite" not in body
    assert "✅ build" not in body
    assert "nothing to run" in body


async def test_the_pr_body_says_outright_that_nothing_verified_the_fix(tmp_path, monkeypatch):
    p, res = await _delivered(tmp_path, monkeypatch, tests=[])
    body = issues.format_pr(p)[1]
    assert "nothing could check this automatically" in body
    assert res["unverified"][:40] in body        # the gate's own words, not a paraphrase


async def test_a_layer_that_really_ran_still_gets_its_tick(tmp_path, monkeypatch):
    """The other half: a real green suite must keep reading as one, or the fix trades a false pass
    for a false doubt on every honest repository."""
    p, _ = await _delivered(tmp_path, monkeypatch, tests=[_PASS], build=[_PASS])
    body = issues.format_pr(p)[1]
    assert "✅ suite" in body
    assert "✅ build" in body
    assert "nothing to run" not in body
    assert "nothing could check this automatically" not in body


async def test_a_failing_layer_is_still_shown_as_failed(tmp_path, monkeypatch):
    p, _ = await _delivered(tmp_path, monkeypatch, tests=[_FAIL])
    assert "❌ suite" in issues.format_pr(p)[1]


async def test_the_delivered_comment_does_not_claim_a_verification_that_never_happened(
        tmp_path, monkeypatch):
    """Posted on the issue the moment a fix lands. It opened "Glyph built and verified a fix for
    this" above three green ticks for a repository with no test command and no build command."""
    p, _ = await _delivered(tmp_path, monkeypatch, tests=[])
    comment = issues.delivered_comment(p, branch="improve/autopilot")
    assert "verified" not in comment.split("\n")[0].lower()
    assert "nothing could check this automatically" in comment
    assert "✅ suite" not in comment


async def test_the_delivered_comment_still_reports_a_verification_that_did_happen(
        tmp_path, monkeypatch):
    p, _ = await _delivered(tmp_path, monkeypatch, tests=[_PASS])
    comment = issues.delivered_comment(p, branch="improve/autopilot")
    assert "verified" in comment.split("\n")[0].lower()
    assert "✅ suite" in comment


async def test_a_declared_but_unrunnable_suite_is_not_ticked_either(tmp_path, monkeypatch):
    """The case detection alone gets wrong: the repository declares a test check, the runner launches
    nothing. Detection would tick it; the observed count does not."""
    p, _ = await _delivered(tmp_path, monkeypatch, tests=[_BLANK])
    assert "✅ suite" not in issues.format_pr(p)[1]


def test_a_gate_recorded_before_the_count_existed_renders_as_it_always_did():
    """Proposals already on disk carry a `last_gate` with no `layers_ran`. An absent measurement must
    change nothing — the same rule `_layer_ran` follows — or every historical row grows a caveat
    nobody measured."""
    old = {"category": "improvement", "area": "src", "title": "t", "rationale": "r",
           "source": {"last_gate": {"checks": {"suite": True, "build": True}}}}
    body = issues.format_pr(old)[1]
    assert "✅ suite" in body
    assert "nothing to run" not in body


async def test_the_one_line_verdict_does_not_read_as_a_clean_result(tmp_path, monkeypatch):
    """`reason` is the headline — the board row and the top of the PR body both print it, above the
    layer list. "built and boots — ready for your review" is written for the case where those layers
    ran; over a repository with neither a test nor a build command it is a claim, and the ⚪ marks
    below it do not undo a sentence read first."""
    none = await _gate(tmp_path, monkeypatch, tests=[])
    assert "nothing could check" in none["reason"].lower()
    ran = await _gate(tmp_path, monkeypatch, tests=[_PASS], build=[_PASS])
    assert "nothing could check" not in ran["reason"].lower()


def test_a_failing_layer_is_never_softened_into_nothing_ran():
    """`_gate_lines` on its own, with a gate record the pipeline cannot currently produce: every
    failure path in `_run_command_checks` counts the check it was on, so `ran: 0` beside a red layer
    takes a hand-built dict to reach. Guarded anyway, and asserted here because the docstring claims
    it — a ❌ is a REJECTION, and redrawing it as "nothing to run" would hide the one verdict a
    human must not miss. Without this the guard is an untested claim: dropping it leaves the whole
    3694-test suite green."""
    assert issues._gate_lines({"checks": {"suite": False},
                               "layers_ran": {"suite": 0}}) == ["- ❌ suite"]
