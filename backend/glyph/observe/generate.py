"""A recording, turned into a PHPUnit test the PROJECT owns — and never handed over unmeasured.

Why a file in their repository rather than a declaration inside Glyph, which would have been far
less work:

* **It survives Glyph.** A `tests/Feature/Observed*.php` runs whenever anybody runs `phpunit`, on a
  laptop, in a pre-commit hook, in ten years with Glyph long uninstalled. A recording that lives
  only here is a claim about the app that stops being checked the moment nobody opens Glyph, and the
  user's requirement is explicit: verification happens LOCALLY, not on somebody's CI.
* **It plugs into the local gate for free.** `improve/execute.py`'s `_test_checks` already detects
  this project's suite (`docker compose exec -T -w /application php-fpm php vendor/bin/phpunit`, via
  `accept_runner.detect_project_checks`) and runs it as the `suite` layer of every fix. So a pinned
  behaviour is not merely written down — every future fix Glyph proposes is measured against it
  automatically, with nothing further wired.

The two gates below exist because generating framework code is exactly where a generator is wrong
without knowing it:

1. **Generate, RUN, and offer only what passed.** Not hypothetical. On this very project a generated
   test called `$route->getUri()`, which does not exist in that Laravel version; it threw
   `BadMethodCallException` before reaching a single assertion and was merged as a delivered fix. A
   candidate that ERRORS must never reach a human, which is why `<error>` and `<skipped>` count
   exactly as `<failure>` does here.
2. **Falsify.** A test that passes may still assert nothing. Each survivor is run a second time with
   its expectation changed to a status the app does not produce; one that is STILL green is vacuous
   and is dropped. `improve/test_honesty.py` is the same idea applied to a fix's own test, statically
   — this is its runtime half, and it needs no pattern-matching because it runs the thing.

`emit_phpunit` is a seam, not a framework: one emitter, for PHPUnit-on-Laravel, because one that is
measured beats two that are guessed. It is PURE — no I/O, no Docker — so what it produces can be
asserted on directly, and `validated_phpunit` is the only part that touches somebody else's
repository.

What is deliberately NOT emitted, so that a reader does not go looking for it:

* **Anything but the status.** `Fact.body_shape` would make a richer assertion, and on this
  project's recording every single shape is `empty` or `text` — the browser recorder only reads
  JSON and text/plain bodies (`BrowserTool._body_text`), and the one JSON body in the flow
  (`/api/me`) is longer than `MAX_SEEN_TEXT` and comes back truncated, so it does not parse and
  reduces to `text`. A shape assertion here would be a branch no real recording has ever reached.
* **Authentication.** The recorded XHRs are the app's own authenticated calls. Signing a generated
  test in would need a factory, a test database and a helper this project's `tests/` does not have,
  and inventing one is inventing the thing being verified. The consequence is measured and reported
  rather than papered over: an authenticated fact simply does not survive gate 1.

And one thing the falsification does NOT catch, stated because it will come up the moment a 404 on a
concrete route becomes emittable: a test asserting a 404 passes for the app's DEFAULT answer to any
unrouted path, so it is evidence that "this framework 404s on unknown paths" rather than about the
route named in it. Falsifying the status still kills it — it genuinely asserts something — so gate 2
keeps it. That is a third check (does a URL the recording never mentioned behave the same way?), and
it is not built here because on this project's recordings every 404 carries a stripped id and none
of them reaches the emitter at all. Building it would be guessing at a case never observed.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

__all__ = ["FALSE_STATUS", "Validated", "cannot_emit", "emit_phpunit", "method_name",
           "phpunit_command", "validated_phpunit"]

#: The status the falsification asks for: unassigned, no framework's default, nothing a router
#: produces. Anything a real app might legitimately answer (418 is a joke some apps actually ship)
#: risks a mutant that passes because it was RIGHT, which would read here as "vacuous" and throw
#: away a good test.
FALSE_STATUS = 599

#: A path safe to paste inside a PHP single-quoted string, and recognisable as a route. `canon_path`
#: has already dropped the scheme, host, query and fragment and lowercased what is left, so this is
#: a belt rather than the only guard — but the URL came off the network and ends up as SOURCE CODE,
#: and a quote or a backslash in it would end the string literal.
_SAFE_PATH = re.compile(r"^/[A-Za-z0-9._~\-/{}%!$&*+,;=:@()]*$")


def cannot_emit(fact) -> str:
    """Why this fact cannot become a test, or `""` when it can.

    Every clause is a thing the recording does not know, never a judgment about the app. The
    recording is deliberately value-free (`stable.url_pattern`, `shape.shape_of`), and this is where
    that bill comes due: a request whose id was stripped cannot be replayed, because the id is gone
    and no honest source of a replacement exists. Guessing one — `1`, the first row in the table,
    an id read out of the database — would produce a test that asserts something nobody observed.

    The refusals are strings rather than a bool so a caller can tell a person WHY 33 of 38 recorded
    behaviours produced nothing, which is the difference between a broken feature and a measurement."""
    kind = str(getattr(fact, "kind", "response") or "response")
    if kind != "response":
        # `console-error` and `page-error` land here, and there is deliberately no second clause
        # naming them: this one already refuses them and says which kind it refused. A branch that
        # cannot change the answer is a guard nobody is keeping — a separate ERROR_KINDS check was
        # written first and survived being deleted, which is how it was found.
        return f"a {kind} is something the page did, not a request a test can repeat"
    method = str(getattr(fact, "method", "") or "").upper()
    if method != "GET":
        # A POST/PUT/PATCH was observed WITH a body and recorded without one (`Fact` keeps the
        # method, the route, the status and the response's shape — never the request payload), so
        # replaying it sends a different request and whatever comes back is not what was seen.
        return (f"a {method or 'bodyless'} request was recorded without the body it carried, so "
                f"replaying it would not be the request that was observed")
    path = str(getattr(fact, "url_pattern", "") or "")
    if "{}" in path:
        return (f"{path} had its id stripped out when the two runs were compared, and nothing here "
                f"knows what to put back")
    if not _SAFE_PATH.match(path):
        return f"{path!r} is not a plain route a test can ask for"
    status = int(getattr(fact, "status", 0) or 0)
    if not 100 <= status <= 599:
        return f"{status} is not an HTTP status a response carried"
    return ""


def method_name(fact) -> str:
    """The PHPUnit method this fact becomes — a pure function of the fact and nothing else.

    Pure per-fact on purpose: `validated_phpunit` maps JUnit rows back to facts BY NAME, and it
    emits twice (the candidates, then the survivors' falsified twins). A name that depended on the
    other facts in the list — a `_2` suffix from a de-duplication pass, an index — would shift
    between those two emissions and silently unmap every candidate.

    Uniqueness across a list is therefore NOT this function's job; `emit_phpunit` drops a fact whose
    name is already taken (see there)."""
    slug = re.sub(r"[^a-z0-9]+", "_", str(getattr(fact, "url_pattern", "") or "").lower()).strip("_")
    method = str(getattr(fact, "method", "") or "get").lower()
    return f"test_{method}_{slug or 'root'}_answers_{int(getattr(fact, 'status', 0) or 0)}"


def _order(fact) -> tuple:
    """Route, then method, then status — the order a person reads a recording in, and stable across
    runs so re-recording an unchanged app regenerates a byte-identical file rather than a diff."""
    return (str(getattr(fact, "url_pattern", "") or ""), str(getattr(fact, "method", "") or ""),
            int(getattr(fact, "status", 0) or 0))


def emittable(facts) -> list:
    """The facts that become methods, in file order, one per method name.

    Two facts can differ only in `body_shape` — `/_debugbar/open` was recorded both with a body the
    reducer read and without one — and since only the status is asserted, those are the same test
    written twice. PHP does not allow a class to declare one method name twice, so emitting both is
    not redundancy but a fatal error before any assertion runs.

    Dropping by NAME rather than by (method, route, status) also closes the narrower hole: two
    distinct routes can slug to the same identifier (`/a-b` and `/a_b`). The first in `_order` wins,
    which is arbitrary but deterministic — and the loser is dropped rather than renamed, because a
    renamed method would not survive the re-emission `validated_phpunit` performs."""
    seen: set[str] = set()
    out = []
    for fact in sorted([f for f in (facts or []) if not cannot_emit(f)], key=_order):
        name = method_name(fact)
        if name in seen:
            continue
        seen.add(name)
        out.append(fact)
    return out


def emit_phpunit(facts, *, class_name, namespace="Tests\\Feature", journey="",
                 falsify=False) -> str:
    """A PHPUnit test class pinning what these facts recorded — or `""` when none can be pinned.

    `""` and not an empty class, which is the whole reason this returns a string rather than writing
    a file: an empty class compiles, runs, and reports a green suite containing nothing. A caller
    that has to check for `""` cannot accidentally ship that.

    `falsify=True` emits the SAME class — same methods, same names, same requests — asking for a
    status the app does not produce (`FALSE_STATUS`). Only the expectation moves, because a mutant
    that also changed the request would prove nothing about the original when it went red.

    Laravel-shaped (`Tests\\TestCase`, `$this->get()`), which is what this project has. That is the
    seam: another emitter for another stack would live beside this one. There is no second one, and
    writing one blind would be exactly the guess these two gates exist to stop."""
    kept = emittable(facts)
    if not kept:
        return ""
    why = (f"the {journey} journey" if journey else "a recorded journey")
    body = "".join(
        f"\n    /** Observed in both runs of {why}. */\n"
        f"    public function {method_name(f)}(): void\n"
        f"    {{\n"
        f"        $this->get('{f.url_pattern}')"
        f"->assertStatus({FALSE_STATUS if falsify else int(f.status)});\n"
        f"    }}\n"
        for f in kept)
    return (f"<?php\n\n"
            f"namespace {namespace};\n\n"
            f"use Tests\\TestCase;\n\n"
            f"/**\n"
            f" * What this app actually did while {why} ran — recorded twice, and only the\n"
            f" * behaviour BOTH runs produced is pinned here.\n"
            f" *\n"
            f" * Generated by Glyph from a browser recording, then run and falsified before being\n"
            f" * offered: every method below was executed green, and executed red again once its\n"
            f" * expected status was replaced with one the app does not produce. It is a\n"
            f" * characterization test — it says what happens today, not what ought to.\n"
            f" */\n"
            f"class {class_name} extends TestCase\n"
            f"{{\n{body}}}\n")


def phpunit_command(root) -> str:
    """The project's own detected test command, when it is one that can run PHP.

    Read from `improve/execute._test_checks` rather than assembled here, so the candidates are
    measured by the SAME command the local gate will use on every future fix — which is half the
    reason for generating a file the project owns at all. A project whose test command is a JS
    runner gets `""`: appending a PHP path to `npm test` runs nothing and reports something.

    Imported inside the function because `improve.execute` pulls in most of the fix pipeline, and
    `observe` is a leaf package that should stay importable on its own."""
    from glyph.improve.execute import _test_checks
    for check in _test_checks(str(root)):
        cmd = str(check.get("cmd") or check.get("command") or "").strip()
        if "phpunit" in cmd or "pest" in cmd:
            return cmd
    return ""


@dataclass
class Validated:
    """What survived, what did not, and why — never just a source string.

    `source` is `""` unless something survived BOTH gates, so a caller cannot hand over generated
    code by reading one field. `emitted`/`passed` and `dropped` are what makes an empty answer
    readable: "nothing could be expressed", "three ran and all three failed" and "one passed and was
    vacuous" are entirely different findings that all end in an empty `kept`."""
    source: str = ""
    class_name: str = ""
    kept: list = field(default_factory=list)
    emitted: int = 0
    passed: int = 0
    reason: str = ""
    #: method name -> why it is not offered. Only for candidates that were actually run.
    dropped: dict = field(default_factory=dict)


def _outcomes(path: Path) -> dict[str, bool]:
    """`{method name: did it pass}` from PHPUnit's `--log-junit`, and `{}` when there is no log.

    A testcase passed only if it carries NO child element. `<failure>` is the assertion that did not
    hold, `<error>` is the exception thrown before any assertion (the `BadMethodCallException` case
    this module exists for), and `<skipped>` is a test that never ran — all three are "this proved
    nothing", and reading only `<failure>` calls the last two green.

    `{}` for a missing or unparseable log is a deliberate collision with "the log named nobody":
    both mean nothing was measured, and the caller treats an unmeasured candidate as not passing. A
    PHP parse error takes the class down before a single row is written, which is exactly the case
    where a default of "passed" would offer a class that never compiled."""
    try:
        doc = ET.fromstring(path.read_text(encoding="utf-8"))
    except (OSError, ET.ParseError, ValueError):
        return {}
    return {str(case.get("name") or ""): len(list(case)) == 0 for case in doc.iter("testcase")}


async def _shell(cmd: str, cwd: str) -> tuple[int, str]:
    """Run one command and return (exit code, combined output). Replaced in tests by `run`.

    `start_new_session` so the reap can kill the whole process GROUP: the command runs under a
    shell and the real runner is a grandchild, so `proc.kill()` alone leaves phpunit holding the
    test database and the ports against the next run. One mechanism, shared with
    `improve/execute._run_command_checks`, `tools/captured.py` and `tools/shell.py`: `glyph.procgroup`.

    The reap is in `finally`, not only in the failure path. It used to be the latter, which meant a
    command that backgrounded a child and then SUCCEEDED — nothing raised — was never cleaned up at
    all; the guard only ever ran for the case it was written for.

    That case is still handled and is still `BaseException` rather than `Exception`: the run being
    cancelled or timing out, and `asyncio.CancelledError` is not an `Exception` in 3.8+. Catching
    the narrow one would leave the container running the suite after the caller had walked away.
    `finally` covers both without having to name either. The failure is re-raised on its own —
    `validated_phpunit`'s `finally` is what keeps the repository clean, not this.

    No unit test drives the phpunit path; every test there injects `run`. The reap IS covered, by
    `tests/backend/test_no_orphaned_children.py`, which runs a real backgrounding command and then
    reads `ps` — the one thing an injected runner cannot measure."""
    import asyncio

    from glyph.procgroup import command_shell, group_pgid, reap_group
    proc = await asyncio.create_subprocess_shell(
        cmd, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        start_new_session=True, executable=command_shell())
    pgid = group_pgid(proc)               # right after spawn; see procgroup.group_pgid for why
    try:
        async with asyncio.timeout(300):
            out, _ = await proc.communicate()
    finally:
        if reap_group(pgid) and proc.returncode is None:
            await proc.wait()         # only when we actually killed it, and SIGKILL cannot be blocked
    return proc.returncode or 0, (out or b"").decode("utf-8", "replace")


async def validated_phpunit(facts, *, root, cmd, class_name="ObservedTest", journey="",
                            suite_dir="tests/Feature", namespace="Tests\\Feature",
                            run=None) -> Validated:
    """Emit candidates, RUN them, falsify the survivors, and return only what came through both.

    The file is written at the path and under the class name the project would OWN, then deleted.
    Not a temp class renamed afterwards: the namespace has to match the directory for PSR-4 to
    autoload it, and a validation run in a different namespace measures a different file from the
    one handed over. What comes back in `source` is byte-for-byte what PHPUnit executed.

    Paths passed to the suite are repo-RELATIVE (`tests/Feature/X.php`), which is what makes this
    work through Docker: the detected command is `docker compose exec -T -w /application php-fpm
    php vendor/bin/phpunit`, so the process's working directory is the repo mounted at
    `/application` while `run` itself is invoked from the repo on the host. An absolute host path
    would name nothing inside the container. The JUnit log is written by the suite — inside the
    container, through the same mount — so it too lands in the repository and is cleaned up here.

    Refusals, each of which leaves the repository untouched:
      * nothing expressible — the suite is never run to learn what the emitter already knew;
      * no `suite_dir` — creating `tests/Feature` in somebody's repository is the same unasked-for
        change as leaving a file in it, and a namespace they never declared would not autoload;
      * a file already at that path — a human's test is not collateral, and clobbering it would then
        delete the evidence in the clean-up;
      * no usable test command — a candidate that cannot be run cannot be offered. This is the whole
        rule, and "emitted but never executed" is precisely the state that got a broken generated
        test merged before.

    The clean-up is in a `finally`, because the interesting failures here are the ones that raise:
    Docker not running, the suite timing out, the process group killed. A leftover file in someone
    else's checkout is a change they did not ask for, that their next `git status` reports and their
    next full suite run executes."""
    root = Path(root)
    run = run or _shell
    result = Validated(class_name=class_name)

    candidates = emittable(facts)
    result.emitted = len(candidates)
    if not candidates:
        result.reason = ("no fact in this recording can be expressed as a request a test can make"
                         if facts else "nothing was recorded")
        return result
    if not (root / suite_dir).is_dir():
        result.reason = f"this project has no {suite_dir}/ to put a generated test in"
        return result
    target = root / suite_dir / f"{class_name}.php"
    if target.exists():
        result.reason = f"{suite_dir}/{class_name}.php already exists — left alone"
        return result
    command = str(cmd or "").strip()
    if not command:
        result.reason = "no test command was detected here, so nothing could be run"
        return result

    junit_rel = f"{suite_dir}/{class_name}.junit.xml"
    file_rel = f"{suite_dir}/{class_name}.php"
    junit = root / junit_rel
    full = f"{command} --log-junit {junit_rel} {file_rel}"
    try:
        source = emit_phpunit(candidates, class_name=class_name, namespace=namespace,
                              journey=journey)
        target.write_text(source, encoding="utf-8")
        await run(full, str(root))
        ran = _outcomes(junit)
        junit.unlink(missing_ok=True)
        if not ran:
            result.reason = ("the suite produced no log, so nothing could be measured — a class "
                             "that does not compile takes every row down with it")
            return result
        passed = [f for f in candidates if ran.get(method_name(f), False)]
        result.passed = len(passed)
        for f in candidates:
            if f not in passed:
                result.dropped[method_name(f)] = "did not pass against the app as it is"
        if not passed:
            result.reason = (f"all {len(candidates)} candidate(s) were run and none passed, so "
                             f"nothing is offered")
            return result

        # Gate 2. The same methods, the same requests, one different expectation. A candidate still
        # green here asserted nothing, whatever it looked like.
        target.write_text(emit_phpunit(passed, class_name=class_name, namespace=namespace,
                                       journey=journey, falsify=True), encoding="utf-8")
        await run(full, str(root))
        falsified = _outcomes(junit)
        kept = []
        for f in passed:
            name = method_name(f)
            if name not in falsified:
                result.dropped[name] = "was not measured when falsified, so it is not offered"
            elif falsified[name]:
                result.dropped[name] = ("stayed green while asking for a status the app does not "
                                        "give, so it is vacuous — it asserts nothing")
            else:
                kept.append(f)
        result.kept = kept
        if not kept:
            result.reason = (f"{len(passed)} candidate(s) passed and every one of them stayed green "
                             f"when falsified — all vacuous, so nothing is offered")
            return result
        result.source = emit_phpunit(kept, class_name=class_name, namespace=namespace,
                                     journey=journey)
        result.reason = (f"{len(candidates)} candidate(s) emitted, {len(passed)} passed, "
                         f"{len(kept)} survived falsification")
        return result
    finally:
        target.unlink(missing_ok=True)
        junit.unlink(missing_ok=True)
