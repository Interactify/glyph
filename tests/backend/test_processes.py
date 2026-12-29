import asyncio
import os

from glyph.agent.processes import ProcessManager
from glyph.persistence.db import Database


async def _wait_gone(d, tries=60):
    for _ in range(tries):
        if not (await d.list_processes())["running"]:
            return
        await asyncio.sleep(0.05)


async def test_start_tracks_then_exit_updates_status(tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.config.GLYPH_HOME", str(tmp_path))
    d = await Database.connect(":memory:")
    events = []
    pm = ProcessManager(d, events.append)
    rec = await pm.start("echo hi", str(tmp_path), "proj", "sess")
    assert rec["pid"] and rec["log_path"]
    await _wait_gone(d)
    rows = await d.list_processes()
    assert not rows["running"]
    assert rows["history"][0]["status"] == "exited"
    assert any(e.get("type") == "process" and e.get("event") == "start" for e in events)
    assert any(e.get("type") == "process" and e.get("event") == "exit" for e in events)


async def test_stop_kills_a_long_running_process(tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.config.GLYPH_HOME", str(tmp_path))
    d = await Database.connect(":memory:")
    pm = ProcessManager(d, lambda e: None)
    rec = await pm.start("sleep 60", str(tmp_path), "proj", "sess")
    pid = rec["pid"]
    assert await pm.stop(rec["id"]) is True
    await asyncio.sleep(0.2)
    try:
        os.kill(pid, 0); alive = True
    except OSError:
        alive = False
    assert not alive
    assert (await d.list_processes())["history"][0]["status"] == "stopped"
    assert await pm.stop(rec["id"]) is False  # idempotent: already stopped


async def test_stop_all_kills_everything(tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.config.GLYPH_HOME", str(tmp_path))
    d = await Database.connect(":memory:")
    pm = ProcessManager(d, lambda e: None)
    await pm.start("sleep 60", str(tmp_path), "proj", "s")
    await pm.start("sleep 60", str(tmp_path), "proj", "s")
    await pm.stop_all()
    assert not (await d.list_processes())["running"]


async def test_read_log_returns_output(tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.config.GLYPH_HOME", str(tmp_path))
    d = await Database.connect(":memory:")
    pm = ProcessManager(d, lambda e: None)
    rec = await pm.start("echo hello-from-proc", str(tmp_path), "proj", "s")
    await _wait_gone(d)
    log = await pm.read_log(rec["id"])
    assert "hello-from-proc" in log["log"] and log["missing"] is False


async def test_background_command_with_ampersand_stays_running_until_child_is_stopped(tmp_path, monkeypatch):
    """Exact shape from session 46abe0dd: `server & sleep 0.1; echo started`. The wrapper shell
    exits right away while the backgrounded child stays alive in the same process group — it must
    stay in Running now (and be killable via Stop) until the child actually ends."""
    monkeypatch.setattr("glyph.config.GLYPH_HOME", str(tmp_path))
    d = await Database.connect(":memory:")
    pm = ProcessManager(d, lambda e: None)
    pm._poll_interval = 0.05
    pid_file = tmp_path / "child.pid"
    cmd = f"sleep 60 & echo $! > {pid_file}; echo started"
    rec = await pm.start(cmd, str(tmp_path), "proj", "sess")
    try:
        # Wait for the wrapper shell to finish and write the child pid.
        for _ in range(60):
            if pid_file.exists() and pid_file.read_text().strip().isdigit():
                break
            await asyncio.sleep(0.05)
        child_pid = int(pid_file.read_text().strip())
        await asyncio.sleep(0.25)  # well past wrapper shell exit

        rows = await d.list_processes()
        assert [r["id"] for r in rows["running"]] == [rec["id"]]
        assert pm.running(rec["id"]) is True
        assert rec["pid"] in pm.tracked_pgids()

        # Stopping it from the Processes tab kills the surviving child in the group.
        assert await pm.stop(rec["id"]) is True
        try:
            os.kill(child_pid, 0)
            alive = True
        except ProcessLookupError:
            alive = False
        assert not alive
        rows_after = await d.list_processes()
        assert not rows_after["running"]
        assert rows_after["history"][0]["status"] == "stopped"
    finally:
        await pm.stop_all()


async def test_adopt_detached_shows_in_running_and_stops_cleanly(tmp_path, monkeypatch):
    import subprocess
    import sys
    from glyph import leftovers

    monkeypatch.setattr("glyph.config.GLYPH_HOME", str(tmp_path))
    d = await Database.connect(":memory:")
    pm = ProcessManager(d, lambda e: None)
    pm._poll_interval = 0.05
    detach = (
        f"{sys.executable} -c \"import os,sys,time\n"
        "if os.fork(): os._exit(0)\n"
        "os.setsid()\n"
        "print(os.getpid(), flush=True)\n"
        "sys.stdout.close(); os.close(1); os.close(2)\n"
        "time.sleep(60)\""
    )
    out = subprocess.run(detach, shell=True, capture_output=True, text=True, timeout=10,
                         env={**os.environ, leftovers.MARK: "run-adopt"}).stdout.strip()
    pid = int(out)
    try:
        rec = await pm.adopt_detached(pid, "python3", "run-adopt", project_id="p1", session_id="s1", cwd=str(tmp_path))
        assert rec is not None and rec["pid"] == pid
        # Adopting the same pid twice is a no-op.
        assert await pm.adopt_detached(pid, "python3", "run-adopt", project_id="p1", session_id="s1") is None
        rows = await d.list_processes()
        assert [r["id"] for r in rows["running"]] == [rec["id"]]
        assert await pm.stop(rec["id"]) is True
        assert not leftovers._alive(pid)
        rows_after = await d.list_processes()
        assert not rows_after["running"]
        assert rows_after["history"][0]["status"] == "stopped"
    finally:
        await pm.stop_all()
        try:
            os.kill(pid, 9)
        except ProcessLookupError:
            pass


async def test_adopt_survivors_reattaches_live_db_row_and_adopts_untracked_marked(tmp_path, monkeypatch):
    import subprocess
    import sys
    from glyph import leftovers

    monkeypatch.setattr("glyph.config.GLYPH_HOME", str(tmp_path))
    d = await Database.connect(":memory:")

    def _spawn_detached(mark: str) -> int:
        detach = (
            f"{sys.executable} -c \"import os,sys,time\n"
            "if os.fork(): os._exit(0)\n"
            "os.setsid()\n"
            "print(os.getpid(), flush=True)\n"
            "sys.stdout.close(); os.close(1); os.close(2)\n"
            "time.sleep(60)\""
        )
        out = subprocess.run(
            detach, shell=True, capture_output=True, text=True, timeout=10,
            env={**os.environ, leftovers.MARK: mark},
        ).stdout.strip()
        return int(out)

    pid_in_db = _spawn_detached("run-survive-db")
    pid_untracked = _spawn_detached("run-survive-new")
    pm = ProcessManager(d, lambda e: None, list_containers=lambda: [])
    pm._poll_interval = 0.05
    try:
        # Simulate prior server session: one live row, one dead row in DB; plus one live marked
        # process that never made it into the DB before a crash.
        await d.add_process("row-live", "p1", "s1", "python3 live", str(tmp_path), pid_in_db, "", kind="local")
        await d.add_process("row-dead", "p1", "s1", "python3 dead", str(tmp_path), 99999999, "", kind="local")

        res = await pm.adopt_survivors(
            scan_marked=lambda **kw: [
                p for p in leftovers.all_marked(**kw)
                if p["pid"] in (pid_in_db, pid_untracked)
            ],
        )
        assert res == {"reattached": 1, "adopted": 1, "exited": 1}

        listed = await pm.list()
        running_pids = {r["pid"] for r in listed["running"]}
        assert running_pids == {pid_in_db, pid_untracked}
        # Existing DB row keeps its original id and metadata.
        reattached_row = next(r for r in listed["running"] if r["pid"] == pid_in_db)
        assert reattached_row["id"] == "row-live"
        assert reattached_row["project_id"] == "p1"
        # Dead row was marked exited.
        assert any(r["id"] == "row-dead" and r["status"] == "exited" for r in listed["history"])

        # Both survivors can be cleanly stopped via ProcessManager.stop_all().
        await pm.stop_all()
        assert not leftovers._alive(pid_in_db)
        assert not leftovers._alive(pid_untracked)
        assert (await pm.list())["running"] == []
    finally:
        await pm.stop_all()
        for pid in (pid_in_db, pid_untracked):
            try:
                os.kill(pid, 9)
            except ProcessLookupError:
                pass


async def test_list_attaches_live_rss_cpu_and_glyph_containers(tmp_path, monkeypatch):
    from glyph.agent.processes import _parse_docker_mem_bytes

    assert _parse_docker_mem_bytes("245.5MiB / 7.775GiB") == int(245.5 * 1024 * 1024)
    assert _parse_docker_mem_bytes("1.5GiB / 8GiB") == int(1.5 * 1024 ** 3)
    assert _parse_docker_mem_bytes("bad") is None

    monkeypatch.setattr("glyph.config.GLYPH_HOME", str(tmp_path))
    d = await Database.connect(":memory:")
    events = []
    stopped_containers = []
    container_running = [True]

    def fake_containers():
        if not container_running[0]:
            return []
        return [{
            "id": "container:glyph-search-browser",
            "project_id": None, "session_id": None,
            "command": "glyph-search-browser (glyph-search-browser:latest)",
            "cwd": "Up 2 hours", "pid": None, "status": "running",
            "exit_code": None, "log_path": None, "started_at": "2026-12-25 10:00:00",
            "ended_at": None, "kind": "container", "service": "glyph-search-browser", "env_key": "",
            "rss_bytes": 420 * 1024 * 1024, "cpu_percent": 1.2,
        }]

    def fake_stop_container(name: str) -> bool:
        stopped_containers.append(name)
        container_running[0] = False
        return True

    pm = ProcessManager(
        d, events.append,
        sample_resources=lambda: ({}, {rec["pid"]: (128 * 1024 * 1024, 3.5)}),
        list_containers=fake_containers,
        stop_container=fake_stop_container,
        read_container_log=lambda name, lines=200: {"log": f"logs for {name}", "missing": False},
    )
    rec = await pm.start("sleep 60", str(tmp_path), "proj", "sess")
    try:
        listed = await pm.list()
        by_id = {r["id"]: r for r in listed["running"]}
        assert by_id[rec["id"]]["rss_bytes"] == 128 * 1024 * 1024
        assert by_id[rec["id"]]["cpu_percent"] == 3.5
        assert by_id["container:glyph-search-browser"]["kind"] == "container"
        assert by_id["container:glyph-search-browser"]["rss_bytes"] == 420 * 1024 * 1024

        # Container logs work via the same endpoint helper.
        clog = await pm.read_log("container:glyph-search-browser")
        assert clog == {"log": "logs for glyph-search-browser", "missing": False}

        # Default stop_all leaves containers running; stop_containers=True stops them too.
        await pm.stop_all(stop_containers=False)
        assert stopped_containers == []
        assert container_running[0] is True

        await pm.stop_all(stop_containers=True)
        assert stopped_containers == ["glyph-search-browser"]
        assert container_running[0] is False
        assert any(e.get("event") == "stop" and e.get("process", {}).get("id") == "container:glyph-search-browser"
                   for e in events)
    finally:
        await pm.stop_all()
