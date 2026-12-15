"""The runner. `browser` and `observe` are injected, so every one of these runs without Playwright,
tmux or Docker — the only way this layer is testable at all."""
import time

import pytest
from glyph.journeys.model import Journey, Step, Expect
from glyph.journeys.run import run_journey


class FakeBrowser:
    def __init__(self, elements=None, fail=False, fail_after=None):
        self.calls = []
        self._elements = elements or [{"index": 0, "role": "button", "name": "Render"}]
        self._fail = fail
        self._fail_after = fail_after      # succeed this many calls, then fail — for multi-step runs
    async def run(self, args):
        self.calls.append(args)
        a = args if isinstance(args, dict) else args.model_dump()
        if a["action"] in ("navigate", "read"):
            if self._fail or (self._fail_after is not None and len(self.calls) > self._fail_after):
                return {"ok": False, "url": a.get("url") or "", "status": 500, "error": "boom"}
            return {"ok": True, "url": a.get("url") or "/", "title": "t", "text": "",
                    "elements": self._elements}
        return {"ok": True, "action_done": a["action"], "new_url": "/after"}


class ExplodingBrowser:
    """A real `BrowserTool` RAISES on the commonest development failure: `_navigate` calls
    `page.goto(..., timeout=20000)` with no try/except (browser.py:191), so a down dev server comes
    out of `run` as a Playwright error, not as `{"ok": False}`."""
    def __init__(self):
        self.calls = []
    async def run(self, args):
        self.calls.append(args)
        raise RuntimeError("playwright timeout")


def _late(observations, after: int):
    """An `observe` that returns nothing for its first `after` calls and then the observations —
    a part that lags the browser, which is what `within` exists for."""
    calls = {"n": 0}
    def observe():
        calls["n"] += 1
        return list(observations) if calls["n"] > after else []
    return observe


@pytest.mark.asyncio
async def test_a_step_that_cannot_load_is_unverifiable_never_red():
    """Binding constraint 2 of the spec, and the ScanRun rule again: a journey that could not run is
    not a journey that failed. Reporting red here would reject fixes for an outage."""
    j = Journey(name="j", parts=["api"], steps=[Step(action="goto", target="/x")])
    r = await run_journey(j, browser=FakeBrowser(fail=True), base_url="http://localhost:3000",
                          observe=lambda: [])
    assert r.state == "unverifiable"
    assert any("could not" in x or "500" in x for x in r.reasons)


@pytest.mark.asyncio
async def test_click_resolves_a_name_to_an_element_index():
    """There is no selector-, text- or role-based addressing in BrowserTool — `element_index` into
    the last read is the only way to name an element (browser.py:64). The runner does the lookup;
    adding an eighth browser action would break the schema pinned by test_schema.py:19."""
    j = Journey(name="j", parts=["api"], steps=[Step(action="click", target="Render")])
    b = FakeBrowser(elements=[{"index": 0, "role": "link", "name": "Home"},
                              {"index": 1, "role": "button", "name": "Render"}])
    await run_journey(j, browser=b, base_url="http://localhost:3000", observe=lambda: [])
    clicks = [c for c in b.calls if (c if isinstance(c, dict) else c.model_dump())["action"] == "click"]
    assert clicks and (clicks[0] if isinstance(clicks[0], dict) else clicks[0].model_dump())["element_index"] == 1


@pytest.mark.asyncio
async def test_a_cross_service_assertion_with_no_carrier_is_unverifiable():
    """§4.3. Without a carrier the harness cannot answer `saw: carrier`, so it says so — it does not
    fall back to matching arbitrary log text, which is the coupling `saw: carrier` exists to avoid."""
    j = Journey(name="j", parts=["api", "render"], steps=[
        Step(action="goto", target="/", expect=[Expect(part="render", kind="saw", value="carrier")])])
    r = await run_journey(j, browser=FakeBrowser(), base_url="http://localhost:3000", observe=lambda: [], carrier=None)
    assert r.state == "unverifiable"


@pytest.mark.asyncio
async def test_a_part_that_saw_the_carrier_is_green_and_one_that_did_not_is_red():
    from glyph.journeys.collect import Observation
    j = Journey(name="j", parts=["api", "render"], steps=[
        Step(action="goto", target="/", expect=[Expect(part="render", kind="saw", value="carrier")])])
    seen = [Observation(part="render", at=1.0, line="picked up 4711")]
    r = await run_journey(j, browser=FakeBrowser(), base_url="http://localhost:3000",
                          observe=lambda: seen, carrier="4711")
    assert r.state == "green"
    missed = [Observation(part="render", at=1.0, line="idle")]
    r2 = await run_journey(j, browser=FakeBrowser(), base_url="http://localhost:3000",
                           observe=lambda: missed, carrier="4711")
    assert r2.state == "red"


@pytest.mark.asyncio
async def test_the_runner_refuses_a_host_that_is_not_a_development_environment():
    """Spec §6 and §9. A journey clicks Submit on real forms and writes real rows. The spec records
    why this is in code and not in a person's discipline: a generated test on this project deleted
    company id 1 from a live database as an assertion. A refusal is `unverifiable`, not red — the
    product is not broken; we simply must not look at it this way."""
    j = Journey(name="j", parts=["api"], steps=[Step(action="goto", target="/")])
    b = FakeBrowser()
    r = await run_journey(j, browser=b, base_url="https://app.acme.example", observe=lambda: [])
    assert r.state == "unverifiable"
    assert any("development" in x for x in r.reasons)
    assert b.calls == [], "the runner must refuse BEFORE it touches the browser"


@pytest.mark.asyncio
async def test_a_cloud_instance_hostname_is_not_a_development_environment():
    """The one an allowlist is most likely to wave through by accident. AWS gives every EC2 instance
    an `ip-10-0-1-42.<region>.compute.internal` name and GCE gives every VM a `.internal` one, so a
    suffix rule that admits `.internal` admits production — while looking, in the source, exactly as
    careful as one that does not. Rejects the plausible wrong fix "internal sounds like ours"."""
    j = Journey(name="j", parts=["api"], steps=[Step(action="goto", target="/")])
    for url in ("https://ip-10-0-1-42.eu-west-1.compute.internal",
                "http://web-prod-1.c.acme-live.internal:8080"):
        b = FakeBrowser()
        r = await run_journey(j, browser=b, base_url=url, observe=lambda: [])
        assert r.state == "unverifiable", f"{url} is somebody's real environment"
        assert b.calls == []


@pytest.mark.asyncio
async def test_the_usual_local_development_hosts_are_allowed():
    for url in ("http://localhost:3000", "http://127.0.0.1:8080",
                "http://dev.acme.test:8484/app", "http://api.localhost:5000"):
        j = Journey(name="j", parts=["a"], steps=[Step(action="goto", target="/")])
        r = await run_journey(j, browser=FakeBrowser(), base_url=url, observe=lambda: [])
        assert r.state == "green", f"{url} should be treated as a development environment"


@pytest.mark.asyncio
async def test_absent_is_the_negative_of_saw():
    from glyph.journeys.collect import Observation
    j = Journey(name="j", parts=["a"], steps=[
        Step(action="goto", target="/", expect=[Expect(part="a", kind="absent", value="carrier")])])
    r = await run_journey(j, browser=FakeBrowser(), base_url="http://localhost:3000",
                          observe=lambda: [Observation(part="a", at=1.0, line="saw 4711")],
                          carrier="4711")
    assert r.state == "red"


@pytest.mark.asyncio
async def test_within_waits_for_a_part_that_lags_the_browser():
    """The whole premise is that one part picks up what another created, which is asynchronous — so
    an assertion evaluated once, at the instant the click returns, reports red for work that was
    merely still in flight. Rejects the wrong fix "parse `within` and then ignore it": under it this
    is red at t=0, and Task 6 files a health proposal for a defect that does not exist."""
    from glyph.journeys.collect import Observation
    j = Journey(name="j", parts=["api", "socket"], steps=[
        Step(action="goto", target="/", expect=[
            Expect(part="socket", kind="saw", value="carrier", within=15.0)])])
    r = await run_journey(j, browser=FakeBrowser(), base_url="http://localhost:3000",
                          observe=_late([Observation(part="socket", at=2.0, line="render 4711 done")], after=1),
                          carrier="4711")
    assert r.state == "green", r.reasons


@pytest.mark.asyncio
async def test_within_gives_up_at_its_deadline_and_reports_red():
    """The other half: waiting is bounded, and a part that never catches up IS red. Rejects both
    "wait forever" and "report red without waiting" — the elapsed check is what distinguishes the
    second from a correct run, since both end red."""
    j = Journey(name="j", parts=["api", "socket"], steps=[
        Step(action="goto", target="/", expect=[
            Expect(part="socket", kind="saw", value="carrier", within=0.3)])])
    t0 = time.monotonic()
    r = await run_journey(j, browser=FakeBrowser(), base_url="http://localhost:3000",
                          observe=lambda: [], carrier="4711")
    elapsed = time.monotonic() - t0
    assert r.state == "red"
    assert elapsed >= 0.3, f"gave up after {elapsed:.3f}s without waiting out the 0.3s window"
    assert elapsed < 5.0, f"waited {elapsed:.3f}s — the deadline is not bounding the polling"


@pytest.mark.asyncio
async def test_absent_waits_out_its_window_before_calling_it_absent():
    """`absent` is the one where not waiting fails GREEN. A part that logs the carrier two seconds
    after the click has still logged it; declaring absence at t=0 says the opposite. Rejects the
    wrong fix "only `saw`/`created` poll" — the cheap version, since `absent` looks satisfied
    immediately."""
    from glyph.journeys.collect import Observation
    j = Journey(name="j", parts=["a"], steps=[
        Step(action="goto", target="/", expect=[
            Expect(part="a", kind="absent", value="carrier", within=15.0)])])
    r = await run_journey(j, browser=FakeBrowser(), base_url="http://localhost:3000",
                          observe=_late([Observation(part="a", at=2.0, line="saw 4711")], after=1),
                          carrier="4711")
    assert r.state == "red", "a part that logged the carrier late is not a part that never did"


@pytest.mark.asyncio
async def test_a_step_that_could_not_run_does_not_erase_an_earlier_red():
    """`unverifiable` is not a soft red, and the converse binds too: a check that DID happen and
    failed must not be re-reported as a check that did not happen. Rejects the wrong fix that sets
    `state` unconditionally on the way out — under it one flaky later step hides a real defect
    indefinitely, because `state` is the only field the proposal writer keys on."""
    j = Journey(name="j", parts=["render"], steps=[
        Step(action="goto", target="/a", expect=[Expect(part="render", kind="saw", value="carrier")]),
        Step(action="goto", target="/b")])
    r = await run_journey(j, browser=FakeBrowser(fail_after=1), base_url="http://localhost:3000",
                          observe=lambda: [], carrier="4711")
    assert r.state == "red", "a genuine cross-service failure was downgraded by a later outage"
    assert any("never saw" in x for x in r.reasons)
    assert any("could not load" in x for x in r.reasons), "the step that could not run is still said"


@pytest.mark.asyncio
async def test_a_later_assertion_that_holds_does_not_clear_an_earlier_red():
    """Rejects last-assertion-wins: `res.state` is assigned per expect, so an implementation that
    also assigns "green" on a hit reports green for a journey with one failing assertion."""
    from glyph.journeys.collect import Observation
    j = Journey(name="j", parts=["api", "render"], steps=[
        Step(action="goto", target="/", expect=[
            Expect(part="render", kind="saw", value="carrier"),
            Expect(part="api", kind="saw", value="carrier")])])
    r = await run_journey(j, browser=FakeBrowser(), base_url="http://localhost:3000",
                          observe=lambda: [Observation(part="api", at=1.0, line="created 4711")],
                          carrier="4711")
    assert r.state == "red", r.reasons


@pytest.mark.asyncio
async def test_an_assertion_is_about_one_part_not_the_whole_timeline():
    """The feature's central claim is "the RENDER worker saw what the API created", so the match is
    per part. Rejects the wrong fix `any(token in o.line for o in observed)`: under it the API's own
    "created renderqueue 4711" satisfies `part: render`, and the exact bug a journey is written to
    catch — the worker never picking the job up — reports green."""
    from glyph.journeys.collect import Observation
    j = Journey(name="j", parts=["api", "render"], steps=[
        Step(action="goto", target="/", expect=[Expect(part="render", kind="saw", value="carrier")])])
    r = await run_journey(j, browser=FakeBrowser(), base_url="http://localhost:3000",
                          observe=lambda: [Observation(part="api", at=1.0, line="created renderqueue 4711")],
                          carrier="4711")
    assert r.state == "red", "another part's line was accepted as this part's"


@pytest.mark.asyncio
async def test_created_is_evaluated_like_saw_and_not_skipped():
    """`created` is in the closed vocabulary and Task 4 parses it, so a journey may assert only
    that. Rejects narrowing the evaluator to `saw`: under it a `created:` assertion is never
    checked and every such journey reports green — silently, which is the failure class this
    feature exists to remove."""
    j = Journey(name="j", parts=["api"], steps=[
        Step(action="goto", target="/", expect=[Expect(part="api", kind="created", value="carrier")])])
    r = await run_journey(j, browser=FakeBrowser(), base_url="http://localhost:3000",
                          observe=lambda: [], carrier="4711")
    assert r.state == "red", "a `created:` assertion nobody satisfied was not checked at all"


@pytest.mark.asyncio
async def test_a_browser_that_raises_is_unverifiable_not_an_exception():
    """The dev server being down is the likeliest reason a journey cannot run, and it arrives as a
    raise: `page.goto` is unwrapped (browser.py:191). `_capture_design` guards the same call the
    same way (server.py:5046). Rejects "the tool always returns a dict": under it the three-outcome
    contract does not hold for its own documented case and the caller gets an exception."""
    j = Journey(name="j", parts=["api"], steps=[Step(action="goto", target="/x")])
    b = ExplodingBrowser()
    r = await run_journey(j, browser=b, base_url="http://localhost:3000", observe=lambda: [])
    assert r.state == "unverifiable"
    assert any("playwright timeout" in x for x in r.reasons), r.reasons
    assert b.calls, "the browser was still attempted"


@pytest.mark.asyncio
async def test_a_part_that_could_not_be_read_is_unverifiable_not_red():
    """`collect` RAISES `CouldNotRead` rather than returning `[]`, precisely so silent-because-unread
    is not read as silent-because-nothing-happened (collect.py's own docstring: "a journey that
    could not look is `unverifiable`, never a pass"). Rejects letting it propagate — the caller then
    gets an exception where a part merely had no tmux window."""
    from glyph.journeys.collect import CouldNotRead

    def observe():
        raise CouldNotRead("render", "no window to read")

    j = Journey(name="j", parts=["render"], steps=[
        Step(action="goto", target="/", expect=[Expect(part="render", kind="saw", value="carrier")])])
    r = await run_journey(j, browser=FakeBrowser(), base_url="http://localhost:3000",
                          observe=observe, carrier="4711")
    assert r.state == "unverifiable"
    assert any("no window to read" in x for x in r.reasons), r.reasons


@pytest.mark.asyncio
async def test_the_carrier_may_be_resolved_while_the_run_is_still_going():
    """A carrier is BY DEFINITION the value that differs between two runs (§4.2), so the run that
    carries it has to have produced output before anything can name it. A value bound once at call
    time therefore can never be the carrier of the run it is passed to — the caller hands over a
    resolver instead, and the runner asks it again on every look.

    Rejects reading `carrier` once before the `within` loop (which is what the first draft did):
    under that, a resolver with nothing to discriminate on yet answers None, the expectation is
    reported unverifiable, and the discovery that arrives a beat later is never consulted."""
    from glyph.journeys.collect import Observation
    seen = [Observation(part="render", at=1.0, line="picked up 4711")]
    looks = {"n": 0}

    def resolve():
        looks["n"] += 1
        return "4711" if looks["n"] > 1 else None     # nothing to discriminate on the first look

    j = Journey(name="j", parts=["api", "render"], steps=[
        Step(action="goto", target="/",
             expect=[Expect(part="render", kind="saw", value="carrier", within=2.0)])])
    r = await run_journey(j, browser=FakeBrowser(), base_url="http://localhost:3000",
                          observe=lambda: seen, carrier=resolve)
    assert r.state == "green", r.reasons
    assert r.carrier == "4711"        # and the result reports the value it actually checked


@pytest.mark.asyncio
async def test_the_control_pass_runs_every_step_although_no_carrier_can_exist_yet():
    """The control pass exists only to produce the output the judged run's carrier is discovered
    AGAINST (§4.2), so it necessarily runs with no carrier — there is nothing yet for one to differ
    from. JUDGING it therefore ends it at the first `saw: carrier`: `token_for` answers None and
    the runner returns unverifiable on the spot, so every later step never runs and never prints.
    The judged run then compares itself against a PREFIX of the journey, and every token the
    un-run tail produced counts as "differs between runs" — i.e. as a candidate carrier, which
    `find_carrier` then picks the longest of and the runner checks instead of the real one.

    Rejects "drive the control with carrier=None and throw the result away", which is what the
    caller did: under it the click below never happens."""
    j = Journey(name="j", parts=["api", "render"], steps=[
        Step(action="goto", target="/",
             expect=[Expect(part="render", kind="saw", value="carrier", within=0.05)]),
        Step(action="click", target="Publish")])
    b = FakeBrowser(elements=[{"index": 3, "role": "button", "name": "Publish"}])
    r = await run_journey(j, browser=b, base_url="http://localhost:3000", observe=lambda: [],
                          carrier=None, judge=False)
    actions = [(c if isinstance(c, dict) else c.model_dump())["action"] for c in b.calls]
    assert "click" in actions, "the control stopped at the first carrier assertion"
    assert r.reasons == [], r.reasons


@pytest.mark.asyncio
async def test_the_control_pass_still_waits_out_the_window_the_judged_run_will():
    """Not judging is not the same as not looking. A carrier is the value that DIFFERS between the
    two runs, so output the control did not stay to observe is a constant it will fail to recognise
    as one: a line that arrives ten seconds after the click is then in the judged run only, and
    `find_carrier` reads it as an identity. Rejects the cheap control that skips every window."""
    j = Journey(name="j", parts=["api", "render"], steps=[
        Step(action="goto", target="/",
             expect=[Expect(part="render", kind="saw", value="carrier", within=0.3)])])
    t0 = time.monotonic()
    await run_journey(j, browser=FakeBrowser(), base_url="http://localhost:3000",
                      observe=lambda: [], carrier=None, judge=False)
    elapsed = time.monotonic() - t0
    assert elapsed >= 0.3, f"the control observed only {elapsed:.3f}s of a 0.3s window"
    assert elapsed < 5.0, f"waited {elapsed:.3f}s — the deadline is not bounding the polling"


@pytest.mark.asyncio
async def test_a_judged_run_with_no_carrier_is_still_unverifiable():
    """The other side of the same switch: `judge=False` must not become a way to report a journey
    nobody checked. Rejects dropping the None-carrier guard outright — the control would then run
    to the end, and so would every real run, reporting green without ever checking anything."""
    j = Journey(name="j", parts=["api", "render"], steps=[
        Step(action="goto", target="/",
             expect=[Expect(part="render", kind="saw", value="carrier", within=0.05)]),
        Step(action="click", target="Publish")])
    b = FakeBrowser(elements=[{"index": 3, "role": "button", "name": "Publish"}])
    r = await run_journey(j, browser=b, base_url="http://localhost:3000", observe=lambda: [],
                          carrier=None)
    assert r.state == "unverifiable"
    actions = [(c if isinstance(c, dict) else c.model_dump())["action"] for c in b.calls]
    assert "click" not in actions, "the judged run answered a question it could not check"
