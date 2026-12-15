"""The final review's findings on phase 3, each pinned by a test (C1, I1–I7, the Minors, and the two
carried rulings). The Critical and Important ones are built from the reviewer's probes and fail on
0649ce69."""
import asyncio
import json
import os
import signal
import subprocess
from pathlib import Path

import pytest

from glyph.knowledge.gaps import GapStore
from glyph.knowledge.project_facts import ProjectFacts
from glyph.tools.whole_system import WholeSystemTool, run_check, run_order, run_seams
from glyph.whole import run as whole_run
from glyph.whole.ask import part_fingerprints, part_state
from glyph.whole.order import StateResult, Step, _conclude
from glyph.whole.run import ServiceRun, WholeRun, whole_system

# Names the fixes added are imported inside the tests that need them, so this file also runs
# against the tree before the fixes (every Critical and Important test must fail there).
from tests.backend.whole_fixtures import (PY, Commands, api_files, api_repo, api_server, commit, git,
                                          leftover, make_repo, marker_for, seam_yaml, site_repo,
                                          smoke, system)


def _kill(marker):
    for ln in leftover(marker):
        try:
            os.kill(int(ln.split()[0]), signal.SIGKILL)
        except (ProcessLookupError, ValueError):
            pass


def _allowed(pdir):
    try:
        from glyph.whole.ask import allow_live
    except ImportError:              # before the consent ruling there was nothing to allow
        return
    allow_live(ProjectFacts(str(pdir)), "said in this test")


class NeverAsk:
    def __init__(self):
        self.calls = []

    async def __call__(self, question, options=None):
        self.calls.append(question)
        raise AssertionError(f"asked: {question}")


async def _order(tmp_path, parts, **kw):
    return await run_order("p1", parts, project_dir=str(tmp_path / "pdir"), line="main",
                           smoke=smoke, run_command=Commands(), **kw)


# ---- C1 -------------------------------------------------------------------------------------------

async def test_c1_a_left_out_changed_part_is_not_measured_never_deployable(tmp_path):
    parts = system(tmp_path, stand_in=False)               # worker exits: needs a licence
    pdir = str(tmp_path / "pdir")
    fp = part_fingerprints(parts)["worker"]
    ProjectFacts(pdir).set("whole_system.down.worker", f"leave out @{fp}", source="asked")
    git(tmp_path / "worker", "checkout", "-q", "-b", "feature")
    commit(tmp_path / "worker", {"needs_licence.py": "import sys\nprint('changed')\nsys.exit(3)\n"},
           "the only change in this project")
    res = await _order(tmp_path, parts)
    assert [s["parts"] for s in res["steps"]] == [["worker"]]
    assert res["states"][1]["verdict"] == "not_measured"
    assert res["states"][1]["left_out"] == ["worker"]
    assert "worker is left out of test runs" in res["states"][1]["reason"]
    assert "each step keeps the system working" not in res["verdict"]
    assert res["verdict"].startswith("Step 1 could not be measured: worker is left out")
    rows = [(g.kind, g.subject) for g in GapStore(pdir).open()]
    assert ("state_not_measured", "worker") in rows
    assert leftover(marker_for(tmp_path)) == []


# ---- I1 -------------------------------------------------------------------------------------------

async def test_i1_the_order_counts_only_a_seam_test_proven_to_cross(tmp_path):
    parts = system(tmp_path, stand_in=True, worker=False)
    commit(tmp_path / "site", {".glyph/seams/jobs.yaml":
                               seam_yaml("jobs list", "GET /api/jobs", "-c 'import sys; sys.exit(0)'")},
           "a test that proves nothing")
    git(tmp_path / "api", "checkout", "-q", "-b", "feature")
    commit(tmp_path / "api", {"server.py": api_server(("/api/other",))}, "drop /api/jobs")
    res = await _order(tmp_path, parts)
    assert [s["verdict"] for s in res["states"]] == ["not_measured", "not_measured"]
    assert "each step keeps the system working" not in res["verdict"]
    assert res["verdict"].startswith("Step 1 could not be measured: no test that passed is proven "
                                     "to cross its seam")
    assert "passes with api stopped" in res["states"][1]["reason"]
    assert "$GLYPH_PRODUCER_URL" in res["states"][1]["reason"]


async def test_i1_a_crossing_test_still_counts(tmp_path):
    parts = system(tmp_path, stand_in=True, worker=False)
    git(tmp_path / "api", "checkout", "-q", "-b", "feature")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", "/api/v2/jobs"))}, "add v2")
    res = await _order(tmp_path, parts)
    assert [s["verdict"] for s in res["states"]] == ["deployable", "deployable"]
    assert res["states"][1]["counted"] == ["seam site/.glyph/seams/jobs.yaml"]


# ---- I2 -------------------------------------------------------------------------------------------

async def test_i2_a_check_red_at_the_base_is_inherited_not_charged(tmp_path):
    parts = system(tmp_path, stand_in=True, worker=False)
    commit(tmp_path / "site", {"package.json": json.dumps(
        {"scripts": {"test": "echo 'suite red since forever'; exit 1"}})}, "red suite")
    git(tmp_path / "site", "checkout", "-q", "-b", "feature")
    commit(tmp_path / "site", {"README.md": "a harmless doc change\n"}, "doc")
    res = await _order(tmp_path, parts)
    assert res["states"][0]["checks"] == 1                      # the base ran the check
    assert res["states"][1]["inherited"] == ["site's npm test"]
    assert res["states"][1]["verdict"] == "deployable"
    assert res["change_broken"] is False
    assert not res["verdict"].startswith("The change itself does not work")
    assert "Already failing at the base, not charged to any step: site's npm test." in res["verdict"]


# ---- I3 -------------------------------------------------------------------------------------------

async def test_i3_a_second_cancel_still_reaps_every_group(tmp_path):
    marker = marker_for(tmp_path)
    parts = system(tmp_path, stand_in=True)                  # api, site, worker stand-in: 3 groups
    up = asyncio.Event()

    async def go():
        async with whole_system("p1", parts, project_dir=str(tmp_path / "pdir"), smoke=smoke,
                                run_command=Commands(), gaps=None):
            up.set()
            await asyncio.sleep(3600)

    task = asyncio.create_task(go())
    try:
        async with asyncio.timeout(60):
            await up.wait()
        assert len(leftover(marker)) == 3
        task.cancel()                           # the run is stopped
        await asyncio.sleep(0.01)               # its finally has started stop() under a shield
        me = asyncio.current_task()
        for t in asyncio.all_tasks():           # what asyncio.run does to every task at shutdown
            if t is not me:
                t.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(1.0)
        assert leftover(marker) == []
    finally:
        _kill(marker)


async def test_i3_every_group_is_recorded_under_glyph_home_until_it_is_reaped(tmp_path):
    from glyph import config
    parts = system(tmp_path, stand_in=True, worker=False)
    records = Path(config.GLYPH_HOME) / "whole" / "groups"
    async with whole_system("p1", parts, project_dir=str(tmp_path / "pdir"), smoke=smoke,
                            run_command=Commands()) as run:
        pgids = sorted(pg for _p, pg in run._procs.values())
        assert sorted(int(f.stem) for f in records.glob("*.json")) == pgids
        rec = json.loads((records / f"{pgids[0]}.json").read_text())
        assert rec["owner"] == os.getpid() and rec["command"]
    assert list(records.glob("*.json")) == []


async def test_i3_boot_reaps_a_group_a_dead_glyph_left_behind(tmp_path):
    from glyph import config
    from glyph.whole import groups
    marker = marker_for(tmp_path) + "boot"
    cmd = f"{PY} -c 'import time; time.sleep(120)' --marker {marker}"
    proc = subprocess.Popen(cmd, shell=True, start_new_session=True)
    dead = subprocess.Popen(["true"])
    dead.wait()
    try:
        groups.register(proc.pid, cmd, str(tmp_path))
        groups._LIVE.discard(proc.pid)                      # as if another process had owned it
        rec = Path(config.GLYPH_HOME) / "whole" / "groups" / f"{proc.pid}.json"
        data = json.loads(rec.read_text())
        data["owner"] = dead.pid                            # ... and had died
        rec.write_text(json.dumps(data))
        assert leftover(marker)
        assert groups.reap_stale() == [proc.pid]
        proc.wait(timeout=10)
        assert leftover(marker) == [] and not rec.exists()
    finally:
        _kill(marker)


def test_i3_a_recycled_group_id_is_never_signalled(tmp_path):
    from glyph import config
    from glyph.whole import groups
    marker = marker_for(tmp_path) + "other"
    proc = subprocess.Popen(f"{PY} -c 'import time; time.sleep(60)' --marker {marker}", shell=True,
                            start_new_session=True)
    dead = subprocess.Popen(["true"])
    dead.wait()
    try:
        d = Path(config.GLYPH_HOME) / "whole" / "groups"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{proc.pid}.json").write_text(json.dumps(
            {"pgid": proc.pid, "command": "some-other-program --serve", "owner": dead.pid}))
        assert groups.reap_stale() == []
        assert leftover(marker)                              # not ours any more: left alone
    finally:
        proc.kill()
        _kill(marker)


# ---- I4 -------------------------------------------------------------------------------------------

def test_i4_a_changed_dev_script_or_recipe_changes_the_fingerprint(tmp_path):
    for name, before, after in (
            ("package.json", json.dumps({"scripts": {"dev": "node server.js"}}),
             json.dumps({"scripts": {"dev": "node server.js --port 0 --host 127.0.0.1"}})),
            ("Makefile", "dev:\n\tnode server.js\n", "dev:\n\tnode server.js --fixed\n"),
            ("compose.yaml", "services:\n  db:\n    image: a\n", "services:\n  db:\n    image: b\n")):
        a, b = tmp_path / f"{name}-a", tmp_path / f"{name}-b"
        a.mkdir()
        b.mkdir()
        (a / name).write_text(before)
        (b / name).write_text(after)
        (a / "docs").mkdir()
        (b / "docs").mkdir()
        fa = part_fingerprints([("web", str(a)), ("docs", str(a / "docs"))])["web"]
        fb = part_fingerprints([("web", str(b)), ("docs", str(b / "docs"))])["web"]
        assert fa != fb, name
    # and a change to something that is not a start instruction does not ask again
    web = [("web", str(tmp_path / "Makefile-a")), ("docs", str(tmp_path / "Makefile-a" / "docs"))]
    before = part_fingerprints(web)["web"]
    (tmp_path / "Makefile-a" / "README.md").write_text("words\n")
    assert part_fingerprints(web)["web"] == before


# ---- I5 -------------------------------------------------------------------------------------------

def test_i5_the_tool_names_the_producer_address_contract():
    assert "$GLYPH_PRODUCER_URL" in WholeSystemTool.description
    assert "never hard-code" in WholeSystemTool.description


async def test_i5_a_test_that_passes_without_its_producer_is_told_the_contract(tmp_path):
    parts = system(tmp_path, stand_in=True, worker=False)
    commit(tmp_path / "site", {".glyph/seams/jobs.yaml":
                               seam_yaml("jobs list", "GET /api/jobs", "-c 'print(1)'")})
    _allowed(tmp_path / "pdir")
    res = await run_seams("p1", parts, project_dir=str(tmp_path / "pdir"), asker=None,
                          smoke=smoke, run_command=Commands())
    [r] = res["results"]
    assert r["verdict"] == "not_crossing" and "$GLYPH_PRODUCER_URL" in r["reason"]


# ---- I6 -------------------------------------------------------------------------------------------

async def test_i6_a_held_port_is_its_own_outcome_never_asked_never_a_gap(tmp_path):
    import socket
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen(1)
    port = held.getsockname()[1]
    try:
        m = marker_for(tmp_path)
        make_repo(tmp_path / "svc", {"Procfile": f"web: {PY} -m http.server --port {port} "
                                                 f"--marker {m}\n"})
        parts = [("api", api_repo(tmp_path / "api", m)), ("svc", str(tmp_path / "svc"))]
        pdir = str(tmp_path / "pdir")
        _allowed(pdir)
        asker = NeverAsk()
        res = await run_check("p1", parts, project_dir=pdir, asker=asker, smoke=smoke,
                              run_command=Commands())
        assert asker.calls == []
        by = {p["part"]: p for p in res["parts"]}
        assert by["svc"]["state"] == "left_out"
        why = {p["part"]: p["why"] for p in res["left_out"]}["svc"]
        assert why.startswith(f"port {port} is in use by pid {os.getpid()}")
        assert why.endswith("try again when it is free")
        assert not GapStore(pdir).open()
        assert "whole_system.down.svc" not in ProjectFacts(pdir)._load()
    finally:
        held.close()


async def test_i6_an_exit_that_could_not_bind_is_a_held_port_too(tmp_path):
    m = marker_for(tmp_path)
    make_repo(tmp_path / "svc", {
        "bind.py": "import sys\nprint('Error: listen EADDRINUSE: address already in use "
                   "127.0.0.1:4555', flush=True)\nsys.exit(1)\n",
        "Procfile": f"web: {PY} bind.py --marker {m}\n"})
    parts = [("api", api_repo(tmp_path / "api", m)), ("svc", str(tmp_path / "svc"))]
    pdir = str(tmp_path / "pdir")
    _allowed(pdir)
    res = await run_check("p1", parts, project_dir=pdir, asker=NeverAsk(), smoke=smoke,
                          run_command=Commands())
    row = {p["part"]: p for p in res["parts"]}["svc"]["services"][0]
    assert row["state"] == "port-in-use" and row["reason"].startswith("port 4555 is in use")
    assert "part_would_not_start" not in {g.kind for g in GapStore(pdir).open()}


# ---- I7 -------------------------------------------------------------------------------------------

async def test_i7_a_service_that_ignores_sigterm_is_killed(tmp_path, monkeypatch):
    monkeypatch.setattr(whole_run, "STOP_GRACE", 0.5)
    m = marker_for(tmp_path)
    make_repo(tmp_path / "stubborn", {
        "stubborn.py": ("import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                        "print('listening on http://127.0.0.1:1', flush=True)\n"
                        "while True: time.sleep(1)\n"),
        "Procfile": f"web: {PY} stubborn.py --marker {m}\n"})
    parts = [("api", api_repo(tmp_path / "api", m)), ("stubborn", str(tmp_path / "stubborn"))]
    try:
        async with whole_system("p1", parts, project_dir=str(tmp_path / "pdir"), smoke=smoke,
                                run_command=Commands()) as run:
            assert [r.state for r in run.rows_for("stubborn")] == ["ready"]
        await asyncio.sleep(0.3)
        assert leftover(m) == []
    finally:
        _kill(m)


async def test_i7_a_state_where_every_test_is_red_at_every_state_is_not_measured(tmp_path):
    parts = system(tmp_path, stand_in=True, worker=False)
    commit(tmp_path / "site", {".glyph/seams/jobs.yaml":
                               seam_yaml("always red", "GET /api/jobs", "-c 'import sys; sys.exit(1)'")})
    git(tmp_path / "api", "checkout", "-q", "-b", "feature")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", "/api/v2/jobs"))}, "add v2")
    res = await _order(tmp_path, parts)
    assert [s["verdict"] for s in res["states"]] == ["not_deployable", "not_measured"]
    assert res["states"][1]["reason"] == "every test that ran was already red at the base"


# ---- carried rulings ----------------------------------------------------------------------------

async def test_a_live_run_without_the_persons_yes_starts_nothing(tmp_path):
    parts = system(tmp_path, stand_in=True, worker=False)
    pdir = str(tmp_path / "pdir")
    res = await run_check("p1", parts, project_dir=pdir, asker=None, smoke=smoke,
                          run_command=Commands())
    assert res["ok"] is False and res["not_measured"] is True
    assert "--allow-live" in res["error"]
    assert not (Path(pdir) / "whole" / "runs").exists()           # nothing was started
    assert [g.kind for g in GapStore(pdir).open()] == ["live_run_not_allowed"]
    res = await run_seams("p1", parts, project_dir=pdir, asker=None, smoke=smoke,
                          run_command=Commands())
    assert res["not_measured"] is True


async def test_the_yes_is_asked_once_and_remembered_with_its_source(tmp_path):
    parts = system(tmp_path, stand_in=True, worker=False)
    pdir = str(tmp_path / "pdir")
    asked = []

    async def asker(question, options=None):
        asked.append((question, list(options or [])))
        return options[0]

    res = await run_check("p1", parts, project_dir=pdir, asker=asker, smoke=smoke,
                          run_command=Commands())
    assert res["ok"] is True and len(asked) == 1
    assert "in your checkouts" in asked[0][0] and asked[0][1][0].endswith("(recommended)")
    fact = ProjectFacts(pdir).get("whole_system.live_run")
    assert (fact.value, fact.source) == ("yes", "asked")
    await run_check("p1", parts, project_dir=pdir, asker=asker, smoke=smoke, run_command=Commands())
    assert len(asked) == 1
    assert "live_run_not_allowed" not in {g.kind for g in GapStore(pdir).all() if not g.resolved_at}


async def test_a_no_is_not_remembered_and_starts_nothing(tmp_path):
    parts = system(tmp_path, stand_in=True, worker=False)
    pdir = str(tmp_path / "pdir")

    async def no(question, options=None):
        return options[1]

    res = await run_check("p1", parts, project_dir=pdir, asker=no, smoke=smoke,
                          run_command=Commands())
    assert res["ok"] is False and res["answers"]["live_run"].startswith("No")
    assert ProjectFacts(pdir).get("whole_system.live_run") is None
    assert not (Path(pdir) / "whole" / "runs").exists()


def test_the_cli_says_yes_with_allow_live(monkeypatch):
    import argparse

    import httpx

    from glyph import cli
    seen = {}

    def handler(request):
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json={"ok": True, "verdict": "v", "parts": []})

    monkeypatch.setattr(cli, "server_up", lambda: True)
    monkeypatch.setattr(cli, "_client", lambda: httpx.Client(base_url=cli.BASE,
                                                             transport=httpx.MockTransport(handler)))
    cli.cmd_system(argparse.Namespace(op="check", project="px", show=False, allow_live=True))
    assert seen["params"] == {"allow_live": "true"}


def test_the_route_remembers_allow_live_with_its_source(monkeypatch):
    from fastapi.testclient import TestClient

    import glyph.tools.whole_system as ws_mod
    from glyph import server

    async def fake(project_id, parts, **kw):
        return {"ok": True}

    monkeypatch.setattr(ws_mod, "run_check", fake)
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        client.post(f"/api/projects/{pid}/whole/check?allow_live=true")
        fact = ProjectFacts(server.project_dir(pid)).get("whole_system.live_run")
    assert fact.value == "yes" and "--allow-live" in fact.source


# ---- Minors --------------------------------------------------------------------------------------

def test_m1_unproven_marks_the_groups_either_side_of_a_gap():
    steps = [Step(["a"]), Step(["b"]), Step(["c"])]
    st = lambda k, v, **kw: StateResult(k=k, parts_at_tip=[], verdict=v, **kw)  # noqa: E731
    res = _conclude(steps, [st(0, "deployable"), st(1, "deployable"),
                            st(2, "not_measured", reason="b did not start"),
                            st(3, "deployable")], True)
    assert res.deploy_plan == [["a"], ["b"], ["c"]]
    assert res.unproven == [True, True, True]
    res = _conclude(steps, [st(0, "deployable"), st(1, "deployable"), st(2, "deployable"),
                            st(3, "deployable")], True)
    assert res.unproven == [False, False, False]


def test_m10_a_failure_before_a_gap_keeps_its_reason_and_counts_span_every_step():
    steps = [Step(["a"]), Step(["b"])]
    st = lambda k, v, **kw: StateResult(k=k, parts_at_tip=["a"], verdict=v, **kw)  # noqa: E731
    res = _conclude(steps, [st(0, "deployable"),
                            st(1, "not_deployable", failed=["'t'"], output="boom 404"),
                            st(2, "not_measured", reason="b did not start")], True)
    assert "before that" in res.reasons[0] and "'t' fails (boom 404)" in res.reasons[0]
    res = _conclude(steps, [st(0, "deployable"),
                            st(1, "deployable", counted=["seam x/1", "check a: t"]),
                            st(2, "deployable", counted=["seam x/2"])], True)
    assert "(2 seam tests proven to cross, 1 check)" in res.verdict


async def test_m1_a_second_run_of_one_project_is_refused_not_raced(tmp_path):
    parts = system(tmp_path, stand_in=True, worker=False)
    async with whole_system("p1", parts, project_dir=str(tmp_path / "pdir"), smoke=smoke,
                            run_command=Commands()):
        from glyph.whole.run import RunBusy
        with pytest.raises(RunBusy):
            async with whole_system("p1", parts, project_dir=str(tmp_path / "pdir"), smoke=smoke,
                                    run_command=Commands()):
                pass
        _allowed(tmp_path / "pdir")
        res = await run_check("p1", parts, project_dir=str(tmp_path / "pdir"), asker=None,
                              smoke=smoke, run_command=Commands())
        assert res == {"ok": False, "error": "another test run of this project is running; try "
                                             "again when it has finished"}
    assert leftover(marker_for(tmp_path)) == []


async def test_m1_m2_seen_in_producer_output_is_false_when_the_producer_never_saw_it(tmp_path):
    m = marker_for(tmp_path)
    parts = [("api", api_repo(tmp_path / "api", m)), ("site", site_repo(tmp_path / "site", m,
                                                                        seams=False))]
    commit(tmp_path / "site", {
        "connect.py": ("import os, socket, sys, urllib.parse\n"
                       "u = urllib.parse.urlparse(os.environ['GLYPH_PRODUCER_URL'])\n"
                       "try:\n    socket.create_connection((u.hostname, u.port), 3).close()\n"
                       "except OSError:\n    sys.exit(1)\n"),
        ".glyph/seams/jobs.yaml": seam_yaml("reachable", "GET /api/jobs", "connect.py")})
    _allowed(tmp_path / "pdir")
    res = await run_seams("p1", parts, project_dir=str(tmp_path / "pdir"), asker=None, smoke=smoke,
                          run_command=Commands())
    [r] = res["results"]
    assert (r["verdict"], r["seen_in_producer_output"]) == ("crosses", False)


async def test_m2_a_chatty_producer_still_shows_the_request(tmp_path):
    m = marker_for(tmp_path)
    files = api_files(m)
    files["server.py"] = files["server.py"].replace(
        'if __name__ == "__main__":', 'print("x" * 200000, flush=True)\nif __name__ == "__main__":')
    make_repo(tmp_path / "api", files)
    parts = [("api", str(tmp_path / "api")), ("site", site_repo(tmp_path / "site", m))]
    _allowed(tmp_path / "pdir")
    res = await run_seams("p1", parts, project_dir=str(tmp_path / "pdir"), asker=None, smoke=smoke,
                          run_command=Commands())
    [r] = res["results"]
    assert (r["verdict"], r["seen_in_producer_output"]) == ("crosses", True)


def test_m3_a_part_where_nothing_started_is_not_ready():
    run = WholeRun(project_id="p", run_dir="", parts=[("ed", "/x"), ("api", "/y")])
    run.services = [ServiceRun(name="ed/godot-editor", part="ed", where="app", source="detected",
                               state="skipped", reason="an editor"),
                    ServiceRun(name="api/web", part="api", where="host", source="detected",
                               state="ready", reason="")]
    assert part_state(run, "ed") == "nothing_to_start"
    assert part_state(run, "api") == "ready"


async def test_m5_a_cancel_waits_for_the_copy_it_started(tmp_path):
    import threading

    from glyph.whole.order import to_completion
    import time
    done = threading.Event()

    def slow():
        time.sleep(0.4)
        (tmp_path / "late").write_text("x")
        done.set()

    task = asyncio.create_task(to_completion(slow))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert done.is_set() and (tmp_path / "late").exists()


async def test_m5_an_order_sweeps_work_dirs_an_earlier_one_left(tmp_path):
    parts = system(tmp_path, stand_in=True, worker=False)
    stale = tmp_path / "pdir" / "whole" / "order-20200101T000000Z-dead00" / "state-0" / "api"
    stale.mkdir(parents=True)
    await _order(tmp_path, parts)
    assert not list((tmp_path / "pdir" / "whole").glob("order-*"))


async def test_m6_a_base_that_could_not_be_read_is_said(tmp_path, monkeypatch):
    import glyph.whole.order as order_mod
    real = order_mod.materialize

    def failing(root, sha, dest):
        if f"{os.sep}base{os.sep}" in dest:
            return "git archive of abc failed: nope"
        return real(root, sha, dest)

    monkeypatch.setattr(order_mod, "materialize", failing)
    parts = system(tmp_path, stand_in=True, worker=False)
    git(tmp_path / "api", "checkout", "-q", "-b", "feature")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", "/api/v2/jobs"))}, "add v2")
    res = await _order(tmp_path, parts)
    assert "The base of api could not be read" in res["verdict"]


async def test_m7_a_shared_container_is_named_in_the_order(tmp_path):
    m = marker_for(tmp_path)
    parts = system(tmp_path, stand_in=True, worker=False)
    make_repo(tmp_path / "db", {"compose.yaml": "services:\n  db:\n    image: postgres\n"})
    parts.append(("db", str(tmp_path / "db")))
    git(tmp_path / "api", "checkout", "-q", "-b", "feature")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", "/api/v2/jobs"))}, "add v2")
    running = json.dumps({"Service": "db", "State": "running"})
    res = await run_order("p1", parts, project_dir=str(tmp_path / "pdir"), line="main", smoke=smoke,
                          run_command=Commands(fake={("docker", "compose", "ps"): running}))
    assert "db ran as the person's own container in every state" in res["verdict"]
    # a changed compose part's tip cannot run: its step is not measured
    git(tmp_path / "db", "checkout", "-q", "-b", "feature")
    commit(tmp_path / "db", {"compose.yaml": "services:\n  db:\n    image: postgres:17\n"})
    res = await run_order("p1", parts, project_dir=str(tmp_path / "pdir"), line="main", smoke=smoke,
                          run_command=Commands(fake={("docker", "compose", "ps"): running}))
    db_state = next(s for s in res["states"] if "db" in s["parts_at_tip"])
    assert db_state["verdict"] == "not_measured"
    assert "does not switch to db's tip" in db_state["reason"]
    assert leftover(m) == []


def test_m8_a_tree_that_differs_from_the_checkout_is_named(tmp_path):
    from glyph.whole.order import materialize, tree_notes
    make_repo(tmp_path / "r", {".gitattributes": "tests/** export-ignore\n", "tests/t.py": "x\n",
                               "big.bin": "version https://git-lfs.github.com/spec/v1\noid sha256:0\n",
                               "a.py": "a\n"})
    sha = git(tmp_path / "r", "rev-parse", "HEAD").strip()
    dest = str(tmp_path / "out")
    assert materialize(str(tmp_path / "r"), sha, dest) == ""
    notes = tree_notes(str(tmp_path / "r"), sha, dest)
    assert any("export-ignore" in n and "tests/t.py" in n for n in notes)
    assert any("Git LFS pointer" in n and "big.bin" in n for n in notes)


async def test_m11_a_seam_that_stops_changing_resolves_its_row(tmp_path):
    m = marker_for(tmp_path)
    parts = [("api", api_repo(tmp_path / "api", m)), ("site", site_repo(tmp_path / "site", m))]
    git(tmp_path / "api", "checkout", "-q", "-b", "feature")
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", "/api/work"))}, "add work")
    from tests.backend.whole_fixtures import site_main
    git(tmp_path / "site", "checkout", "-q", "-b", "feature")
    commit(tmp_path / "site", {"main.py": site_main(("/api/jobs", "/api/work"))}, "call work")
    pdir = str(tmp_path / "pdir")
    _allowed(pdir)
    await run_seams("p1", parts, project_dir=pdir, asker=None, line="main", smoke=smoke,
                    run_command=Commands())
    assert ("seam_untested", "GET /api/work") in [(g.kind, g.subject) for g in GapStore(pdir).open()]
    for n in ("api", "site"):
        git(tmp_path / n, "checkout", "-q", "main")        # the change is gone
    await run_seams("p1", parts, project_dir=pdir, asker=None, line="main", smoke=smoke,
                    run_command=Commands())
    assert "seam_untested" not in {g.kind for g in GapStore(pdir).open()}


def test_m12_secrets_in_process_output_are_masked(tmp_path):
    from glyph.knowledge.gaps import mask_secrets
    text = "connect postgres://app:hunter2@db:5432/x failed; DB_PASSWORD=hunter2 API_KEY: abc123"
    masked = mask_secrets(text)
    assert "hunter2" not in masked and "abc123" not in masked
    assert "postgres://app:***@db" in masked and "monkey=1" in mask_secrets("monkey=1")
    g = GapStore(tmp_path).record("part_would_not_start", part="w", subject="w", evidence=text)
    assert "hunter2" not in g.evidence


async def test_m12_the_question_to_the_person_is_masked(tmp_path):
    m = marker_for(tmp_path)
    make_repo(tmp_path / "svc", {
        "fail.py": "import sys\nprint('cannot reach postgres://app:hunter2@db/x', flush=True)\n"
                   "sys.exit(1)\n",
        "Procfile": f"web: {PY} fail.py --marker {m}\n"})
    parts = [("api", api_repo(tmp_path / "api", m)), ("svc", str(tmp_path / "svc"))]
    pdir = str(tmp_path / "pdir")
    _allowed(pdir)
    asked = []

    async def asker(question, options=None):
        asked.append(question)
        return ""

    await run_check("p1", parts, project_dir=pdir, asker=asker, smoke=smoke, run_command=Commands())
    assert asked and all("hunter2" not in q for q in asked)
    assert all("hunter2" not in g.evidence for g in GapStore(pdir).all())


async def test_m13_a_review_run_does_not_ask_through_whole_system(db, tmp_path, monkeypatch):
    from tests.backend.test_release_gap import _AnsweringApprovals, _engine_run
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S", kind="review")
    built, _store, _eng = await _engine_run(db, tmp_path, monkeypatch, parts=2,
                                            approvals=_AnsweringApprovals())
    tool = built[0].get("whole_system")
    assert tool is not None and tool.asker is None
