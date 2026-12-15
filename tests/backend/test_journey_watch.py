"""The background sampler a journey run watches its parts through.

`collect` answers with a SNAPSHOT and never a delta — `tmux capture-pane -S -2000`, `docker compose
logs --tail 2000` both re-read the whole buffer — so what the sampler does with two consecutive
answers to the same question IS its job. These run without tmux, Docker or a browser: only
`_run_command` is substituted, which is the seam `collect` was given for exactly this. The last one
covers the two passes it feeds — the control and the run that is judged."""
import asyncio

import pytest
from glyph import server
from glyph.devenv.plan import Service


def _host(scroll: dict):
    """A tmux pane whose whole scrollback comes back on every read, as capture-pane's does."""
    async def fake_run(argv, cwd):
        if argv[1] == "list-windows":
            return "web\t@0\n"
        return "".join(f"{ln}\n" for ln in scroll["lines"])
    return fake_run


def _async_value(value):
    async def call(*_a, **_kw):
        return value
    return call


def _remember(tools: list):
    tools.append(_FakeTool())
    return tools[-1]


def _compose(scroll: dict):
    async def fake_run(argv, cwd):
        return "".join(f"2026-09-02T10:00:0{i}.000000000Z {ln}\n"
                       for i, ln in enumerate(scroll["lines"]))
    return fake_run


@pytest.mark.asyncio
async def test_a_second_sample_carries_only_what_the_first_one_did_not(monkeypatch):
    """Two printed lines are two observations however often they are read.

    Rejects appending each sample wholesale: the pump polls twice a second and every poll re-reads
    the entire scrollback, so a 60s `within:` window turns two lines into ~240 — and on a real
    stack (the four-repo Acme's compose parts return 407, 81, 509 and 2000 lines a sample)
    into hundreds of thousands. `find_carrier` is asked again on every look and re-tokenises the
    whole list each time, so the run spends the window it is supposed to spend WAITING inside the
    resolver instead, and `timeline[:200]` — the evidence a filed finding shows a human — becomes
    the same oldest lines over and over."""
    scroll = {"lines": ["boot: idle"]}
    monkeypatch.setattr(server, "_run_command", _host(scroll))
    svc = Service(name="web", where="host", start="npm start", root="/r")
    watch = server._JourneyWatch([svc], "glyph-p1", every=0.01)
    async with watch:
        scroll["lines"] = ["boot: idle", "listening on 3000", "GET / 200"]
        await asyncio.sleep(0.2)
    lines = [o.line for o in watch.seen()]
    assert lines == ["listening on 3000", "GET / 200"], f"{len(lines)} observations for 2 printed lines"


@pytest.mark.asyncio
async def test_a_compose_part_is_not_re_read_into_the_run_either(monkeypatch):
    """`--tail 2000` replays the container's stored history on every sample, so the docker branch
    duplicates exactly as the tmux one does — and it is the branch that arrives with the largest
    backlog, since it replays output from before the journey started."""
    scroll = {"lines": ["boot: idle"]}
    monkeypatch.setattr(server, "_run_command", _compose(scroll))
    svc = Service(name="api", where="compose", start="up", root="/r", container="api")
    watch = server._JourneyWatch([svc], "glyph-p1", every=0.01)
    async with watch:
        scroll["lines"] = ["boot: idle", "queued job 41", "done 41"]
        await asyncio.sleep(0.15)
    assert [o.line for o in watch.seen()] == ["queued job 41", "done 41"]


@pytest.mark.asyncio
async def test_a_line_a_part_really_printed_twice_is_kept_twice(monkeypatch):
    """Rejects deduping with a set of lines, which is the obvious fix and loses real output: a
    journey asserts about what a part PRINTED, so a pane that grew a second identical line grew by
    a line — and `absent` reads a dropped one as proof the part stayed quiet."""
    scroll = {"lines": ["boot: idle"]}
    monkeypatch.setattr(server, "_run_command", _host(scroll))
    svc = Service(name="web", where="host", start="npm start", root="/r")
    watch = server._JourneyWatch([svc], "glyph-p1", every=0.01)
    async with watch:
        scroll["lines"] = ["boot: idle", "tick"]
        await asyncio.sleep(0.08)
        scroll["lines"] = ["boot: idle", "tick", "tick"]
        await asyncio.sleep(0.08)
    assert [o.line for o in watch.seen()] == ["tick", "tick"]


@pytest.mark.asyncio
async def test_observe_hands_each_line_over_once(monkeypatch):
    """What `run_journey` is written against: `observed += look()` accumulates, so a line handed
    over twice is counted twice — and a `within` window that re-delivers the same old line forever
    can satisfy an assertion the part never actually answered."""
    scroll = {"lines": ["boot: idle"]}
    monkeypatch.setattr(server, "_run_command", _host(scroll))
    svc = Service(name="web", where="host", start="npm start", root="/r")
    watch = server._JourneyWatch([svc], "glyph-p1", every=0.01)
    async with watch:
        scroll["lines"] = ["boot: idle", "a"]
        await asyncio.sleep(0.06)
        first = [o.line for o in watch.observe()]
        await asyncio.sleep(0.06)
        second = [o.line for o in watch.observe()]
        scroll["lines"] = ["boot: idle", "a", "b"]
        await asyncio.sleep(0.06)
        third = [o.line for o in watch.observe()]
    assert first == ["a"]
    assert second == [], "a line already handed over came back a second time"
    assert third == ["b"]


# --- the two passes ---------------------------------------------------------

class _FakeTool:
    """A `BrowserTool` that records what it was asked to do. Every read answers with the one
    element the journey below names, so a step only fails to happen if it was never attempted."""

    def __init__(self, *_a, **_kw):
        self.calls: list = []

    async def run(self, args):
        a = args if isinstance(args, dict) else args.model_dump()
        self.calls.append(a["action"])
        if a["action"] in ("navigate", "read"):
            return {"ok": True, "url": a.get("url") or "/", "title": "t", "text": "",
                    "elements": [{"index": 0, "role": "button", "name": "Publish"}]}
        return {"ok": True}

    async def close(self):
        pass


@pytest.mark.asyncio
async def test_both_passes_take_every_step_and_the_judged_one_finds_the_carrier(monkeypatch):
    """The wiring finding 2 lives at, end to end: a journey runs TWICE, the control pass is the one
    with no carrier — it is what the other DIFFERS from — so it is the one that must not be judged.

    The stack below prints a different id on each pass, which is exactly what makes an id an id:
    `find_carrier` keeps the token that two parts share and the control never printed. Rejects
    driving the control like the judged run (`carrier=None`, judging on): it then ends at the first
    `saw: carrier`, the Publish click happens once instead of twice, and every token the un-run tail
    would have printed is missing from the control — i.e. counts as "differs between runs", which is
    the one clause that makes a token a carrier. It equally rejects judging NEITHER pass: the run
    below would then report green without checking anything."""
    from glyph.devenv import plan as plan_mod
    from glyph.journeys.model import Journey, Step, Expect
    from glyph.knowledge.surfaces import Surface
    from glyph.tools import browser as browser_mod

    tools: list = []
    services = [Service(name="api", where="host", start="npm start", root="/r"),
                Service(name="web", where="host", start="npm start", root="/r")]

    async def fake_run(argv, cwd):
        if argv[1] == "list-windows":
            return "api\t@0\nweb\t@1\n"
        # A fresh id per pass — the control's 1000, the judged run's 4711 — printed by BOTH parts
        # once the browser has acted, which is what carries a journey across a service boundary.
        # Before that the pane holds only what it held all along, as a real one does.
        acted = bool(tools and tools[-1].calls)
        return "boot: listening on 3000\n" + (
            f"job {1000 if len(tools) < 2 else 4711} queued\n" if acted else "")

    monkeypatch.setattr(server, "_run_command", fake_run)
    monkeypatch.setattr(server, "_autopilot_log", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_devenv_parts", _async_value([("web", "/r")]))
    monkeypatch.setattr(plan_mod, "resolve_project_plan", lambda parts: services)
    monkeypatch.setattr(browser_mod, "BrowserTool", lambda *a, **kw: _remember(tools))

    j = Journey(name="render", parts=["api", "web"], steps=[
        Step(action="goto", target="/",
             expect=[Expect(part="web", kind="saw", value="carrier", within=1.0)]),
        Step(action="click", target="Publish")])
    out = await server._journey_run_all("p1", Surface(name="app", url="http://localhost:3000"),
                                        [], [j])

    assert len(tools) == 2, "a journey runs twice — a control pass and the one that is judged"
    assert "click" in tools[0].calls, "the control pass stopped before the second step"
    assert "click" in tools[1].calls
    assert [r.state for r in out] == ["green"], [r.reasons for r in out]
    assert out[0].carrier == "4711", "the judged run checked something other than the id it threaded"


@pytest.mark.asyncio
async def test_what_the_parts_printed_before_the_journey_is_not_the_journey(monkeypatch):
    """History is not evidence. Both readers replay it — `-S -2000`, `--tail 2000` — so the first
    sample of a real compose stack is up to 2000 lines the run did not cause (the four-repo
    Acme's four parts return 407, 81, 509 and 2000). `merge` sorts by the container's own
    clock, so those are also the OLDEST lines in the run, which makes them exactly the ones
    `timeline[:200]` shows a person reading the finding.

    Rejects starting the pump with no baseline: the run then opens with the whole backlog, and
    `find_carrier` weighs tokens from before the journey began as though the journey had produced
    them."""
    scroll = {"lines": ["boot: listening on 3000", "GET / 200"]}
    monkeypatch.setattr(server, "_run_command", _host(scroll))
    svc = Service(name="web", where="host", start="npm start", root="/r")
    watch = server._JourneyWatch([svc], "glyph-p1", every=0.01)
    async with watch:
        await asyncio.sleep(0.05)
        scroll["lines"] = [*scroll["lines"], "job 4711 queued"]
        await asyncio.sleep(0.05)
    assert [o.line for o in watch.seen()] == ["job 4711 queued"]


@pytest.mark.asyncio
async def test_a_baseline_that_could_not_be_read_is_still_a_failed_read(monkeypatch):
    """The baseline's CONTENT is dropped; its failure is not. `collect` raises rather than returning
    `[]` so that silent-because-unread cannot pass for silent-because-nothing-happened, and a watch
    that swallowed that at the door — it is, after all, a sample we were going to throw away — would
    put the false green straight back for the whole run."""
    from glyph.journeys.collect import CouldNotRead

    async def no_window(argv, cwd):
        return "other\t@0\n" if argv[1] == "list-windows" else ""

    monkeypatch.setattr(server, "_run_command", no_window)
    svc = Service(name="web", where="host", start="npm start", root="/r")
    watch = server._JourneyWatch([svc], "glyph-p1", every=0.01)
    async with watch:
        with pytest.raises(CouldNotRead):
            watch.observe()
