"""portguard.reclaim_port — kill only previous Glyph servers, safely."""
import os
import signal

from glyph.portguard import reclaim_port


def test_kills_only_glyph_servers_on_the_port():
    cmds = {
        101: "python -m glyph.server",
        102: "/usr/bin/postgres -D /data",        # unrelated service — must survive
        103: ".venv/bin/python -m glyph.server",
    }
    killed_calls: list[tuple[int, int]] = []
    out = reclaim_port(
        8765,
        find_pids=lambda port: [101, 102, 103],
        cmdline=lambda pid: cmds[pid],
        kill=lambda pid, sig: killed_calls.append((pid, sig)),
        log=lambda m: None,
    )
    assert out == [101, 103]
    assert killed_calls == [(101, signal.SIGTERM), (103, signal.SIGTERM)]


def test_never_kills_self():
    me = os.getpid()
    killed: list[int] = []
    out = reclaim_port(
        8765,
        find_pids=lambda port: [me],
        cmdline=lambda pid: "python -m glyph.server",  # would match, but it's us
        kill=lambda pid, sig: killed.append(pid),
        log=lambda m: None,
    )
    assert out == []
    assert killed == []


def test_no_processes_on_port_is_a_noop():
    out = reclaim_port(8765, find_pids=lambda port: [], cmdline=lambda pid: "",
                       kill=lambda *a: None, log=lambda m: None)
    assert out == []
