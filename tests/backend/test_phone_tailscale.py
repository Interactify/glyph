"""`tailscale serve` on/off. The real binary is never run: a stub script sits first on PATH."""
from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

import pytest

from glyph.phone import tailscale as ts_mod
from glyph.phone.tailscale import serve_off, serve_on, serve_status

FIX = Path(__file__).parent / "fixtures" / "tailscale"

STUB = """#!/bin/sh
echo "$@" >> "$TS_LOG"
[ -n "$TS_PIDFILE" ] && echo $$ > "$TS_PIDFILE"
[ -n "$TS_SLEEP" ] && exec sleep "$TS_SLEEP"
if [ "$1 $2 $3" = "serve status --json" ]; then
  cat "$TS_STATUS_FILE"
  exit 0
fi
if [ "$1" = "serve" ]; then
  [ -n "$TS_STDERR" ] && echo "$TS_STDERR" >&2
  if [ "${TS_EXIT:-0}" = "0" ] && [ -n "$TS_AFTER_FILE" ]; then cp "$TS_AFTER_FILE" "$TS_STATUS_FILE"; fi
  exit "${TS_EXIT:-0}"
fi
exit 0
"""


class Stub:
    def __init__(self, tmp_path: Path, monkeypatch):
        self.mp = monkeypatch
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        cli = self.bin / "tailscale"
        cli.write_text(STUB)
        cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
        self.log = tmp_path / "argv.log"
        self.log.write_text("")
        self.status = tmp_path / "status.json"
        monkeypatch.setenv("PATH", f"{self.bin}:/usr/bin:/bin")
        monkeypatch.setenv("TS_LOG", str(self.log))
        monkeypatch.setenv("TS_STATUS_FILE", str(self.status))
        self.use("empty.json")

    def use(self, name: str) -> None:
        shutil.copy(FIX / name, self.status)

    def after(self, name: str) -> None:
        self.mp.setenv("TS_AFTER_FILE", str(FIX / name))

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()


@pytest.fixture(autouse=True)
def _no_real_app(monkeypatch):
    monkeypatch.setattr(ts_mod, "MAC_APP_CLI", "/nonexistent/Tailscale")


@pytest.fixture
def ts(tmp_path, monkeypatch):
    return Stub(tmp_path, monkeypatch)


async def test_status_reads_the_url_when_it_is_ours(ts):
    ts.use("ours.json")
    st = await serve_status(8767)
    assert st.ok and st.ours and st.problem == ""
    assert st.url == "https://mac-a.tail1234.ts.net"


async def test_enable_runs_serve_and_returns_the_url(ts):
    ts.after("ours.json")
    st = await serve_on(8767)
    assert st.ok and st.ours and st.url == "https://mac-a.tail1234.ts.net"
    assert "serve --bg --https=443 http://127.0.0.1:8767" in ts.calls()


async def test_enable_refuses_when_443_serves_something_else(ts):
    ts.use("other.json")
    st = await serve_on(8767)
    assert not st.ok and not st.ours
    assert st.problem == "port_taken"
    assert st.taken_by == "http://127.0.0.1:3000"
    assert not any("serve --bg" in c for c in ts.calls())


async def test_disable_only_removes_ours(ts):
    ts.use("other.json")
    st = await serve_off(8767)
    assert st.problem == "port_taken"
    assert not any(c.endswith("off") for c in ts.calls())
    ts.use("ours.json")
    ts.after("empty.json")
    st = await serve_off(8767)
    assert "serve --https=443 off" in ts.calls()
    assert st.ok and not st.ours


async def test_https_disabled_is_named_with_its_fix(ts, monkeypatch):
    monkeypatch.setenv("TS_EXIT", "1")
    monkeypatch.setenv("TS_STDERR", "Serve: HTTPS certificates are not enabled for your tailnet\n"
                                    "Enable them at https://login.tailscale.com/admin/dns")
    st = await serve_on(8767)
    assert st.problem == "https_disabled" and not st.ok
    assert "login.tailscale.com/admin/dns" in st.detail


async def test_operator_needed_is_named_with_its_fix(ts, monkeypatch):
    monkeypatch.setenv("TS_EXIT", "1")
    monkeypatch.setenv("TS_STDERR", "Access denied: serve config denied\n"
                                    "Use 'sudo tailscale serve' or --operator")
    st = await serve_on(8767)
    assert st.problem == "needs_operator" and not st.ok
    assert "tailscale set --operator=" in st.detail


async def test_no_cli_is_not_installed(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    st = await serve_on(8767)
    assert st.problem == "not_installed" and not st.ok
    assert (await serve_status(8767)).problem == "not_installed"


async def test_a_hung_cli_times_out(ts, monkeypatch, tmp_path):
    import time
    pidfile = tmp_path / "pid"
    monkeypatch.setenv("TS_SLEEP", "30")
    monkeypatch.setenv("TS_PIDFILE", str(pidfile))
    monkeypatch.setattr(ts_mod, "CLI_TIMEOUT", 0.5)
    t0 = time.monotonic()
    st = await serve_status(8767)
    assert time.monotonic() - t0 < 2.5
    assert st.problem == "failed" and not st.ok
    pid = int(pidfile.read_text())
    with pytest.raises(ProcessLookupError):
        os.killpg(pid, 0)


@pytest.mark.parametrize("fixture", ["null.json", "list.json", "blank.json", "bad_handler.json"])
async def test_an_unreadable_status_fails_closed(ts, fixture):
    ts.use(fixture)
    st = await serve_on(8767)
    assert st.problem == "failed" and not st.ok and st.detail
    assert not any("serve --bg" in c for c in ts.calls())


async def test_unknown_keys_alone_mean_nothing_on_443(ts, tmp_path):
    (ts.status).write_text('{"Foo": 1}')
    ts.after("ours.json")
    assert (await serve_on(8767)).ours


async def test_ours_plus_another_path_is_not_ours(ts):
    ts.use("ours_plus_api.json")
    st = await serve_on(8767)
    assert st.problem == "port_taken" and "/api" in st.taken_by
    st = await serve_off(8767)
    assert st.problem == "port_taken"
    assert not any("serve --bg" in c or c.endswith("off") for c in ts.calls())


async def test_a_tcp_forward_on_443_blocks_even_with_other_web_entries(ts):
    ts.use("tcp_forward_other_web.json")
    st = await serve_on(8767)
    assert st.problem == "port_taken" and st.taken_by == "a TCP forward"
    assert not any("serve --bg" in c for c in ts.calls())


async def test_funnel_on_443_is_refused_even_when_ours(ts):
    ts.use("funnel_ours.json")
    st = await serve_on(8767)
    assert st.problem == "port_taken" and "Funnel" in st.detail
    assert "tailscale funnel --https=443 off" in st.detail
    assert not any("serve --bg" in c for c in ts.calls())


async def test_a_cli_that_cannot_start_is_failed_not_raised(ts):
    cli = ts.bin / "tailscale"
    cli.write_bytes(b"\x00garbage not a program")
    cli.chmod(0o755)
    st = await serve_on(8767)
    assert st.problem == "failed" and not st.ok and st.detail
