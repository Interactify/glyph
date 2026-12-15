"""From a recording to a PHPUnit test the project owns — and the two gates that make that safe.

Everything here is about refusing to hand a human something that was not measured. The emitter is
pure, so most of this file is "what does it decline to say"; the validator is the part that RUNS the
candidates, and it is exercised through an injected runner that writes JUnit XML the way PHPUnit
does, so the parsing, the falsification and the cleanup are all real while Docker is not.

The plausible wrong implementation each test kills is named in its own docstring. They were not
guessed: a naive emitter/validator was written first and run against this file, and every failure
quoted below is one that actually appeared."""
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from glyph.observe.generate import (Validated, cannot_emit, emit_phpunit, method_name,
                                    validated_phpunit)
from glyph.observe.stable import Fact


def fact(url="/app", status=200, method="GET", shape="empty", kind="response",
         resource_type="document") -> Fact:
    return Fact(method=method, url_pattern=url, status=status, body_shape=shape, kind=kind,
                resource_type=resource_type)


def junit(results: dict[str, str], classname: str = "Tests\\Feature\\ObservedTest") -> str:
    """PHPUnit's own `--log-junit` shape: one `<testcase>` per method, a child element when it did
    not pass. `pass`/`fail`/`error`/`skip` — the last two exist because a test that threw and a test
    that was skipped both assert nothing, and a reader of `<failure>` alone counts them as green."""
    cases = []
    for name, outcome in results.items():
        child = {"pass": "", "fail": '<failure type="X">assertion</failure>',
                 "error": '<error type="BadMethodCallException">Method does not exist.</error>',
                 "skip": "<skipped/>"}[outcome]
        cases.append(f'<testcase name="{name}" class="{classname}" file="x.php">{child}</testcase>')
    return ('<?xml version="1.0" encoding="UTF-8"?><testsuites><testsuite name="s">'
            + "".join(cases) + "</testsuite></testsuites>")


class Runner:
    """A stand-in for the project's own test command.

    It reads the file the validator wrote and writes the JUnit log the validator will read, which is
    the whole contract between them — so a validator that never wrote the file, wrote the wrong one,
    or asked PHPUnit for no log at all fails here rather than passing on a fake green."""

    def __init__(self, *passes: dict[str, str]):
        self.passes = list(passes)
        self.cmds: list[str] = []
        self.wrote: list[str] = []          # the source on disk at each run
        self.junit_missing = False

    async def __call__(self, cmd: str, cwd: str) -> tuple[int, str]:
        self.cmds.append(cmd)
        # `--log-junit <path> <path>` — both repo-relative, so the same string works on the host and
        # inside a container whose working directory is the mounted repo.
        parts = cmd.split()
        junit_rel, file_rel = parts[parts.index("--log-junit") + 1], parts[-1]
        self.wrote.append((Path(cwd) / file_rel).read_text(encoding="utf-8"))
        if self.junit_missing:
            return 1, "PHP Parse error"
        results = self.passes.pop(0) if self.passes else {}
        (Path(cwd) / junit_rel).write_text(junit(results), encoding="utf-8")
        return (0 if all(v == "pass" for v in results.values()) else 1), "ran"


@pytest.fixture
def project(tmp_path):
    (tmp_path / "tests" / "Feature").mkdir(parents=True)
    return tmp_path


# --------------------------------------------------------------------------- the pure emitter

def test_a_route_whose_id_was_stripped_is_not_emitted():
    """`url_pattern` is value-free by construction — `/companies/4711/logo.png` was recorded as
    `/companies/{}/logo.png` and the 4711 is GONE. The plausible wrong emitter interpolates the
    pattern straight into the request, and `$this->get('/companies/{}/logo.png')` asks for a path
    the app has never served: it goes green on a 404 that means nothing.

    KILLER against an emitter with no such refusal: `AssertionError: assert '{}' in ''` —
    `where '' = cannot_emit(Fact(..., url_pattern='/companies/{}/coloplast.png', ...))`, and the
    method was emitted."""
    f = fact(url="/companies/{}/coloplast.png", status=404, resource_type="image")
    assert "{}" in cannot_emit(f)
    assert emit_phpunit([f], class_name="ObservedTest") == ""


def test_a_request_that_carried_a_body_is_not_emitted():
    """`POST /oauth/token` is in the recording and its body is not: `Fact` keeps the method, the
    route, the status and the response's shape, and nothing about what was SENT. A POST replayed
    with no body is a different request, so whatever it answers is not what was observed."""
    f = fact(url="/oauth/token", status=200, method="POST", resource_type="xhr")
    assert "POST" in cannot_emit(f)
    assert emit_phpunit([f], class_name="ObservedTest") == ""


def test_a_script_error_is_not_emitted_as_a_request():
    """A `console-error` fact has status 0 and no method — it is a thing the page DID, not a request
    a test can make. The naive emitter treats every fact as an HTTP call and emits
    `$this->get('/app')->assertStatus(0)`, which can never pass.

    KILLER against letting the blank method refuse it instead (which a `kind != "response"` clause
    deleted as "redundant" would): `assert 'console-error' in 'a bodyless request was recorded
    without the body it carried, so replaying it would not be the request that was observed'` —
    still refused, but for the wrong reason, and a reader is told nothing about what it was."""
    f = fact(url="/app", status=0, method="", kind="console-error", resource_type="")
    assert "console-error" in cannot_emit(f)     # refused for BEING one, not for its blank method
    assert emit_phpunit([f], class_name="ObservedTest") == ""


def test_a_route_that_would_break_out_of_the_php_string_is_not_emitted():
    """The route came off the network and ends up inside `$this->get('…')` in a source file. A
    quote in it closes the literal and whatever follows is code. `canon_path` has already stripped
    the query and the fragment, so this is a belt — but the belt is the difference between a
    generated file and a generated file somebody else's request decides the contents of.

    KILLER: with `_SAFE_PATH` disabled, `assert cannot_emit(f)` failed with `assert ''`, and the
    emitter produced, verbatim, `$this->get('/x'); system('rm -rf /'); //')->assertStatus(200);`."""
    f = fact(url="/x'); system('rm -rf /'); //", status=200)
    assert cannot_emit(f)
    assert emit_phpunit([f], class_name="ObservedTest") == ""
    src = emit_phpunit([f, fact(url="/app")], class_name="ObservedTest")
    assert "system(" not in src and src.count("public function test") == 1


def test_nothing_emittable_produces_no_file_at_all():
    """An empty class is not a smaller answer, it is a wrong one: it compiles, it runs, it reports a
    green test class containing nothing. `""` is what the caller must get so it can say so."""
    assert emit_phpunit([], class_name="ObservedTest") == ""
    assert emit_phpunit([fact(url="/x/{}", status=200)], class_name="ObservedTest") == ""


def test_the_asserted_status_is_the_one_that_was_recorded():
    """KILLER against an emitter that hardcodes 200 (the naive one did): `assert 'assertStatus(404)'
    in "...public function test_get_missing_png_answers_404(): void { $this->get('/missing.png')
    ->assertStatus(200); }..."`."""
    src = emit_phpunit([fact(url="/missing.png", status=404, resource_type="image")],
                       class_name="ObservedTest")
    assert "assertStatus(404)" in src
    assert "assertStatus(200)" not in src


def test_two_facts_that_differ_only_in_the_body_shape_become_one_method():
    """`/_debugbar/open` was recorded twice — once with a body the reducer read and once without —
    so two Facts carry the same request and the same status. The emitter asserts the status, so
    those are the same test twice, and PHP does not allow a class to declare one method name twice:
    the naive emitter's output is a fatal error before a single assertion runs."""
    src = emit_phpunit([fact(url="/_debugbar/open", shape="empty", resource_type="xhr"),
                        fact(url="/_debugbar/open", shape="text", resource_type="xhr")],
                       class_name="ObservedTest")
    name = method_name(fact(url="/_debugbar/open", resource_type="xhr"))
    assert src.count(f"function {name}(") == 1
    assert src.count("public function test") == 1


def test_the_emitted_class_is_a_php_test_class_the_project_can_own():
    src = emit_phpunit([fact()], class_name="ObservedPickAClientTest", journey="pick-a-client")
    assert src.startswith("<?php\n")
    assert "namespace Tests\\Feature;" in src
    assert "use Tests\\TestCase;" in src
    assert "class ObservedPickAClientTest extends TestCase" in src
    assert "pick-a-client" in src            # the evidence the file exists because of
    assert "$this->get('/app')" in src


def test_falsifying_changes_the_expectation_and_nothing_else():
    """The falsified run has to be the SAME test with a different expectation, or the comparison is
    not a falsification at all. Two things must hold: the request is untouched (otherwise a mutant
    that passes says nothing about the original), and the method names are identical (the validator
    maps JUnit rows back to facts by name, so a renamed method silently drops every candidate).

    KILLER against `FALSE_STATUS = 200` — a "falsification" that asks for a status the app really
    does give: `assert good != bad` failed with the two sources byte-identical, so the second run
    would have been the same measurement twice."""
    facts = [fact(url="/app", status=200), fact(url="/gone", status=404, resource_type="image")]
    good = emit_phpunit(facts, class_name="ObservedTest")
    bad = emit_phpunit(facts, class_name="ObservedTest", falsify=True)
    assert good != bad
    for f in facts:
        assert f"function {method_name(f)}(" in bad
        assert f"$this->get('{f.url_pattern}')" in bad
        assert f"assertStatus({f.status})" not in bad


# --------------------------------------------------------------------------- the validator

async def test_a_candidate_that_passes_and_dies_when_falsified_is_offered(project):
    """The whole point, end to end: emitted, run green, run again with a wrong expectation, red.
    Only then is it source a human is shown."""
    f = fact(url="/app", status=200)
    name = method_name(f)
    runner = Runner({name: "pass"}, {name: "fail"})
    got = await validated_phpunit([f], root=project, cmd="phpunit", class_name="ObservedTest",
                                  run=runner)
    assert got.emitted == 1 and got.passed == 1
    assert [x.url_pattern for x in got.kept] == ["/app"]
    assert "$this->get('/app')" in got.source and "assertStatus(200)" in got.source
    assert got.dropped == {}


async def test_a_candidate_that_errors_in_the_suite_is_never_offered(project):
    """The reason this gate exists at all. A generated test that called `$route->getUri()` threw
    `BadMethodCallException` before reaching an assertion and was merged as a delivered fix.

    KILLER against a validator that reads `<failure>` only: with the JUnit row an `<error>`,
    `assert got.emitted == 1 and got.passed == 0` failed with `assert (1 == 1 and 1 == 0)` —
    `.passed` was 1, the thrown exception counted as green."""
    f = fact(url="/app", status=200)
    runner = Runner({method_name(f): "error"})
    got = await validated_phpunit([f], root=project, cmd="phpunit", run=runner)
    assert got.emitted == 1 and got.passed == 0
    assert got.kept == [] and got.source == ""
    assert "did not pass" in got.dropped[method_name(f)]
    assert len(runner.cmds) == 1        # nothing survived, so there was nothing to falsify


async def test_a_candidate_that_was_skipped_is_never_offered(project):
    """A skipped test asserts nothing and PHPUnit still exits 0. Counting it as passed offers a
    human a test that has never run."""
    f = fact(url="/app", status=200)
    runner = Runner({method_name(f): "skip"})
    got = await validated_phpunit([f], root=project, cmd="phpunit", run=runner)
    assert got.kept == [] and got.passed == 0


async def test_a_candidate_that_survives_its_own_falsification_is_dropped_as_vacuous(project):
    """`test_honesty.py`'s idea in the runtime: a test that passes may still assert nothing. If it
    is STILL green once the expectation is something the app does not produce, it proves nothing.

    KILLER against a validator that skips the second run: with the falsify pass removed,
    `assert got.kept == []` failed with `Left contains one more item: Fact(method='GET',
    url_pattern='/app', status=200, ...)` — the vacuous candidate was offered."""
    f = fact(url="/app", status=200)
    name = method_name(f)
    runner = Runner({name: "pass"}, {name: "pass"})       # green even when asked for a wrong status
    got = await validated_phpunit([f], root=project, cmd="phpunit", run=runner)
    assert got.emitted == 1 and got.passed == 1
    assert got.kept == [] and got.source == ""
    assert "vacuous" in got.dropped[name]
    assert len(runner.cmds) == 2


async def test_only_the_candidates_that_survived_are_in_the_offered_source(project):
    """A mixed run is where a validator that returns the ORIGINAL source quietly hands over the
    candidate it just watched fail."""
    ok, bad, vacuous = (fact(url="/app", status=200), fact(url="/css/app.css", status=200),
                        fact(url="/js/app.js", status=200))
    names = [method_name(f) for f in (ok, bad, vacuous)]
    runner = Runner({names[0]: "pass", names[1]: "fail", names[2]: "pass"},
                    {names[0]: "fail", names[2]: "pass"})
    got = await validated_phpunit([ok, bad, vacuous], root=project, cmd="phpunit", run=runner)
    assert got.emitted == 3 and got.passed == 2
    assert [f.url_pattern for f in got.kept] == ["/app"]
    assert "$this->get('/app')" in got.source
    assert "/css/app.css" not in got.source and "/js/app.js" not in got.source


async def test_a_suite_that_produced_no_log_keeps_nothing(project):
    """A PHP parse error takes the whole class down before PHPUnit writes a row, so the log is
    missing entirely. "No failures were reported" and "nothing was measured" are the same empty
    file, and reading the first out of it offers a class that never compiled.

    KILLER against `results.get(name, True)`: with the log absent, `assert got.kept == []` failed
    with `[Fact(...)]` — every candidate was offered on the strength of no evidence at all."""
    f = fact(url="/app", status=200)
    runner = Runner()
    runner.junit_missing = True
    got = await validated_phpunit([f], root=project, cmd="phpunit", run=runner)
    assert got.kept == [] and got.source == ""
    assert "no log" in got.reason and "measured" in got.reason


async def test_the_source_that_is_offered_is_the_source_that_ran(project):
    """The file is written at the path and under the class name the project would own, so what was
    measured is byte-identical to what is handed over — not a re-render in a different namespace.

    KILLER against a validator that measures under a throwaway class name:
    `assert 'tests/Feature/ObservedPickAClientTest.php' in 'phpunit --log-junit
    tests/Feature/GlyphTmpTest.junit.xml tests/Feature/GlyphTmpTest.php'`."""
    f = fact(url="/app", status=200)
    name = method_name(f)
    runner = Runner({name: "pass"}, {name: "fail"})
    got = await validated_phpunit([f], root=project, cmd="phpunit",
                                  class_name="ObservedPickAClientTest", run=runner)
    assert got.source == runner.wrote[0]
    assert "tests/Feature/ObservedPickAClientTest.php" in runner.cmds[0]


async def test_nothing_is_left_behind_in_the_project(project):
    """Glyph writes into somebody else's repository to measure, and a leftover file there is a
    change they did not ask for — one that the next `git status` reports and the next full suite
    run executes. The clean-up has to survive the runner blowing up, too.

    KILLER against a validator with no `finally`: after the raising run, `assert left == []` failed
    with `['ObservedTest.php']`."""
    f = fact(url="/app", status=200)
    name = method_name(f)
    before = sorted(p.name for p in (project / "tests" / "Feature").iterdir())
    await validated_phpunit([f], root=project, cmd="phpunit", run=Runner({name: "pass"},
                                                                        {name: "fail"}))
    assert sorted(p.name for p in (project / "tests" / "Feature").iterdir()) == before

    async def boom(cmd, cwd):
        raise RuntimeError("docker is not running")

    with pytest.raises(RuntimeError):
        await validated_phpunit([f], root=project, cmd="phpunit", run=boom)
    assert sorted(p.name for p in (project / "tests" / "Feature").iterdir()) == before


async def test_an_existing_file_at_that_path_is_never_overwritten(project):
    """The validation path is a real path in a real repository. If a human already owns a test with
    that name, clobbering it destroys their work and then deletes the evidence in the clean-up."""
    target = project / "tests" / "Feature" / "ObservedTest.php"
    target.write_text("<?php // a human wrote this", encoding="utf-8")
    runner = Runner({method_name(fact()): "pass"})
    got = await validated_phpunit([fact()], root=project, cmd="phpunit", run=runner)
    assert got.kept == [] and runner.cmds == []
    assert "already" in got.reason
    assert target.read_text(encoding="utf-8") == "<?php // a human wrote this"


async def test_a_recording_with_nothing_expressible_never_touches_the_repository(project):
    """Every fact carries a stripped id, so there is no candidate. Running a suite to learn that,
    or reporting `ok` with an empty file, are both worse than saying it."""
    runner = Runner()
    got = await validated_phpunit([fact(url="/companies/{}/x.png", status=404)], root=project,
                                  cmd="phpunit", run=runner)
    assert got.emitted == 0 and got.kept == [] and got.source == ""
    assert runner.cmds == []
    assert not (project / "tests" / "Feature" / "ObservedTest.php").exists()


async def test_a_project_with_no_suite_directory_is_refused_rather_than_created(tmp_path):
    """Creating `tests/Feature` in someone's repository to put a generated file in it is the same
    leftover as the file, and PSR-4 would not autoload a namespace the project never declared."""
    got = await validated_phpunit([fact()], root=tmp_path, cmd="phpunit", run=Runner())
    assert isinstance(got, Validated)
    assert got.kept == [] and "tests/Feature" in got.reason
    assert not (tmp_path / "tests").exists()


async def test_with_no_test_command_nothing_is_offered(project):
    """A candidate that cannot be run is a candidate that cannot be offered — that is the entire
    rule. The naive validator returned the emitted source with `passed=0`, which is the exact shape
    of "generated, never run" this module exists to make impossible."""
    got = await validated_phpunit([fact()], root=project, cmd="   ", run=Runner())
    assert got.source == "" and got.kept == []
    assert "no test command" in got.reason


async def test_the_falsified_run_asks_for_a_status_the_app_did_not_give(project):
    """Read off the file the runner was handed on the second pass, so this is what PHPUnit would
    have executed rather than what the emitter says it emits."""
    f = fact(url="/app", status=200)
    name = method_name(f)
    runner = Runner({name: "pass"}, {name: "fail"})
    await validated_phpunit([f], root=project, cmd="phpunit", run=runner)
    assert len(runner.wrote) == 2
    assert "assertStatus(200)" in runner.wrote[0]
    assert "assertStatus(200)" not in runner.wrote[1]
    assert "$this->get('/app')" in runner.wrote[1]


async def test_the_junit_log_is_asked_for_and_cleaned_up(project):
    """The log is written by the suite INSIDE the repository (a container writes it through the
    mount), so it is one more thing not to leave behind."""
    f = fact(url="/app", status=200)
    name = method_name(f)
    runner = Runner({name: "pass"}, {name: "fail"})
    await validated_phpunit([f], root=project, cmd="phpunit", run=runner)
    assert "--log-junit" in runner.cmds[0]
    assert list((project / "tests" / "Feature").glob("*.xml")) == []


def test_the_junit_shape_this_file_fakes_is_the_one_phpunit_writes():
    """A guard on the fixture itself: every assertion above about pass/fail/error/skip rests on this
    XML being PHPUnit's, so it is parsed here rather than trusted."""
    doc = ET.fromstring(junit({"a": "pass", "b": "fail", "c": "error", "d": "skip"}))
    cases = {c.get("name"): [k.tag for k in c] for c in doc.iter("testcase")}
    assert cases == {"a": [], "b": ["failure"], "c": ["error"], "d": ["skipped"]}
