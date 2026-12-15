"""The daemon, the permissions and the connection — with fake runners. Under the test net every one
of them refuses before any process starts."""
from __future__ import annotations

import json
import plistlib
from pathlib import Path

import pytest

from glyph import config
from glyph.plugins.computer import driver


class Spy:
    def __init__(self, answers=None):
        self.calls: list[list[str]] = []
        self.answers = list(answers or [])

    async def __call__(self, argv):
        self.calls.append(list(argv))
        return self.answers.pop(0) if self.answers else (0, "")


@pytest.fixture
def lifted(monkeypatch, tmp_path):
    """The fence lifted for a temp /Applications only — never the real one."""
    apps = tmp_path / "Applications"
    assert str(driver.APPLICATIONS).startswith(str(tmp_path))
    monkeypatch.setattr(driver, "APPLICATIONS", apps)
    monkeypatch.setattr(driver, "ALLOW_REAL_DRIVER", True)
    return apps


async def test_under_the_net_nothing_starts():
    spy = Spy()
    with pytest.raises(driver.RealDriverForbidden):
        await driver.ensure_daemon(run=spy, open_app=spy, wait_s=0.1)
    with pytest.raises(driver.RealDriverForbidden):
        await driver.permissions(run=spy)
    with pytest.raises(driver.RealDriverForbidden):
        await driver.request_permissions(run=spy)
    with pytest.raises(driver.RealDriverForbidden):
        driver.real_manager()
    with pytest.raises(driver.RealDriverForbidden):
        await driver.run_to_end(["/usr/bin/true"])
    assert spy.calls == []


async def test_a_running_daemon_is_left_alone(lifted):
    run, opener = Spy([(0, "cua-driver daemon is running (pid 7)")]), Spy()
    await driver.ensure_daemon(run=run, open_app=opener, wait_s=1, poll=0.01)
    assert run.calls == [[str(driver.binary_path()), "status"]]
    assert opener.calls == []


async def test_a_stopped_daemon_is_opened_in_the_background_exactly_so(lifted):
    run = Spy([(1, "cua-driver daemon is not running"), (1, "not running"), (0, "running")])
    opener = Spy([(0, "")])
    await driver.ensure_daemon(run=run, open_app=opener, wait_s=2, poll=0.01)
    assert opener.calls == [["/usr/bin/open", "-n", "-g", "-a", str(driver.app_path()),
                             "--args", "serve"]]


async def test_a_daemon_that_never_answers_is_an_error(lifted):
    run = Spy([(1, "not running")] * 1000)
    with pytest.raises(RuntimeError, match="Cua Driver did not start"):
        await driver.ensure_daemon(run=run, open_app=Spy([(0, "")]), wait_s=0.1, poll=0.01)


@pytest.mark.parametrize("out, expect", [
    (json.dumps({"accessibility": True, "screen_recording": False}), (True, False)),
    # the REAL `cua-driver permissions status --json` (acceptance run 1): `source` is an object
    ((Path(__file__).parent / "real_shapes" / "permissions_status.json").read_text(), (True, True)),
    (json.dumps({"weird": 1}), (None, None)),
    ("not json at all", (None, None)),
])
async def test_permissions_parse_and_unknown_is_never_granted(lifted, out, expect):
    run = Spy([(0, out)])
    p = await driver.permissions(run=run)
    assert (p["accessibility"], p["screen_recording"]) == expect
    assert run.calls == [[str(driver.binary_path()), "permissions", "status", "--json"]]


async def test_a_failing_permissions_command_reads_unknown(lifted):
    p = await driver.permissions(run=Spy([(1, "boom")]))
    assert (p["accessibility"], p["screen_recording"]) == (None, None)


async def test_request_permissions_runs_the_grant_command(lifted):
    run = Spy([(0, "ok")])
    await driver.request_permissions(run=run)
    assert run.calls == [[str(driver.binary_path()), "permissions", "grant"]]


def test_the_real_manager_is_one_stdio_config_never_direct(lifted):
    mgr = driver.real_manager()
    cfg = mgr.config("cua-driver")
    assert cfg.transport == "stdio" and cfg.command == str(driver.binary_path())
    assert cfg.args == ["mcp"] and "--direct" not in cfg.args
    assert cfg.trusted is False
    assert cfg.call_timeout == config.COMPUTER_CALL_TIMEOUT
    assert cfg.connect_timeout == config.COMPUTER_CONNECT_TIMEOUT
    assert [s["name"] for s in mgr.status()] == ["cua-driver"]


def test_the_drivers_bundle_and_version_are_read_from_its_info_plist(lifted):
    assert driver.bundle_id() is None and driver.app_version() is None
    contents = driver.app_path() / "Contents"
    contents.mkdir(parents=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.trycua.CuaDriver",
                                                          "CFBundleShortVersionString": "0.29.1"}))
    assert driver.bundle_id() == "com.trycua.CuaDriver"
    assert driver.app_version() == "0.29.1"


async def test_run_to_end_bounds_and_reports(lifted):
    rc, out = await driver.run_to_end(["/bin/echo", "hi"])
    assert rc == 0 and out.strip() == "hi"
    rc, out = await driver.run_to_end(["/bin/sleep", "5"], timeout=0.2)
    assert rc != 0 and "timed out" in out
