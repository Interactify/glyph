from glyph.tools.shell import _inject_ssh_controlmaster


def test_injects_controlmaster_into_plain_ssh():
    out = _inject_ssh_controlmaster("ssh prod uptime")
    assert "-o ControlMaster=auto" in out
    assert "-o ControlPath=" in out
    assert "-o ControlPersist=120" in out
    assert out.endswith("uptime")
    assert out.startswith("ssh -o ControlMaster=auto")


def test_controlmaster_is_idempotent():
    cmd = "ssh -o ControlMaster=auto -o ControlPath=/tmp/x prod uptime"
    assert _inject_ssh_controlmaster(cmd) == cmd


def test_non_ssh_command_untouched():
    assert _inject_ssh_controlmaster("ls -la /tmp") == "ls -la /tmp"


def test_ssh_inside_quotes_untouched():
    # `ssh` here is data, not a command — must NOT be rewritten.
    assert _inject_ssh_controlmaster('echo "ssh x"') == 'echo "ssh x"'


def test_rsync_dash_e_ssh_untouched():
    # ssh is an argument to rsync, not a command segment start.
    cmd = "rsync -e ssh ./a host:/b"
    assert _inject_ssh_controlmaster(cmd) == cmd


def test_ssh_after_operator_is_injected():
    out = _inject_ssh_controlmaster("cd /tmp && ssh prod uptime")
    assert "ControlMaster=auto" in out
    assert out.startswith("cd /tmp && ssh -o ControlMaster=auto")


import os
import pytest
from glyph.tools.shell import ShellTool, ShellArgs


@pytest.mark.asyncio
async def test_run_injects_controlmaster_before_exec(monkeypatch, tmp_path):
    monkeypatch.setattr("glyph.config.GLYPH_HOME", str(tmp_path))
    tool = ShellTool()
    seen = {}

    async def fake_exec(command, pw_input, args, extra_env=None, waiting=None):
        seen["command"] = command
        return {"ok": True, "exit_code": 0, "stdout": "", "stderr": "",
                "truncated": False, "timed_out": False}

    monkeypatch.setattr(tool, "_exec", fake_exec)
    await tool.run(ShellArgs(command="ssh prod true"))
    assert "ControlMaster=auto" in seen["command"]


@pytest.mark.asyncio
async def test_run_creates_ssh_control_dir(monkeypatch, tmp_path):
    monkeypatch.setattr("glyph.config.GLYPH_HOME", str(tmp_path))
    tool = ShellTool()

    async def fake_exec(command, pw_input, args, extra_env=None, waiting=None):
        return {"ok": True, "exit_code": 0, "stdout": "", "stderr": "",
                "truncated": False, "timed_out": False}

    monkeypatch.setattr(tool, "_exec", fake_exec)
    await tool.run(ShellArgs(command="ssh prod true"))
    assert os.path.isdir(os.path.join(str(tmp_path), "ssh"))


def test_ssh_host_extraction():
    from glyph.tools.shell import _ssh_host
    assert _ssh_host("ssh prod uptime") == "prod"
    assert _ssh_host('ssh deploy@web1 "cd /app && git pull"') == "deploy@web1"
    assert _ssh_host("ssh -p 2222 -i ~/.ssh/k prod true") == "prod"
    assert _ssh_host("ls -la") is None
    assert _ssh_host('echo "ssh x"') is None
    assert _ssh_host("cd /t && ssh prod uptime") == "prod"


def test_inject_ssh_login_opts():
    from glyph.tools.shell import _inject_ssh_login_opts
    out = _inject_ssh_login_opts("ssh prod uptime")
    assert "StrictHostKeyChecking=accept-new" in out
    assert "NumberOfPasswordPrompts=1" in out
    # idempotent
    assert _inject_ssh_login_opts(out) == out
    # non-ssh untouched
    assert _inject_ssh_login_opts("ls -la") == "ls -la"


def test_ssh_auth_failed_detection():
    from glyph.tools.shell import _ssh_auth_failed
    assert _ssh_auth_failed("prod: Permission denied (publickey,password).")
    assert _ssh_auth_failed("Authentication failed.")
    assert not _ssh_auth_failed("Connected. uptime: 3 days")


async def test_askpass_helper_reads_password_from_socket(tmp_path, monkeypatch):
    # End-to-end of the socket→helper channel WITHOUT a real ssh server: a unix socket serves a
    # secret; the helper script (run as a subprocess, as ssh would) must print exactly that secret.
    import asyncio, os, sys, tempfile
    monkeypatch.setattr("glyph.config.GLYPH_HOME", str(tmp_path))
    from glyph.tools.shell import _write_askpass_helper
    helper = _write_askpass_helper()
    # Use tempfile.mkdtemp for the socket dir: macOS AF_UNIX path limit is 104 chars and pytest's
    # tmp_path (/private/var/folders/…) exceeds it. The helper itself lives under tmp_path (GLYPH_HOME).
    sock_dir = tempfile.mkdtemp()
    os.makedirs(os.path.join(sock_dir, "ssh"), exist_ok=True)
    sock_path = os.path.join(sock_dir, "ssh", "test.sock")

    async def _serve(reader, writer):
        writer.write(b"hemmelig-123\n")
        await writer.drain()
        writer.close()
    server = await asyncio.start_unix_server(_serve, path=sock_path)
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, helper,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "GLYPH_ASKPASS_SOCK": sock_path})
        out, _ = await proc.communicate()
        assert out.decode().strip() == "hemmelig-123"
    finally:
        server.close()
        await server.wait_closed()


async def test_start_ssh_askpass_serves_password_and_cleans_up(tmp_path, monkeypatch):
    import asyncio, os, tempfile
    # Use tempfile.mkdtemp for GLYPH_HOME: macOS AF_UNIX path limit is 104 chars and pytest's
    # tmp_path (/private/var/folders/…) exceeds it. Mirror how test_askpass_helper_reads_password_from_socket handles this.
    short_home = tempfile.mkdtemp()
    monkeypatch.setattr("glyph.config.GLYPH_HOME", short_home)
    from glyph.tools.shell import ShellTool

    captured = {}
    async def provider(force, key="sudo", prompt="x"):
        captured["key"] = key
        captured["prompt"] = prompt
        return "min-ssh-kode"

    # `ssh -G` decides the cache key now, so stub it: asking the real ssh would make this
    # assertion depend on whoever's ~/.ssh/config the suite runs against. Nothing resolved means
    # the raw token is kept, which is what this test has always asserted.
    import glyph.tools.shell as shmod
    shmod._SSH_IDENTITY_CACHE.clear()

    async def _no_config(_raw):
        return ""
    monkeypatch.setattr(shmod, "_ssh_config_dump", _no_config)

    tool = ShellTool()
    tool.password_provider = provider
    env, cleanup = await tool._start_ssh_askpass("prod", force=False)
    sock = env["GLYPH_ASKPASS_SOCK"]
    # connect like the helper would
    reader, writer = await asyncio.open_unix_connection(sock)
    data = await reader.read(8192)
    writer.close()
    assert data.decode().strip() == "min-ssh-kode"
    assert captured["key"] == "ssh:prod"
    assert "prod" in captured["prompt"]
    assert env["SSH_ASKPASS_REQUIRE"] == "force"
    await cleanup()
    assert not os.path.exists(sock)        # socket removed on cleanup


async def test_a_command_waiting_for_a_person_is_not_killed_by_its_own_timeout():
    """A command's timeout bounds the COMMAND's work, not the person's thinking time.

    The sudo password is fetched before the command starts, so no clock runs while it is asked.
    The ssh LOGIN password is fetched lazily instead — `_start_ssh_askpass` serves it over a socket
    *while the command runs* — so the 60 s default was ticking with the person at the prompt. Away
    from the keyboard, the ssh was killed, the run moved on, the next command asked again, and the
    password is only cached after an answer. Observed live on 2026-09-20, session be8e7f46: three
    prompts, one of them still pending five minutes after its command had been killed."""
    import asyncio
    from glyph.tools.shell import ShellTool, ShellArgs, _HumanWait

    tool = ShellTool()
    waiting = _HumanWait()
    args = ShellArgs(command="sleep 1.4", timeout_sec=1)

    async def a_person_is_at_the_prompt():
        waiting.start()
        await asyncio.sleep(1.0)
        waiting.stop()

    asyncio.ensure_future(a_person_is_at_the_prompt())
    result = await tool._exec("sleep 1.4", None, args, waiting=waiting)

    assert not result["timed_out"], result
    assert result["exit_code"] == 0, result


async def test_a_command_no_one_is_waiting_on_still_times_out():
    """The pause must be the person, not a way for any slow command to run for ever."""
    from glyph.tools.shell import ShellTool, ShellArgs

    tool = ShellTool()
    args = ShellArgs(command="sleep 3", timeout_sec=1)
    result = await tool._exec("sleep 3", None, args)

    assert result["timed_out"], result


async def test_a_dead_command_takes_its_password_prompt_with_it(monkeypatch):
    """A prompt must not outlive the thing that asked it.

    The askpass handler runs as its own task: ssh connects, the handler asks the person, and the
    command waits. When the command dies — a timeout, a Stop, a kill — its process group goes, but
    nothing ever cancelled that handler, so the question stayed on screen with nobody listening for
    the answer. Observed live 2026-09-20, session be8e7f46: a prompt still pending five minutes
    after its command had been killed, beside a second, real one — two cards, one of them a ghost."""
    import asyncio
    import shutil
    import tempfile
    from glyph import config
    from glyph.tools.shell import ShellTool

    # A unix socket path is capped near 104 bytes and the suite's GLYPH_HOME is far longer.
    short_home = tempfile.mkdtemp(dir="/tmp", prefix="gt")
    monkeypatch.setattr(config, "GLYPH_HOME", short_home)

    tool = ShellTool()
    asked = asyncio.Event()
    cancelled: list[bool] = []

    async def never_answered(force, key, prompt):
        asked.set()
        try:
            await asyncio.sleep(3600)          # nobody is at the keyboard
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    tool.password_provider = never_answered
    env, cleanup = await tool._start_ssh_askpass("host", force=False)
    try:
        reader, writer = await asyncio.open_unix_connection(env["GLYPH_ASKPASS_SOCK"])
        await asyncio.wait_for(asked.wait(), timeout=2)   # the handler is now at the prompt
        writer.close()
    finally:
        await cleanup()
        shutil.rmtree(short_home, ignore_errors=True)

    assert cancelled == [True], "the handler was left waiting for an answer nobody will give"
