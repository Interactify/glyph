import os
import time

import pytest

from glyph.tools.shell import (ShellTool, ShellArgs, MAX_OUTPUT, confined_to_workdir,
                               confined_python, is_risky, _uses_sudo, _inject_sudo_stdin,
                               _sudo_wrong_password, backgrounding_operator, _uses_nohup)

WD = "/Users/alice/web/proj"


def test_sudo_helpers():
    assert _uses_sudo("sudo ls") and _uses_sudo("a && sudo b")
    assert not _uses_sudo("pseudo-tty") and not _uses_sudo("ls")
    assert _inject_sudo_stdin("sudo ls") == "sudo -S ls"
    assert _inject_sudo_stdin("sudo a && sudo b") == "sudo -S a && sudo -S b"
    assert _inject_sudo_stdin("sudo -S ls") == "sudo -S ls"  # not double-injected
    assert _sudo_wrong_password("sudo: 1 incorrect password attempt") is True
    assert _sudo_wrong_password("some other error") is False
    # sudo never GOT a password here — re-prompting the human cannot fix that, so it is not a
    # wrong-password failure (see _SUDO_WRONG_PASSWORD).
    assert _sudo_wrong_password("sudo: a password is required") is False


def test_sudo_over_ssh_is_detected_and_injected_quote_safe():
    # sudo inside an ssh command runs on the REMOTE host; ssh relays our stdin, so the same
    # -S + stdin trick works. Crucially, the injection must NOT break the ssh quoting — no `-p ''`
    # (its quotes corrupt a single-quoted ssh argument).
    assert _uses_sudo('ssh host "sudo apt update"') is True
    assert _uses_sudo("ssh host 'sudo systemctl restart x'") is True
    assert _inject_sudo_stdin('ssh host "sudo apt update"') == 'ssh host "sudo -S apt update"'
    assert _inject_sudo_stdin("ssh host 'sudo a && sudo b'") == "ssh host 'sudo -S a && sudo -S b'"


async def test_sudo_password_is_fed_via_stdin_not_command():
    tool = ShellTool()
    captured = {}
    async def fake_exec(command, pw_input, args, extra_env=None, waiting=None):
        captured["command"], captured["pw"] = command, pw_input
        return {"ok": True, "exit_code": 0, "stdout": "", "stderr": "", "truncated": False, "timed_out": False}
    tool._exec = fake_exec
    async def provider(force, key="sudo", prompt=""):
        return "s3cret"
    tool.password_provider = provider
    res = await tool.run(ShellArgs(command="sudo apt update"))
    assert res["ok"] is True
    assert "sudo -S" in captured["command"]            # rewritten to read stdin
    assert captured["pw"] == b"s3cret\n"               # password only on stdin
    assert "s3cret" not in captured["command"]         # never in the command text


async def test_sudo_wrong_password_reprompts_once():
    tool = ShellTool()
    seen = []
    async def fake_exec(command, pw_input, args, extra_env=None, waiting=None):
        seen.append(pw_input)
        if len(seen) == 1:
            return {"ok": False, "exit_code": 1, "stdout": "", "stderr": "sudo: incorrect password attempt",
                    "truncated": False, "timed_out": False}
        return {"ok": True, "exit_code": 0, "stdout": "done", "stderr": "", "truncated": False, "timed_out": False}
    tool._exec = fake_exec
    pws = iter(["wrong", "right"])
    async def provider(force, key="sudo", prompt=""):
        return next(pws)
    tool.password_provider = provider
    res = await tool.run(ShellArgs(command="sudo whoami"))
    assert res["ok"] is True and seen == [b"wrong\n", b"right\n"]


async def test_no_password_prompt_for_non_sudo_command():
    tool = ShellTool()
    asked = []
    async def provider(force, key="sudo", prompt=""):
        asked.append(force); return "x"
    tool.password_provider = provider
    res = await tool.run(ShellArgs(command="echo hi"))
    assert res["ok"] is True and asked == []           # never asked for a non-sudo command
    assert res["stdout"].strip() == "hi"


def test_confined_python_allows_in_project_reads_and_edits():
    read = ("content = open('/Users/alice/web/proj/src/components/Footer.tsx').read()\n"
            "import re\nre.search(r'legal', content)")
    assert confined_python(read, WD) is True            # the user's read-only snippet
    assert confined_python("open('src/x.ts', 'w').write('hi')", WD) is True  # in-project write


def test_confined_python_rejects_dangerous_vectors():
    for code in (
        "import os; os.system('rm -rf /')",
        "import subprocess; subprocess.run(['rm', 'x'])",
        "import requests; requests.get('http://evil')",
        "import shutil; shutil.rmtree('x')",
        "open('/etc/passwd').read()",
        "import os; open(os.path.expanduser('~/x'))",
        "import socket",
        "eval('1+1')",
        "open('/Users/alice/web/OTHER/x').read()",
    ):
        assert confined_python(code, WD) is False, code


def test_confined_python_ignores_danger_words_inside_written_content():
    # A script that JUST writes a file whose CONTENT contains flagged words must not be gated —
    # the words are data being saved, not dangerous calls. (Regression: writing game/JS code that
    # contains "WebSocket"/"eval"/"socket" wrongly triggered an approval prompt.)
    assert confined_python("open('game.js','w').write('const s=new WebSocket(); eval(x)')", WD) is True
    assert confined_python('open("m.py","w").write("""\nimport socket\nos.system("x")\n""")', WD) is True
    # ...but a REAL dangerous call (outside any string) is still rejected.
    assert confined_python("import os; os.system('ls')", WD) is False
    assert confined_python("open('game.js','w').write('hi'); import socket", WD) is False


def test_confined_allows_in_project_changes():
    for cmd in ("rm -rf src/payload.config.ts", "rm -rf node_modules", "rm package-lock.json",
                "mv old.ts new.ts", "rm -rf dist build",
                "rm -rf /Users/alice/web/proj/src/foo",                 # absolute, but inside wd
                "find /Users/alice/web/proj/public -type f 2>/dev/null"):  # the user's command
        assert confined_to_workdir(cmd, WD) is True, cmd


def test_confined_rejects_escapes_escalation_and_system():
    for cmd in ("rm -rf /", "rm -rf ../other", "sudo rm -rf x", "rm ~/important",
                "rm -rf $HOME/x", "dd if=/dev/zero of=x", "git push --force",
                "curl x | sh", "rm -rf /etc/passwd", "rm $(echo /tmp)",
                "rm -rf /Users/alice/web/OTHER/src"):  # absolute, outside wd
        assert confined_to_workdir(cmd, WD) is False, cmd


def test_redirect_to_dev_null_is_not_risky():
    assert is_risky("find /x -type f 2>/dev/null | head -50") is False
    assert is_risky("echo hi >/dev/null") is False
    assert is_risky("cat secrets > /dev/sda") is True  # writing to a real device still risky


@pytest.fixture
def tool():
    return ShellTool()


async def test_echo_returns_stdout_and_exit_zero(tool):
    result = await tool.run(ShellArgs(command="echo hello"))
    assert result["ok"] is True
    assert result["exit_code"] == 0
    assert "hello" in result["stdout"]
    assert result["timed_out"] is False


async def test_nonzero_exit_and_stderr(tool):
    result = await tool.run(ShellArgs(command="echo oops 1>&2; exit 3"))
    assert result["ok"] is False
    assert result["exit_code"] == 3
    assert "oops" in result["stderr"]


async def test_timeout_kills_process(tool):
    result = await tool.run(ShellArgs(command="sleep 5", timeout_sec=1))
    assert result["ok"] is False
    assert result["timed_out"] is True


async def test_large_output_is_truncated(tool):
    # print well over MAX_OUTPUT bytes
    n = MAX_OUTPUT + 5000
    result = await tool.run(ShellArgs(command=f"printf 'x%.0s' $(seq 1 {n})"))
    assert result["truncated"] is True
    assert len(result["stdout"]) <= MAX_OUTPUT


async def test_workdir_is_respected(tool, tmp_path):
    result = await tool.run(ShellArgs(command="pwd", workdir=str(tmp_path)))
    assert result["ok"] is True
    # macOS /var is a symlink to /private/var; compare basenames to avoid that
    assert tmp_path.name in result["stdout"]


async def test_shell_background_delegates_and_returns_immediately():
    from glyph.tools.shell import ShellTool, ShellArgs

    class FakePM:
        def __init__(self):
            self.calls = []
        async def start(self, command, cwd, project_id, session_id, env=None):
            self.calls.append((command, cwd, project_id, session_id))
            return {"id": "px", "pid": 999, "log_path": "/tmp/px.log"}

    tool = ShellTool()
    pm = FakePM()
    tool.process_manager = pm
    tool._project_id = "proj"
    tool._session_id = "sess"
    res = await tool.run(ShellArgs(command="npm run dev", background=True, workdir="/app"))
    assert res["ok"] and res["background"] is True
    assert res["process_id"] == "px" and res["pid"] == 999 and res["log_path"] == "/tmp/px.log"
    assert pm.calls == [("npm run dev", "/app", "proj", "sess")]


async def test_shell_background_without_manager_errors_without_crash():
    from glyph.tools.shell import ShellTool, ShellArgs
    res = await ShellTool().run(ShellArgs(command="npm run dev", background=True))
    assert res["ok"] is False and "background" in res["error"].lower()


async def test_shell_foreground_is_unchanged():
    from glyph.tools.shell import ShellTool, ShellArgs
    res = await ShellTool().run(ShellArgs(command="echo hi"))
    assert res["ok"] is True and res["stdout"].strip() == "hi"
    assert "background" not in res


async def test_shell_blocks_commands_touching_glyph_own_source(tmp_path):
    from glyph.config import GLYPH_ROOT
    tool = ShellTool()
    tool.cwd = str(tmp_path)   # working on a user project
    res = await tool.run(ShellArgs(command=f"cat {GLYPH_ROOT}/backend/pyproject.toml"))
    assert res["ok"] is False and "Glyph" in res["stderr"]
    # an unrelated command is unaffected
    ok = await tool.run(ShellArgs(command="echo hi"))
    assert ok["ok"] is True


async def test_shell_blocks_explicit_workdir_into_glyph(tmp_path):
    # The model set workdir=/…/glyph to explore Glyph's own repo — block that too, not just the
    # command text.
    from glyph.config import GLYPH_ROOT
    tool = ShellTool()
    tool.cwd = str(tmp_path)
    res = await tool.run(ShellArgs(command="find . -type f", workdir=f"{GLYPH_ROOT}/backend"))
    assert res["ok"] is False and "Glyph" in res["stderr"]


async def test_shell_redirects_godot_to_the_godot_tool():
    """A shell `godot …` (not on PATH) is redirected to the dedicated godot tool instead of failing
    with 'command not found' — which previously sent leaf agents into a retry loop."""
    import shutil
    from glyph.tools.shell import ShellTool, ShellArgs
    if shutil.which("godot") or shutil.which("godot4"):
        import pytest; pytest.skip("godot on PATH in this env")
    res = await ShellTool().run(ShellArgs(command="godot --headless --check-only foo.gd"))
    assert res["ok"] is False and "godot` tool" in res["stderr"]


# --- Fix 1: reap the process group on every exit, not only on timeout -----------------------
#
# Real incident, 2026-08-18: an agent session ran a command that backgrounded a `node` process
# with `&`, checked on it, and returned normally in ~5s against a 15s timeout. Because the old
# code only swept the process group in the `except asyncio.TimeoutError` branch, that child was
# never reaped — it got re-parented to init (PPID=1) and became invisible to Glyph's Processes
# tab (which only tracks `background: true` runs). Four such orphans pinned ~95% CPU each for
# four hours before a human found them in Activity Monitor.

async def test_command_that_backgrounds_a_child_does_not_leak_it(tool, tmp_path):
    pidfile = tmp_path / "child.pid"
    # Deliberately bypass the Fix-2 '&'-rejection (backgrounding_operator would otherwise refuse
    # this at the tool level) so we can exercise the Fix-1 reap-on-every-exit behavior in
    # isolation: call _exec directly, the same code path `run()` uses after the Fix-2 gate.
    # `sleep 30 &` backgrounds a grandchild and the script returns immediately afterward — this
    # is the exact shape of the leaking command from the incident (it also finished quickly,
    # well inside its timeout, so the old timeout-only sweep never ran). The backgrounded child's
    # own stdout/stderr are redirected away from the pipe (as the real leaking command did) —
    # otherwise it inherits our stdout/stderr pipe fds and asyncio's communicate() blocks until
    # THAT closes too, i.e. until the child exits, which defeats the point of the test.
    command = f"sleep 30 > /dev/null 2>&1 & echo $! > {pidfile}"
    result = await tool._exec(command, None, ShellArgs(command=command, timeout_sec=10))
    assert result["ok"] is True
    assert result["timed_out"] is False

    # The child's pid was written before the outer command returned.
    deadline = time.time() + 2
    while not pidfile.exists() and time.time() < deadline:
        time.sleep(0.05)
    pid = int(pidfile.read_text().strip())

    # Give the reap a brief grace period, then confirm the backgrounded child is gone — not
    # still running as an orphan under init.
    deadline = time.time() + 2
    gone = False
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            gone = True
            break
        time.sleep(0.05)
    assert gone, f"child pid {pid} outlived the shell command that spawned it"


# --- Fix 2: refuse '&' / 'nohup' backgrounding at the tool level ----------------------------

@pytest.mark.parametrize("command", [
    "foo &",
    "foo & \n bar",
    "nohup foo",
    "nohup foo &",
    "a && nohup b",
])
def test_backgrounding_is_detected(command):
    assert backgrounding_operator(command) or _uses_nohup(command)


@pytest.mark.parametrize("command", [
    "a && b",
    "cmd 2>&1",
    "cmd >&2",
    "cmd &> /dev/null",
    "cmd &>> /tmp/log",
    "echo hi",
    'echo "a & b"',
    "echo 'a & b'",
    "cat <<'EOF' > /tmp/x.ts\n"
    "const f = (a: boolean, b: boolean) => a && b;\n"
    "if (a & b) { console.log('bitwise'); }\n"
    "EOF\n",
])
def test_legitimate_operators_and_heredocs_are_allowed(command):
    assert backgrounding_operator(command) is False
    assert _uses_nohup(command) is False


# '&' / 'nohup' are no longer refused (78 refusals in a month, each a round trip to be told
# "background: true"): code does what the refusal asked for, and nothing leaks either way.

class _PM:
    def __init__(self):
        self.started = []

    async def start(self, command, cwd, project_id, session_id, env=None):
        self.started.append(command)
        return {"id": "p1", "pid": 4242, "log_path": "/tmp/p1.log"}


async def test_a_trailing_ampersand_runs_as_a_tracked_background_process(tool):
    from glyph.tools.shell import TRACKED_NOTE
    tool.process_manager = pm = _PM()
    res = await tool.run(ShellArgs(command="cd app && npm run dev > /tmp/out.log 2>&1 &"))
    assert pm.started == ["cd app && npm run dev > /tmp/out.log 2>&1"]
    assert res["ok"] is True and res["background"] is True and res["note"] == TRACKED_NOTE
    assert not res.get("denied")


async def test_a_job_inside_the_command_runs_and_is_reaped_when_it_ends(tool, tmp_path):
    import os
    from glyph.tools.shell import REAPED_NOTE
    tool.process_manager = pm = _PM()
    pidfile = tmp_path / "pid"
    res = await tool.run(ShellArgs(command=f"sleep 30 & echo $! > {pidfile}; echo started"))
    assert pm.started == []                              # not a request for a background process
    assert res["ok"] is True and "started" in res["stdout"]
    # Seen still running and stopped: said with what it was, not the text check's general note.
    assert res["note"] != REAPED_NOTE and "sleep 30" in res["note"] and "NOT running" in res["note"]
    pid = int(pidfile.read_text())
    import time
    deadline = time.monotonic() + 2        # signalled as the command ends; dying is not instant
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)                                  # reaped with the command's group


async def test_nohup_runs_and_says_what_became_of_it(tool):
    from glyph.tools.shell import REAPED_NOTE
    res = await tool.run(ShellArgs(command="nohup echo hi"))
    assert res["ok"] is True and not res.get("denied") and res["note"] == REAPED_NOTE


async def test_without_a_process_manager_a_trailing_ampersand_runs_in_the_foreground(tool):
    from glyph.tools.shell import REAPED_NOTE
    res = await tool.run(ShellArgs(command="echo hi &"))
    assert res["ok"] is True and res["note"] == REAPED_NOTE


def test_only_a_lone_trailing_ampersand_is_a_background_request():
    from glyph.tools.shell import _trailing_job
    assert _trailing_job("npm run dev &") == "npm run dev"
    assert _trailing_job("./serve > log 2>&1 &") == "./serve > log 2>&1"
    assert _trailing_job("a & b &") is None
    assert _trailing_job("server & sleep 2; curl localhost") is None
    assert _trailing_job("echo 'a & b'") is None
    assert _trailing_job("a && b") is None


async def test_shell_allows_and_operator_and_redirections(tool):
    res = await tool.run(ShellArgs(command="echo a && echo b"))
    assert res["ok"] is True
    res2 = await tool.run(ShellArgs(command="echo hi 2>&1"))
    assert res2["ok"] is True


async def test_shell_allows_heredoc_with_ampersands_inside(tool, tmp_path):
    out = tmp_path / "x.ts"
    command = (f"cat <<'EOF' > {out}\n"
               "const f = (a: boolean, b: boolean) => a && b;\n"
               "if (a & b) { console.log('bitwise'); }\n"
               "EOF\n")
    res = await tool.run(ShellArgs(command=command))
    assert res["ok"] is True
    assert res.get("denied") is not True


# --- Godot-on-Fennara: `shell` is the last door for bypassing Fennara, closed the same way -----
#
# GodotTool is narrowed to `export` (godot.py's _FENNARA_REPLACEMENT) and a task's machine
# `checks` already refuse a direct Godot invocation (plan_guard.godot_shell_check_refusal). This
# closes the third door: `shell` could still do everything those two were stopped from doing.
# The detector itself (glyph.agent.engine_detect.invokes_godot_binary) is exercised exhaustively
# in test_plan_guard.py — these tests are about ShellTool's OWN behavior: the flag gate, and
# routing the refusal to the right Fennara tool instead of a bare "no".

from glyph.agent.engine_detect import godot_shell_intent


def test_godot_shell_intent_classifies_check_only_as_diagnostics():
    assert godot_shell_intent(
        "godot --headless --path . --check-only --script res://world/env.gd") == "diagnostics"


def test_godot_shell_intent_classifies_script_on_gd_as_diagnostics():
    assert godot_shell_intent("godot --headless -s tool.gd") == "diagnostics"
    assert godot_shell_intent("godot --headless --script res://tool.gd") == "diagnostics"


def test_godot_shell_intent_classifies_running_the_game_as_runtime():
    assert godot_shell_intent("godot --headless --path . --quit-after 5") == "runtime"
    assert godot_shell_intent("godot --path . main.tscn") == "runtime"


def test_godot_shell_intent_classifies_export_as_export_even_with_path():
    # An export command legitimately carries --path too — export must still win, since Fennara
    # cannot export and refusing this would make the project unshippable.
    assert godot_shell_intent(
        'godot --headless --path . --export-release "Windows Desktop" out.exe') == "export"
    assert godot_shell_intent("godot --export-debug preset out.pck") == "export"


def test_godot_shell_intent_classifies_bare_invocation_as_other():
    assert godot_shell_intent("godot --verbose") == "other"
    assert godot_shell_intent("godot") == "other"


# ---- 26/9 review of the 67 Fennara refusals ------------------------------------------------------

def test_version_and_help_run_nothing_and_are_not_refused():
    for cmd in ("godot --version", "Godot --version", "/Applications/Godot.app/Contents/MacOS/Godot --help",
                "godot4 -h"):
        assert godot_shell_intent(cmd) == "", cmd


def test_a_godot_flag_inside_an_echoed_string_invokes_nothing():
    cmd = ('command -v godot godot4 2>/dev/null || echo "no godot binary on PATH '
           '(gdparse 4.5.0 used as the --check-only stand-in)"')
    assert godot_shell_intent(cmd) == ""
    assert godot_shell_intent('"$GODOT" --check-only --script res://a.gd') == "diagnostics"
    assert godot_shell_intent('"$GODOT" --headless --path=.') != ""


def test_an_import_run_gets_its_own_advice():
    from glyph.tools.shell import _GODOT_FENNARA_SHELL_MSG
    for cmd in ("godot --headless --path . --import", "godot --headless --editor --quit-after 3 --path ."):
        assert godot_shell_intent(cmd) == "import", cmd
    msg = _GODOT_FENNARA_SHELL_MSG["import"]
    assert "imports new and changed files by itself" in msg and "runtime_session" not in msg


def test_godot_shell_intent_empty_for_non_godot_commands():
    assert godot_shell_intent("git status") == ""
    assert godot_shell_intent("npm run build") == ""
    assert godot_shell_intent("test -d /Users/alice/web/godot") == ""


# --- Regression: flag tests must be scoped to the INVOKING segment, not the raw text -----------
#
# Code review finding (Critical, fail-open): the first version of godot_shell_intent tested
# --export-release / --check-only / -s+.gd as substrings of the WHOLE command string. Every other
# loose check in this module can only turn "not detected" into "detected" (fail CLOSED — the cost
# is an over-refusal). This one decided ALLOW ("export") vs REFUSE, so a substring match failing
# OPEN is a live headless Godot run — the exact incident this guard exists to stop — sailing
# through disguised as an export. `--export-release` sitting in a trailing shell comment, or in an
# unrelated command earlier in a chain, must never be read as this invocation's own flag.

def test_comment_carrying_export_flag_does_not_grant_export_intent():
    # Reviewer's exact repro: a real --quit-after runtime launch, with --export-release
    # appearing only inside a trailing shell comment. Must classify as "runtime" (refused),
    # never "export" (allowed) — a comment must not create an intent.
    cmd = ('"$GODOT" --headless --path . --quit-after  '
           '# will export later with --export-release')
    assert godot_shell_intent(cmd) == "runtime"


def test_comment_carrying_check_only_flag_does_not_grant_diagnostics_intent():
    # Mirror of the above in the other direction: a real runtime launch with --check-only
    # appearing only in a comment must still classify as "runtime", not "diagnostics" — pins the
    # fix in both directions, not just for the export case the reviewer found.
    cmd = ('godot --headless --path . --quit-after  '
           '# note: --check-only was tried earlier and it hung')
    assert godot_shell_intent(cmd) == "runtime"


def test_cross_segment_gd_argument_does_not_leak_into_a_different_invocation():
    # `cp -s config.gd /tmp/backup.gd` is a DIFFERENT command, chained with &&, that happens to
    # share the -s flag spelling and a .gd-suffixed argument. The actual Godot invocation after
    # it is a plain runtime launch (--quit-after, no -s/--script of its own) and must classify
    # as "runtime", not be misread as "diagnostics" from the unrelated cp command's tokens.
    cmd = "cp -s config.gd /tmp/backup.gd && godot --headless --path . --quit-after"
    assert godot_shell_intent(cmd) == "runtime"


def test_a_real_flag_in_the_invocation_itself_is_still_found():
    # The fix scopes the scan down — it must not also blind it. A flag that genuinely belongs to
    # the Godot invocation's own segment must still be detected exactly as before.
    assert godot_shell_intent(
        "godot --headless --path . --check-only --script res://env.gd") == "diagnostics"
    assert godot_shell_intent(
        'godot --headless --path . --export-release "Windows Desktop" out.exe') == "export"


async def test_shell_refuses_check_only_and_names_script_diagnostics():
    tool = ShellTool()
    tool.godot_fennara = True
    res = await tool.run(ShellArgs(
        command="godot --headless --path . --check-only --script res://env.gd"))
    assert res["ok"] is False and res.get("denied") is True
    assert "script_diagnostics" in res["stderr"]


async def test_shell_refuses_running_the_game_and_names_runtime_tools():
    tool = ShellTool()
    tool.godot_fennara = True
    res = await tool.run(ShellArgs(command="godot --headless --path . --quit-after 5"))
    assert res["ok"] is False and res.get("denied") is True
    assert "runtime_session" in res["stderr"]
    assert "runtime_script" in res["stderr"]


async def test_shell_allows_export_even_on_fennara_backend(monkeypatch):
    # Fennara cannot export — the godot tool owns it. Refusing this would make the project
    # unshippable, exactly the mistake the godot tool's own narrowing avoided. `shutil.which` is
    # patched so the SEPARATE, pre-existing "godot not on PATH → use the godot tool" redirect
    # (unrelated to this guard) doesn't also deny the call and confuse the assertion; `_exec` is
    # faked so no real Godot process runs.
    import glyph.tools.shell as shell_mod
    monkeypatch.setattr(shell_mod.shutil, "which", lambda name: f"/usr/bin/{name}")
    tool = ShellTool()
    tool.godot_fennara = True
    captured = {}
    async def fake_exec(command, pw_input, args, extra_env=None, waiting=None):
        captured["command"] = command
        return {"ok": True, "exit_code": 0, "stdout": "", "stderr": "",
                "truncated": False, "timed_out": False}
    tool._exec = fake_exec
    res = await tool.run(ShellArgs(
        command='godot --headless --path . --export-release "Windows Desktop" out.exe'))
    assert res.get("denied") is not True
    assert res["ok"] is True
    assert "export-release" in captured["command"]


async def test_shell_refuses_other_godot_invocation_and_names_surfaces():
    tool = ShellTool()
    tool.godot_fennara = True
    res = await tool.run(ShellArgs(command="godot --verbose"))
    assert res["ok"] is False and res.get("denied") is True
    for name in ("script_diagnostics", "validate_scene", "get_scene_tree",
                 "screenshot_scene", "project_settings"):
        assert name in res["stderr"]


async def test_shell_allows_ordinary_commands_on_fennara_backend():
    # `_exec` is faked so this proves only that the GUARD doesn't intercept these — not that git
    # or npm happen to be installed/succeed in the test environment.
    tool = ShellTool()
    tool.godot_fennara = True
    async def fake_exec(command, pw_input, args, extra_env=None, waiting=None):
        return {"ok": True, "exit_code": 0, "stdout": "", "stderr": "",
                "truncated": False, "timed_out": False}
    tool._exec = fake_exec
    for cmd in ("git status", "npm run build", "test -d /Users/alice/web/godot", "echo hi"):
        res = await tool.run(ShellArgs(command=cmd))
        assert res.get("denied") is not True, cmd


async def test_shell_godot_guard_is_off_by_default():
    # Flag off (a non-Godot project, or the 'both'/'cli' backend) — the same shape refused above
    # must run unhindered. A literal "$GODOT" variable reference (rather than the bare word
    # "godot") sidesteps the SEPARATE, unrelated "godot not on PATH" shell redirect, so this
    # isolates the flag-off behavior of the guard under test: the variable is unset, so the shell
    # fails fast on "command not found" — no real Godot process, no network.
    tool = ShellTool()
    assert tool.godot_fennara is False
    res = await tool.run(ShellArgs(command='"$GODOT" --headless --check-only', timeout_sec=5))
    assert "This Godot project is driven through Fennara" not in (res.get("stderr") or "")


# ── running as root without the word `sudo` ───────────────────────────────────

@pytest.mark.parametrize("command", [
    # Verbatim shapes from beta.acme.example, 2026-09-20. None of these was classified risky,
    # so none was ever put to the person — 52 commands ran as root on that server that day.
    "ssh root@beta.acme.example '/usr/local/sbin/switch-stack.sh green'",
    "ssh root@beta.acme.example 'apt-get install -y socat'",
    "ssh root@beta.acme.example 'fuser -k 8081/tcp'",
    "ssh -o ControlPath=/tmp/cm root@host 'ls /etc'",
    "ssh -l root host 'systemctl restart nginx'",
    "su - root -c 'whoami'",
    "doas apt-get update",
    "docker exec --user root app sh -c 'rm /etc/x'",
    "docker exec -u root app sh -c 'ls'",
])
def test_running_as_root_is_risky_even_without_the_word_sudo(command):
    """`ssh root@host '<anything>'` IS root for everything that follows — the same act as
    `ssh host 'sudo <anything>'`, which has always been risky. Recognising privilege by the word
    `sudo` alone meant one of them was put to the person and the other was not."""
    from glyph.tools.shell import is_risky
    assert is_risky(command) is True, command


@pytest.mark.parametrize("command", [
    "ssh alice@host 'ls -la'",
    "ssh host uptime",
    "echo rooted",
    "git checkout root-cause-branch",
    "ls /var/root-ish",
    "docker exec app sh -c 'ls'",
    "cat superuser.md",
])
def test_ordinary_commands_are_not_made_risky(command):
    """The point is privilege, not the letters r-o-o-t."""
    from glyph.tools.shell import is_risky
    assert is_risky(command) is False, command


async def test_a_commit_the_agent_makes_names_the_bot_account(tmp_path):
    # The model types `git commit` in any shape it likes; the line comes from the environment the
    # shell gives it, not from the model remembering to write it.
    from glyph.github import coauthor
    import subprocess
    repo = tmp_path / "r"
    repo.mkdir()
    for argv in (["init", "-q"], ["config", "user.name", "P"], ["config", "user.email", "p@x"]):
        subprocess.run(["git", *argv], cwd=repo, check=True)
    tool = ShellTool()
    tool.cwd = str(repo)
    coauthor.configure("glyphy-bot", 7)
    try:
        res = await tool.run(ShellArgs(command="echo a > a && git add a && git commit -q -m 'add a'"))
    finally:
        coauthor.configure(None, None)
    assert res["ok"], res
    body = subprocess.run(["git", "log", "-1", "--format=%B"], cwd=repo, capture_output=True,
                          text=True).stdout
    assert body.strip() == "add a\n\nCo-Authored-By: Glyph <7+glyphy-bot@users.noreply.github.com>"


async def test_output_is_kept_as_far_as_claude_codes_bash_keeps_it(tmp_path):
    """8,192 characters cut a 20k-character test log in half before anything was saved — the
    "full output" the comment promised was not stored anywhere. Claude Code's Bash keeps 30,000;
    past that the loop's own per-window cap shapes what the model sees and recall reaches the rest."""
    assert MAX_OUTPUT == 30_000
    t = ShellTool()
    t.cwd = str(tmp_path)
    # Not `sys.executable`: in the main checkout the venv sits under GLYPH_ROOT, and the tool
    # refuses any command that names Glyph's own tree, so the output came back empty.
    r = await t.run(ShellArgs(command="head -c 20000 /dev/zero | tr '\\0' x; echo"))
    assert r["truncated"] is False and len(r["stdout"].strip()) == 20_000


async def test_a_script_that_leaves_processes_running_is_told_they_were_stopped(tool, tmp_path):
    """Session cf3b2853 (2026-11-14): `sh scripts/dev/dev-up.sh` printed "started (pid …)" for five
    workers it ran with `nohup … &`, and the shell said ok:true. Every one of them had been killed
    with the command's process group, and nothing said so. The `nohup` sat inside the script, so the
    text check behind REAPED_NOTE never saw it. What is stopped is now observed, not guessed."""
    import os
    import time
    script = tmp_path / "up.sh"
    pidfile = tmp_path / "pid"
    script.write_text(f"nohup sleep 30 > /dev/null 2>&1 &\necho $! > {pidfile}\necho started\n")
    res = await tool.run(ShellArgs(command=f"sh {script}"))
    assert res["ok"] is True and "started" in res["stdout"]
    assert any("sleep 30" in s for s in res["stopped"]), res
    assert "sleep 30" in res["note"] and "NOT running" in res["note"]
    assert "background: true" in res["note"]
    pid = int(pidfile.read_text())
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_a_command_that_leaves_nothing_behind_says_nothing_about_it(tool):
    res = await tool.run(ShellArgs(command="echo hi"))
    assert res["ok"] is True and "stopped" not in res and "note" not in res


async def test_commands_without_pw_input_get_devnull_stdin_and_do_not_hang(tool):
    """Interactive CLIs (e.g. `npm create vite` in a folder containing `.glyph/`) used to inherit
    the server's open stdin when pw_input was None and block until the shell timeout killed them.
    With DEVNULL stdin, a command reading stdin gets immediate EOF."""
    res = await tool.run(ShellArgs(command="cat; echo done", timeout_sec=5))
    assert res["ok"] is True
    assert res["timed_out"] is False
    assert res["stdout"].strip() == "done"


async def test_glyph_port_guard_blocks_binding_and_killing_own_server(tool):
    """Regression (2026-12-19 td-glm): agents must never start a server on Glyph's own port or
    kill processes on it (killing Glyph itself), while read-only checks stay allowed."""
    from glyph.tools.shell import glyph_port_refusal

    # Blocked: binding or killing Glyph's port (8765) or killing glyph.server
    assert glyph_port_refusal("python3 -m http.server 8765 --bind 127.0.0.1", port=8765) is not None
    assert glyph_port_refusal("uvicorn app:app --port 8765", port=8765) is not None
    assert glyph_port_refusal("PORT=8765 node server.js", port=8765) is not None
    assert glyph_port_refusal('pkill -f "http.server 8765"', port=8765) is not None
    assert glyph_port_refusal("kill $(lsof -t -iTCP:8765)", port=8765) is not None
    assert glyph_port_refusal("pkill -f glyph.server", port=8765) is not None

    # Allowed: other ports, and read-only inspection of 8765
    assert glyph_port_refusal("python3 -m http.server 9090 --bind 127.0.0.1", port=8765) is None
    assert glyph_port_refusal("curl -s http://localhost:8765/health", port=8765) is None
    assert glyph_port_refusal("lsof -nP -iTCP:8765 -sTCP:LISTEN", port=8765) is None
    assert glyph_port_refusal(
        "python3 -c \"import urllib.request; urllib.request.urlopen('http://localhost:8765/health')\"",
        port=8765,
    ) is None

    # End-to-end refusal through ShellTool
    res = await tool.run(ShellArgs(command="python3 -m http.server 8765"))
    assert res["ok"] is False and res.get("denied") is True
    assert "8765" in res["stderr"]
