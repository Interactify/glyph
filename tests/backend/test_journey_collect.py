"""A part that is silent because nothing captured it is indistinguishable, downstream, from a part
that had nothing to say — and the second is a real answer while the first is a bug. These pin the
difference at the only layer that can still tell them apart."""
import pytest
from glyph.devenv.plan import Service
from glyph.improve.sources import TimedOut
from glyph.journeys.collect import CouldNotRead, Observation, collect, merge, history_argv


def test_history_argv_asks_for_scrollback_not_just_the_visible_pane():
    argv = history_argv("glyph-p1", "api", lines=2000)
    assert argv[:2] == ["tmux", "capture-pane"]
    assert "-S" in argv and "-2000" in argv        # without -S only the visible pane is readable
    assert "-p" in argv
    joined = " ".join(argv)
    assert "glyph-p1:api" in joined


@pytest.mark.asyncio
async def test_collect_reads_a_compose_service_through_docker_not_tmux():
    """A compose service has no tmux window at all (runner.py:43), so a tmux-only collector reports
    it as silent forever. That is the single most likely way this feature fails quietly."""
    seen = []
    async def fake_run(argv, cwd):
        seen.append(argv)
        if argv[0] == "docker":
            return "2026-09-02T10:00:00.000000000Z queued job 41\n"
        return ""
    svc = Service(name="api", where="compose", start="up", root="/r", container="api")
    obs = await collect([svc], run_command=fake_run, session="glyph-p1", since=0.0)
    assert any(a[0] == "docker" for a in seen), "compose service was never read via docker"
    assert [o.line for o in obs] == ["queued job 41"]
    assert obs[0].part == "api" and obs[0].at > 0


@pytest.mark.asyncio
async def test_a_multi_part_compose_service_is_asked_for_by_the_name_docker_knows():
    """On a project with two or more parts every devenv service is named `<part>/<service>`
    (plan.py:177-207) and nothing splits it back apart. docker knows only the name in its OWN
    compose file, so asking for `acme-api/redis` answers `no such service` on stderr, exits
    1, and prints nothing at all — measured against the real four-repo Acme project, where
    every compose part therefore came back silent. The tmux window IS the qualified name
    (runner.py:93), so only the docker target is unqualified, and only there."""
    targets = []

    async def fake_run(argv, cwd):
        if argv[0] != "docker":
            return ""
        targets.append(argv[-1])
        return "2026-09-02T10:00:00.000000000Z ready\n" if argv[-1] == "redis" else ""

    svc = Service(name="acme-api/redis", where="compose", start="up", root="/r",
                  part="acme-api")
    obs = await collect([svc], run_command=fake_run, session="glyph-p1", since=0.0)
    assert targets == ["redis"]
    assert [o.line for o in obs] == ["ready"]
    assert [o.part for o in obs] == ["acme-api/redis"], \
        "the observation keeps the one identity every other devenv reader agrees on"


@pytest.mark.asyncio
async def test_a_compose_line_keeps_dockers_own_clock_and_not_the_sample_time():
    """Measured against the real Acme stack: `docker compose logs --timestamps` puts the
    CONTAINER NAME first (`acme-mysql  | 2026-08-28T11:22:01.632651754Z ...`), so a reader
    that expects the stamp at the head of the line parses none of them, stamps every line with the
    sample time instead, and `within:` silently measures nothing. Ask docker to drop the prefix."""
    from datetime import datetime, timezone

    async def fake_run(argv, cwd):
        if argv[0] != "docker":
            return ""
        if "--no-log-prefix" not in argv:
            return "acme-api-1  | 2026-09-02T10:00:00.000000000Z queued job 41\n"
        return "2026-09-02T10:00:00.000000000Z queued job 41\n"

    svc = Service(name="api", where="compose", start="up", root="/r", container="api")
    obs = await collect([svc], run_command=fake_run, session="glyph-p1", since=0.0)
    expected = datetime(2026, 9, 2, 10, 0, 0, tzinfo=timezone.utc).timestamp()
    assert [o.line for o in obs] == ["queued job 41"]
    assert obs[0].at == expected


@pytest.mark.asyncio
async def test_collect_stamps_a_clock_on_tmux_lines_that_carry_none():
    """capture-pane returns bare text. Without a stamp there is no timeline and no `within:`."""
    async def fake_run(argv, cwd):
        # The window listing comes first — a pane is addressed by its id, never by its name.
        if argv[1] == "list-windows":
            return "web\t@0\n"
        return "listening on 3000\nrequest received\n"
    svc = Service(name="web", where="host", start="npm start", root="/r")
    obs = await collect([svc], run_command=fake_run, session="glyph-p1", since=0.0)
    assert [o.line for o in obs] == ["listening on 3000", "request received"]
    assert all(o.at > 0 for o in obs)


@pytest.mark.asyncio
async def test_a_part_that_could_not_be_read_is_not_reported_as_empty():
    """The ScanRun lesson, at this layer: a spawn failure must not read as 'this part said nothing'."""
    async def failing_run(argv, cwd):
        raise FileNotFoundError("tmux: not found")
    svc = Service(name="web", where="host", start="npm start", root="/r")
    with pytest.raises(Exception):
        await collect([svc], run_command=failing_run, session="glyph-p1", since=0.0)


def test_merge_orders_across_parts_by_time():
    a = [Observation(part="api", at=2.0, line="b")]
    b = [Observation(part="web", at=1.0, line="a")]
    assert [o.line for o in merge([a, b])] == ["a", "b"]


@pytest.mark.asyncio
async def test_a_host_part_whose_window_name_contains_a_dot_is_still_read():
    """tmux's target grammar is `session:window.pane` and it splits on the FIRST dot, so
    `glyph-p1:acme.example/dev` asks for window `acme`, pane `com/dev` and answers
    `can't find pane: com/dev` on stderr with zero bytes on stdout — measured against tmux 3.7c on
    a window created with exactly that name. The real four-repo Acme project HAS that
    service: `resolve_project_plan` qualifies every name `<part>/<service>` and one part is
    `acme.example`. Addressed by window id instead, the same pane reads back in full."""
    seen = []

    async def fake_run(argv, cwd):
        seen.append(argv)
        if argv[1] == "list-windows":
            return "acme.example/dev\t@3\n"
        return "listening on 3000\n" if "@3" in argv[-1] else ""

    svc = Service(name="acme.example/dev", where="host", start="npm run dev", root="/r",
                  part="acme.example")
    obs = await collect([svc], run_command=fake_run, session="glyph-p1", since=0.0)
    assert [o.line for o in obs] == ["listening on 3000"]
    assert [o.part for o in obs] == ["acme.example/dev"]


@pytest.mark.asyncio
async def test_a_host_part_with_no_tmux_window_is_not_reported_as_empty():
    """The other half of the same failure: if the window is gone (a crashed service, a session
    killed underneath us) capture-pane prints nothing and exits 1, and the run_command contract
    drops both. Silent-because-unread must not reach the discriminator as silent."""
    async def fake_run(argv, cwd):
        return "other\t@0\n" if argv[1] == "list-windows" else ""

    svc = Service(name="web", where="host", start="npm start", root="/r")
    with pytest.raises(CouldNotRead):
        await collect([svc], run_command=fake_run, session="glyph-p1", since=0.0)


@pytest.mark.asyncio
async def test_a_read_that_was_killed_for_timing_out_is_not_reported_as_empty():
    """`_run_command` does NOT raise on a timeout — it returns `TimedOut`, a `str` subclass that IS
    empty (sources.py:340), precisely so its forty callers written against `-> str` do not change
    behaviour. This is one of the callers that must ask."""
    async def timing_out(argv, cwd):
        return "web\t@0\n" if argv[1] == "list-windows" else TimedOut()

    svc = Service(name="web", where="host", start="npm start", root="/r")
    with pytest.raises(CouldNotRead):
        await collect([svc], run_command=timing_out, session="glyph-p1", since=0.0)


@pytest.mark.asyncio
async def test_a_compose_read_that_timed_out_says_so_and_does_not_blame_the_service():
    """`docker compose logs` on a busy stack is the likeliest thing here to hit the budget. Both a
    timeout and a failed read arrive as zero bytes, so the raise alone is not enough: dropping the
    `TimedOut` question still raises, via the printed-nothing rule, but with a reason that sends
    whoever reads it to look at redis when the thing to change is the budget."""
    async def timing_out(argv, cwd):
        return TimedOut()

    svc = Service(name="api", where="compose", start="up", root="/r", container="api")
    with pytest.raises(CouldNotRead) as caught:
        await collect([svc], run_command=timing_out, session="glyph-p1", since=0.0)
    assert "timeout" in caught.value.reason


@pytest.mark.asyncio
async def test_a_compose_only_project_is_not_failed_by_a_machine_without_tmux():
    """The window listing is skipped entirely when nothing needs it, and "skipped" has to mean not
    asked rather than asked-and-ignored: `run_command` RAISES on a spawn failure, so a single
    unconditional `tmux list-windows` would fail the whole read of a project that has no tmux
    session and never wanted one."""
    async def no_tmux(argv, cwd):
        if argv[0] != "docker":
            raise FileNotFoundError("tmux: not found")
        return "2026-09-02T10:00:00.000000000Z queued job 41\n"

    svc = Service(name="api", where="compose", start="up", root="/r", container="api")
    obs = await collect([svc], run_command=no_tmux, session="glyph-p1", since=0.0)
    assert [o.line for o in obs] == ["queued job 41"]


@pytest.mark.asyncio
async def test_a_compose_read_that_printed_nothing_at_all_is_not_reported_as_empty():
    """Measured: a root with no compose file answers `no configuration file provided` and a wrong
    service name answers `no such service`, both exit 1 with zero bytes on stdout and the reason on
    stderr, which the contract discards. `--tail 2000` replays stored history, so a service that
    has ever printed a byte has lines to give — the real stack's four returned 407, 81, 509 and
    2000. Nothing therefore means the read failed."""
    async def empty(argv, cwd):
        return ""

    svc = Service(name="api", where="compose", start="up", root="/r", container="api")
    with pytest.raises(CouldNotRead):
        await collect([svc], run_command=empty, session="glyph-p1", since=0.0)


@pytest.mark.asyncio
async def test_the_collector_reads_the_scrollback_and_not_only_the_visible_pane():
    """`history_argv` was pinned in isolation, but nothing held the collector to CALLING it:
    swapping it back to `capture_argv` inside `_read_one` left every other test in this file green.
    Measured on a live tmux window that printed 300 lines — `capture-pane -p` returned 23, and
    `-p -S -2000` returned 300 — so a journey producing more than a screenful loses everything
    above the fold and the assertion it existed to prove is simply absent."""
    captures = []

    async def fake_run(argv, cwd):
        if argv[1] == "list-windows":
            return "web\t@0\n"
        captures.append(argv)
        return "listening on 3000\n"

    svc = Service(name="web", where="host", start="npm start", root="/r")
    await collect([svc], run_command=fake_run, session="glyph-p1", since=0.0)
    assert captures, "the host part was never captured at all"
    assert "-S" in captures[0], "capture-pane without -S reads only the visible pane"


@pytest.mark.asyncio
async def test_collect_hands_since_on_so_the_previous_run_is_not_re_reported():
    """Every test the plan shipped passed `since=0.0`, so deleting the filter was green. A journey
    reads twice and compares; the second read must not carry the first read's lines back in."""
    from datetime import datetime, timezone

    async def fake_run(argv, cwd):
        return ("2026-09-02T10:00:00.000000000Z from the previous run\n"
                "2026-09-02T12:00:00.000000000Z queued job 41\n")

    svc = Service(name="api", where="compose", start="up", root="/r", container="api")
    cutoff = datetime(2026, 9, 2, 11, 0, 0, tzinfo=timezone.utc).timestamp()
    obs = await collect([svc], run_command=fake_run, session="glyph-p1", since=cutoff)
    assert [o.line for o in obs] == ["queued job 41"]
