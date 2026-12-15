import pytest
from glyph.devenv.plan import Service
from glyph.devenv.ready import check_ready


async def _no_pane():
    return ""


async def _no_smoke(url):
    return {"passed": False, "output": "no answer"}


async def _no_run(argv, cwd):
    return ""


async def test_a_log_line_is_what_makes_a_watch_process_ready(tmp_path):
    # a watch process opens no port and never finishes; a line just appears
    svc = Service(name="web", where="in-container", start="pnpm dev", ready={"log": "ready in"})

    async def pane():
        return "$ pnpm dev\n  ▲ Next.js 15\n - Local: http://localhost:3000\n ✓ ready in 1.2s\n"
    res = await check_ready(svc, cwd=".", pane_text=pane, run_command=_no_run, smoke=_no_smoke)
    assert res["ready"] is True


async def test_a_log_line_that_has_not_appeared_yet_is_not_ready():
    svc = Service(name="web", where="host", start="x", ready={"log": "ready in"})
    res = await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=_no_run, smoke=_no_smoke)
    assert res["ready"] is False and "ready in" in res["reason"]


async def test_http_readiness_reuses_the_gates_boot_smoke():
    svc = Service(name="web", where="host", start="x", ready={"http": "http://localhost:3000"})

    async def ok(url):
        return {"passed": True, "output": f"GET {url} -> 200"}
    assert (await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=_no_run, smoke=ok))["ready"] is True

    async def bad(url):
        return {"passed": False, "output": f"GET {url} -> 502"}
    assert (await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=_no_run, smoke=bad))["ready"] is False


async def test_compose_healthy_reads_compose_ps():
    svc = Service(name="db", where="compose", start="x", container="db-1", ready={"compose_healthy": "db"})

    async def ps(argv, cwd):
        return '{"Service":"db","Health":"healthy"}\n'
    assert (await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=ps, smoke=_no_smoke))["ready"] is True

    async def starting(argv, cwd):
        return '{"Service":"db","Health":"starting"}\n'
    res = await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=starting, smoke=_no_smoke)
    assert res["ready"] is False


async def test_compose_healthy_accepts_a_single_json_array_line():
    # some Compose versions emit one JSON array instead of one object per line
    svc = Service(name="db", where="compose", start="x", ready={"compose_healthy": "db"})

    async def ps_array(argv, cwd):
        return '[{"Service":"db","Health":"healthy"}]'
    res = await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=ps_array, smoke=_no_smoke)
    assert res["ready"] is True


async def test_compose_healthy_does_not_raise_on_garbage_output():
    svc = Service(name="db", where="compose", start="x", ready={"compose_healthy": "db"})

    async def ps_garbage(argv, cwd):
        return "not json at all"
    res = await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=ps_garbage, smoke=_no_smoke)
    assert res["ready"] is False


async def test_port_readiness_goes_through_smoke_with_localhost_url():
    svc = Service(name="web", where="host", start="x", ready={"port": 4000})

    async def ok(url):
        assert url == "http://localhost:4000"
        return {"passed": True, "output": f"GET {url} -> 200"}
    assert (await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=_no_run, smoke=ok))["ready"] is True

    async def bad(url):
        assert url == "http://localhost:4000"
        return {"passed": False, "output": f"GET {url} -> refused"}
    assert (await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=_no_run, smoke=bad))["ready"] is False


async def test_an_unrecognised_readiness_kind_is_reported_not_ready_and_named():
    # a typo like `logs` instead of `log` must never report a still-booting service as up
    svc = Service(name="web", where="host", start="x", ready={"logs": "x", "timeout": 60})
    res = await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=_no_run, smoke=_no_smoke)
    assert res["ready"] is False
    assert "logs" in res["reason"]


async def test_compose_healthy_runs_docker_compose_ps_in_the_given_cwd_not_the_container_name():
    # docker compose resolves the compose file from cwd — passing the container name there
    # would look in the wrong place. Capture what cwd the fake run_command actually receives.
    svc = Service(name="db", where="compose", start="x", container="db-1", ready={"compose_healthy": "db"})
    seen = {}

    async def ps(argv, cwd):
        seen["cwd"] = cwd
        return '{"Service":"db","Health":"healthy"}\n'

    await check_ready(svc, cwd="/srv/myproject", pane_text=_no_pane, run_command=ps, smoke=_no_smoke)
    assert seen["cwd"] == "/srv/myproject"
    assert seen["cwd"] != svc.container


async def test_a_service_with_no_readiness_declared_is_ready_once_started():
    """Nothing to wait for is not a failure — it is a service that says nothing about itself."""
    svc = Service(name="x", where="host", start="x", ready={})
    assert (await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=_no_run, smoke=_no_smoke))["ready"] is True


_STATUS_TEMPLATE = "Connected projects: 1\n1. p (active)\n   Path: {root}/\n"


async def test_the_editor_is_ready_when_fennara_reports_this_project_connected(tmp_path):
    svc = Service(name="godot-editor", where="host", start="godot --editor",
                  ready={"fennara": str(tmp_path)})

    async def status():
        return _STATUS_TEMPLATE.format(root=tmp_path)

    res = await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=_no_run,
                            smoke=_no_smoke, fennara_status=status)
    assert res["ready"] is True


async def test_another_projects_editor_does_not_make_this_one_ready(tmp_path):
    svc = Service(name="godot-editor", where="host", start="godot --editor",
                  ready={"fennara": str(tmp_path / "mine")})

    async def status():
        return _STATUS_TEMPLATE.format(root=tmp_path / "theirs")

    res = await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=_no_run,
                            smoke=_no_smoke, fennara_status=status)
    assert res["ready"] is False
    assert "connect" in res["reason"]


async def test_two_editors_on_one_project_says_so_instead_of_waiting(tmp_path):
    svc = Service(name="godot-editor", where="host", start="godot --editor",
                  ready={"fennara": str(tmp_path)})

    async def status():
        return "Status: failed\nError: ambiguous_project_binding\n"

    res = await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=_no_run,
                            smoke=_no_smoke, fennara_status=status)
    assert res["ready"] is False
    assert "two Godot editors" in res["reason"]


async def test_with_no_way_to_ask_fennara_the_answer_is_not_ready_not_ready_by_default(tmp_path):
    # The same rule as an unrecognised kind: a check we cannot run is never a green light.
    svc = Service(name="godot-editor", where="host", start="godot --editor",
                  ready={"fennara": str(tmp_path)})
    res = await check_ready(svc, cwd=".", pane_text=_no_pane, run_command=_no_run,
                            smoke=_no_smoke)
    assert res["ready"] is False
    assert "ask Fennara" in res["reason"]
