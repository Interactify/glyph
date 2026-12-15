"""The whole system starts from each part's own instructions — for a test, and reaped after."""
import asyncio
import json
import socket
from pathlib import Path

import pytest

from glyph.knowledge.gaps import GapStore
from glyph.whole import run as whole_run
from glyph.whole.run import start_whole, whole_system
from tests.backend.whole_fixtures import (PY, WHY, Commands, api_repo, commit, git, leftover,
                                          make_repo, marker_for, site_repo, smoke, stand_in_yaml,
                                          system, worker_repo)


def _kinds(store):
    return sorted((g.kind, g.part, g.subject) for g in store.open())


async def _check(tmp_path, parts, *, commands=None, gaps=None, **kw):
    commands = commands or Commands()
    gaps = gaps if gaps is not None else GapStore(tmp_path / "pdir")
    async with whole_system("p1", parts, project_dir=str(tmp_path / "pdir"), smoke=smoke,
                            run_command=commands, gaps=gaps, **kw) as run:
        snap = {"rows": [dict(r.__dict__) for r in run.services], "urls": run.urls(),
                "down": {p: [r.name for r in rows] for p, rows in run.down().items()},
                "verdict": run.verdict(), "without": list(run.without_services),
                "problems": list(run.problems), "run_dir": run.run_dir,
                "logs": {r.name: Path(r.log_path).read_text() if r.log_path else ""
                         for r in run.services}}
    return snap, gaps, commands


def _row(snap, name):
    return next(r for r in snap["rows"] if r["name"] == name)


async def test_every_part_starts_from_its_own_procfile(tmp_path):
    parts = system(tmp_path, worker=False)
    snap, _gaps, _ = await _check(tmp_path, parts)
    assert _row(snap, "api/web")["state"] == "ready"
    assert _row(snap, "site/web")["state"] == "ready"
    printed = [ln for ln in snap["logs"]["api/web"].splitlines() if "listening on" in ln][0]
    assert snap["urls"]["api"] == printed.split("listening on ")[1].strip()
    assert snap["verdict"].startswith("2 parts: ")
    assert f"api ready at {snap['urls']['api']}" in snap["verdict"]
    assert "site ready" in snap["verdict"]
    assert leftover(marker_for(tmp_path)) == []


async def test_a_part_that_needs_what_the_machine_lacks_runs_its_declared_stand_in(tmp_path):
    parts = system(tmp_path, stand_in=True)
    snap, gaps, _ = await _check(tmp_path, parts)
    w = _row(snap, "worker/worker")
    assert (w["source"], w["state"], w["stand_in_why"]) == ("stand-in", "ready", WHY)
    assert f"worker ready on its declared stand-in ({WHY})" in snap["verdict"]
    assert not [g for g in gaps.open() if g.kind == "part_would_not_start"]


async def test_without_a_declaration_the_part_is_down_and_a_gap_says_so(tmp_path):
    parts = system(tmp_path, stand_in=False)
    snap, gaps, _ = await _check(tmp_path, parts)
    w = _row(snap, "worker/worker")
    assert w["state"] == "exited" and w["source"] == "detected"
    assert "licence server not reachable" in w["reason"]
    assert snap["down"] == {"worker": ["worker/worker"]}
    assert "worker down: would not start — licence server not reachable" in snap["verdict"]
    rows = [g for g in gaps.open() if g.kind == "part_would_not_start"]
    assert [(g.part, g.subject) for g in rows] == [("worker", "worker/worker")]
    assert "licence server not reachable" in rows[0].evidence


async def test_a_later_start_resolves_the_gap(tmp_path):
    parts = system(tmp_path, stand_in=False)
    _snap, gaps, _ = await _check(tmp_path, parts)
    assert [g.kind for g in gaps.open()].count("part_would_not_start") == 1
    commit(tmp_path / "worker", {".glyph/dev-env.yaml": stand_in_yaml(marker_for(tmp_path))},
           "declare a stand-in")
    snap, gaps, _ = await _check(tmp_path, parts, gaps=gaps)
    assert _row(snap, "worker/worker")["state"] == "ready"
    assert not [g for g in gaps.open() if g.kind == "part_would_not_start"]
    resolved = [g for g in gaps.all() if g.kind == "part_would_not_start"]
    assert len(resolved) == 1 and resolved[0].resolved_at


async def test_nothing_outlives_the_run(tmp_path):
    marker = marker_for(tmp_path)
    parts = system(tmp_path, stand_in=True)
    await _check(tmp_path, parts)
    assert leftover(marker) == []

    # and when the run is cancelled while the worker's readiness is still waiting
    slow = marker + "slow"
    make_repo(tmp_path / "slow", {
        "Procfile": f"worker: {PY} -c 'import time; time.sleep(60)' --marker {slow}\n",
        ".glyph/dev-env.yaml": ("services:\n  - name: worker\n"
                                f"    start: {PY} -c 'import time; time.sleep(60)' --marker {slow}\n"
                                "    ready: {log: never printed, timeout: 30}\n"),
    })
    parts2 = [("api", parts[0][1]), ("slow", str(tmp_path / "slow"))]

    async def go():
        async with whole_system("p2", parts2, project_dir=str(tmp_path / "pdir2"), smoke=smoke,
                                run_command=Commands(), gaps=None):
            pass

    task = asyncio.create_task(go())
    for _ in range(100):
        await asyncio.sleep(0.1)
        if leftover(slow):
            break
    assert leftover(slow), "the slow worker never started"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert leftover(marker) == [] and leftover(slow) == []


async def test_a_part_with_no_start_instructions_is_named(tmp_path):
    m = marker_for(tmp_path)
    parts = [("api", api_repo(tmp_path / "api", m)),
             ("docs", str(tmp_path / "docs"))]
    make_repo(tmp_path / "docs", {"README.md": "just words\n"})
    snap, gaps, _ = await _check(tmp_path, parts)
    assert snap["without"] == ["docs"]
    assert "docs declares no way to start" in snap["verdict"]
    assert ("part_declares_no_start", "docs", "") in _kinds(gaps)


async def test_a_held_port_is_reported_not_raced(tmp_path):
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen(1)
    port = held.getsockname()[1]
    try:
        m = marker_for(tmp_path)
        make_repo(tmp_path / "svc", {"Procfile": f"web: {PY} -m http.server --port {port} "
                                                 f"--marker {m}\n"})
        parts = [("api", api_repo(tmp_path / "api", m)), ("svc", str(tmp_path / "svc"))]
        snap, _gaps, _ = await _check(tmp_path, parts)
        row = _row(snap, "svc/web")
        assert row["state"] == "port-in-use"
        assert str(port) in row["reason"]
        assert row["log_path"] == ""
        assert not list(Path(snap["run_dir"]).glob("svc*"))
    finally:
        held.close()


async def test_compose_is_shared_never_started(tmp_path):
    m = marker_for(tmp_path)
    make_repo(tmp_path / "db", {"compose.yaml": "services:\n  db:\n    image: postgres\n"})
    parts = [("api", api_repo(tmp_path / "api", m)), ("db", str(tmp_path / "db"))]
    running = json.dumps({"Service": "db", "State": "running"})
    commands = Commands(fake={("docker", "compose", "ps"): running})
    snap, gaps, _ = await _check(tmp_path, parts, commands=commands)
    assert _row(snap, "db/db")["state"] == "shared"
    for argv in commands.calls:
        if argv[0] == "docker":
            assert not {"up", "down", "stop", "rm", "start", "kill"} & set(argv), argv
    assert not [g for g in gaps.open() if g.kind == "service_not_in_test"]

    commands = Commands(fake={("docker", "compose", "ps"): ""})
    snap, gaps, _ = await _check(tmp_path, parts, commands=commands, gaps=gaps)
    assert _row(snap, "db/db")["state"] == "not-started"
    assert ("service_not_in_test", "db", "db") in _kinds(gaps)


class _Docker:
    """`docker compose` for one service: `up` makes it run, `stop` makes it exited."""

    def __init__(self, state: str, publishers=None):
        self.state, self.publishers = state, publishers or []

    def ps(self, argv):
        if not self.state:
            return ""
        return json.dumps({"Service": "db", "State": self.state, "Publishers": self.publishers})

    def up(self, argv):
        self.state = "running"
        return ""

    def stop(self, argv):
        self.state = "exited"
        return ""

    def commands(self):
        return Commands(fake={("docker", "compose", "ps"): self.ps, ("docker", "compose", "up"): self.up,
                              ("docker", "compose", "stop"): self.stop})


async def test_a_stopped_container_is_started_only_when_allowed_and_stopped_after(tmp_path):
    m = marker_for(tmp_path)
    make_repo(tmp_path / "db", {"compose.yaml": "services:\n  db:\n    image: postgres\n"})
    parts = [("api", api_repo(tmp_path / "api", m)), ("db", str(tmp_path / "db"))]
    docker = _Docker("exited")
    commands = docker.commands()
    snap, _gaps, _ = await _check(tmp_path, parts, commands=commands)
    assert _row(snap, "db/db")["state"] == "not-started"
    assert not [a for a in commands.calls if a[:3] == ["docker", "compose", "up"]]

    commands = docker.commands()
    snap, gaps, _ = await _check(tmp_path, parts, commands=commands, start_compose=True)
    row = _row(snap, "db/db")
    assert row["state"] == "shared" and "started by Glyph" in row["reason"]
    assert ["docker", "compose", "up", "-d", "db"] in commands.calls
    assert ["docker", "compose", "stop", "db"] in commands.calls      # what it started, it stops
    assert docker.state == "exited"
    assert not [g for g in gaps.open() if g.kind == "service_not_in_test"]


async def test_a_running_container_is_never_started_or_stopped(tmp_path):
    m = marker_for(tmp_path)
    make_repo(tmp_path / "db", {"compose.yaml": "services:\n  db:\n    image: postgres\n"})
    parts = [("api", api_repo(tmp_path / "api", m)), ("db", str(tmp_path / "db"))]
    for state in ("running", "restarting"):         # up, or the person's own and not healthy yet
        docker = _Docker(state)
        commands = docker.commands()
        await _check(tmp_path, parts, commands=commands, start_compose=True)
        assert not [a for a in commands.calls if a[:3] in (["docker", "compose", "up"],
                                                          ["docker", "compose", "stop"])], state


async def test_containers_are_asked_about_in_the_persons_checkout(tmp_path):
    """The compose project is the folder's: asked in a copy, a running container reads as missing."""
    m = marker_for(tmp_path)
    make_repo(tmp_path / "copy", {"compose.yaml": "services:\n  db:\n    image: postgres\n"})
    parts = [("api", api_repo(tmp_path / "api", m)), ("db", str(tmp_path / "copy"))]
    cwds = []

    async def run_command(argv, cwd, timeout: float = 30):
        if argv[:2] == ["docker", "compose"]:
            cwds.append(cwd)
            return json.dumps({"Service": "db", "State": "running"})
        return await Commands()(argv, cwd)
    snap, _gaps, _ = await _check(tmp_path, parts, commands=run_command,
                                  live_roots={"db": str(tmp_path / "person")})
    assert _row(snap, "db/db")["state"] == "shared"
    assert cwds and set(cwds) == {str(tmp_path / "person")}


async def test_a_container_address_is_given_only_when_asked_and_only_if_it_speaks_http(tmp_path):
    m = marker_for(tmp_path)
    make_repo(tmp_path / "db", {"compose.yaml": "services:\n  db:\n    image: postgres\n"})
    parts = [("api", api_repo(tmp_path / "api", m)), ("db", str(tmp_path / "db"))]
    pubs = [{"URL": "0.0.0.0", "TargetPort": 3306, "PublishedPort": 8486, "Protocol": "tcp"},
            {"URL": "0.0.0.0", "TargetPort": 80, "PublishedPort": 8484, "Protocol": "tcp"}]
    asked = []

    async def speaks_http(url):
        asked.append(url)
        return url.endswith(":8484")
    monkey = whole_run.speaks_http
    whole_run.speaks_http = speaks_http
    try:
        snap, _g, _ = await _check(tmp_path, parts, commands=_Docker("running", pubs).commands())
        assert _row(snap, "db/db")["url"] == "" and asked == []
        snap, _g, _ = await _check(tmp_path, parts, commands=_Docker("running", pubs).commands(),
                                   container_urls=True)
        assert _row(snap, "db/db")["url"] == "http://localhost:8484"
        assert asked == ["http://localhost:8486", "http://localhost:8484"]
    finally:
        whole_run.speaks_http = monkey


async def test_the_dev_environment_is_untouched(tmp_path, monkeypatch):
    import inspect

    import glyph.devenv.observe as observe
    import glyph.devenv.runner as runner

    def boom(*a, **k):
        raise AssertionError("a test run adopted a preview url")

    monkeypatch.setattr(observe, "adopt_preview_url", boom)
    monkeypatch.setattr(runner, "adopt_preview_url", boom)
    assert "db" not in inspect.signature(start_whole).parameters
    parts = system(tmp_path, stand_in=True)
    _snap, _gaps, commands = await _check(tmp_path, parts)
    assert commands.calls, "the runner asked nothing (it should at least check the stand-in)"
    assert not [a for a in commands.calls if a[0] in ("tmux", "docker")]


async def test_an_uncommitted_stand_in_is_used_and_marked_not_carried(tmp_path):
    m = marker_for(tmp_path)
    parts = [("api", api_repo(tmp_path / "api", m)),
             ("worker", worker_repo(tmp_path / "worker", m, stand_in=False))]
    (tmp_path / "worker" / ".glyph").mkdir()
    (tmp_path / "worker" / ".glyph" / "dev-env.yaml").write_text(stand_in_yaml(m))
    snap, gaps, _ = await _check(tmp_path, parts)
    assert _row(snap, "worker/worker")["state"] == "ready"
    assert _row(snap, "worker/worker")["source"] == "stand-in"
    assert ("not_carried", "worker", "") in _kinds(gaps)
    git(tmp_path / "worker", "add", "-A")
    git(tmp_path / "worker", "commit", "-q", "-m", "carry it")
    _snap, gaps, _ = await _check(tmp_path, parts, gaps=gaps)
    assert ("not_carried", "worker", "") not in _kinds(gaps)


async def test_a_bad_stand_in_is_named_in_problems(tmp_path):
    m = marker_for(tmp_path)
    parts = [("api", api_repo(tmp_path / "api", m)),
             ("worker", worker_repo(tmp_path / "worker", m, stand_in=False))]
    commit(tmp_path / "worker", {".glyph/dev-env.yaml":
                                 "services:\n  - name: worker\n    stand_in: {start: x, command: y}\n"})
    snap, _gaps, _ = await _check(tmp_path, parts)
    assert len(snap["problems"]) == 1 and snap["problems"][0].startswith("worker: ")


async def test_old_run_dirs_are_bounded(tmp_path):
    runs = tmp_path / "pdir" / "whole" / "runs"
    runs.mkdir(parents=True)
    for i in range(8):
        (runs / f"20200101T00000{i}Z-old{i}").mkdir()
    m = marker_for(tmp_path)
    parts = [("api", api_repo(tmp_path / "api", m)), ("site", site_repo(tmp_path / "site", m))]
    snap, _gaps, _ = await _check(tmp_path, parts)
    left = sorted(p.name for p in runs.iterdir())
    assert len(left) == whole_run.KEEP_RUNS
    assert Path(snap["run_dir"]).name in left
