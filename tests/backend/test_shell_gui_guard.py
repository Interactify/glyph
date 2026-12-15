"""The shell never drives apps on the screen around computer use's guard (acceptance run 1: the agent
opened Calculator with `open -a`, typed into it through System Events and read it back — no card,
no app scope, focus stolen).

A GUI-driving command is recognised by PARSING it (memory privilege-is-identity-not-a-keyword):
the program each simple command runs, through `sh -c`, `env`, `sudo`, heredocs, `$(…)`, `xargs`,
`find -exec` and full paths — not a keyword anywhere in the text, so `echo osascript` and
`grep "tell application" notes.md` pass."""
from __future__ import annotations

import pytest

from glyph.tools.gui_commands import drives_gui
from glyph.tools.shell import GUI_REFUSAL, ShellArgs, ShellTool

# The exact commands the agent ran in acceptance run 1.
RUN_1 = [
    "open -a Calculator && sleep 1 && echo ok",
    "osascript -e 'tell application \"Calculator\" to activate' -e 'delay 0.5' "
    "-e 'tell application \"System Events\" to keystroke \"6*7\"' "
    "-e 'tell application \"System Events\" to key code 36'",
    "osascript -e 'tell application \"System Events\" to tell process \"Calculator\" "
    "to get entire contents of window 1'",
]

GUI = RUN_1 + [
    "/usr/bin/osascript -e 'beep'",
    "osascript -l JavaScript -e 'Application(\"Calculator\").activate()'",
    "osacompile -o x.scpt -e 'tell application \"Finder\" to quit'",
    "sh -c 'open -a Calculator'",
    "bash -lc \"osascript -e 'tell application \\\"Notes\\\" to activate'\"",
    "zsh -c 'cd /tmp; open -b com.apple.calculator'",
    "env FOO=1 osascript -e 'beep'",
    "FOO=1 BAR=2 osascript -e 'beep'",
    "sudo -u tas osascript -e 'beep'",
    "nohup osascript script.scpt",
    "cd /tmp && ./run.applescript",
    "/Users/me/bin/thing.scpt",
    "osascript <<'EOF'\ntell application \"Calculator\" to activate\nEOF",
    "bash <<EOF\necho hi\nosascript -e 'beep'\nEOF",
    "python3 - <<'PY'\nimport subprocess\nsubprocess.run(['osascript', '-e', 'beep'])\nPY",
    "python3 -c \"import os; os.system('osascript -e beep')\"",
    "echo $(osascript -e 'get volume settings')",
    "x=`osascript -e 'beep'`",
    "echo Calculator | xargs open -a",
    "find . -name '*.app' -exec open {} \\;",
    "open /System/Applications/Calculator.app",
    "open -na Calculator",
    "open -g -a 'Calculator'",
    "open ~/Desktop/Tool.app/",
    "open build/run.command",
    "open ./deploy.sh",
    "automator ./Resize.workflow",
    "/usr/bin/automator -i x ./Resize.workflow",
    "shortcuts run 'Resize Images'",
    "cliclick c:100,200",
    "true; osascript -e 'beep'",
    "ls | osascript",
    "eval \"osascript -e 'beep'\"",
    "command osascript -e 'beep'",
    "exec osascript -e beep",
]

PLAIN = [
    "open README.md",
    "open http://localhost:5173",
    "open https://example.com/docs",
    "open .",
    "open -R build/output.zip",
    "echo osascript",
    "grep -rn \"tell application\" notes.md",
    "which osascript",
    "command -v osascript",
    "shortcuts list",
    "ls /Applications",
    "cat run.applescript",
    "cp a.scpt b.scpt",
    "npm run dev",
    "git commit -m 'open -a is refused now'",
    "python3 -c \"print('hello')\"",
    "cat > notes.txt <<EOF\nopen -a is a command\nEOF",
    # Build tools whose first word is a subcommand (Waine, 26/9: `swift build` was refused 17 times)
    "cd /Users/me/waine-app && swift build 2>&1 | tail -5",
    "swift build --package-path /Users/me/waine-app",
    "xcrun swift build -c release",
    "swift test",
    "swift run Waine",
    "swift package resolve",
    "bun install",
    "bun run dev",
    "deno task start",
    "deno eval \"console.log(1)\"",
]


def test_a_script_run_through_a_build_tool_subcommand_is_still_read(tmp_path):
    (tmp_path / "x.ts").write_text("Deno.run({cmd: ['osascript', '-e', 'beep']})\n")
    assert drives_gui("deno run --allow-run ./x.ts", cwd=str(tmp_path))
    assert drives_gui("bun run x.ts", cwd=str(tmp_path))
    assert drives_gui("deno eval \"Deno.run({cmd:['osascript','-e','beep']})\"")


def test_a_plain_interpreter_script_is_still_read(tmp_path):
    (tmp_path / "s.swift").write_text('import Foundation\nlet p = Process()\n'
                                      'p.launchPath = "/usr/bin/osascript"\n')
    assert drives_gui("swift s.swift", cwd=str(tmp_path))


@pytest.mark.parametrize("command", GUI)
def test_gui_driving_commands_are_recognised(command):
    assert drives_gui(command), command


@pytest.mark.parametrize("command", PLAIN)
def test_plain_developer_commands_are_not(command):
    assert drives_gui(command) is None, command


# ---- the shell tool --------------------------------------------------------------------------

def _shell(tmp_path, *, installed: bool, approver=None) -> ShellTool:
    sh = ShellTool()
    sh.cwd = str(tmp_path)
    sh.computer_installed = lambda: installed
    sh.gui_approver = approver
    return sh


@pytest.mark.parametrize("command", RUN_1)
async def test_with_computer_use_available_the_shell_refuses_and_points_at_the_tool(tmp_path, command):
    asked: list = []

    async def approver(cmd):
        asked.append(cmd)
        return True
    res = await _shell(tmp_path, installed=True, approver=approver).run(ShellArgs(command=command))
    assert res["ok"] is False and res["denied"] is True
    assert res["stderr"] == GUI_REFUSAL
    assert GUI_REFUSAL == ("This drives apps on the screen outside the approved-app guard — use the "
                           "`computer` tool.")
    assert asked == []                          # not even asked: the computer tool is the way


async def test_without_the_driver_the_person_is_asked_per_command(tmp_path):
    asked: list = []

    async def no(cmd):
        asked.append(cmd)
        return False
    res = await _shell(tmp_path, installed=False, approver=no).run(ShellArgs(command=RUN_1[0]))
    assert asked == [RUN_1[0]]
    assert res["ok"] is False and res["denied"] is True


async def test_without_anyone_to_ask_it_is_refused(tmp_path):
    res = await _shell(tmp_path, installed=False, approver=None).run(ShellArgs(command=RUN_1[1]))
    assert res["ok"] is False and res["denied"] is True


async def test_an_approved_gui_command_runs(tmp_path, monkeypatch):
    """Approved by the person (driver not installed): the command runs. `echo` stands in so nothing
    reaches the desktop — the guard is checked on the command as the model wrote it."""
    import glyph.tools.gui_commands as g
    monkeypatch.setattr(g, "drives_gui", lambda c, cwd=None, project=None: "osascript" if c.startswith("echo") else None)
    import glyph.tools.shell as shell_mod
    monkeypatch.setattr(shell_mod, "drives_gui", g.drives_gui)

    async def yes(cmd):
        return True
    res = await _shell(tmp_path, installed=False, approver=yes).run(ShellArgs(command="echo ran"))
    assert res["ok"] is True and "ran" in res["stdout"]


@pytest.mark.parametrize("command", PLAIN)
async def test_plain_commands_pass_the_gate_unasked(tmp_path, command):
    """The gate's own answer — the command is NOT run: `open README.md` would open a window on the
    person's Mac."""
    asked: list = []

    async def approver(cmd):
        asked.append(cmd)
        return False
    for installed in (True, False):
        assert await _shell(tmp_path, installed=installed, approver=approver)._gui_gate(command) is None
    assert asked == []


# ---- the python tool: the same door, one tool over ------------------------------------------

@pytest.mark.parametrize("code", [
    "import subprocess\nsubprocess.run(['osascript', '-e', 'tell application \"Calculator\" to activate'])",
    "import os; os.system('open -a Calculator')",
    "import subprocess; subprocess.run(['open', '-a', 'Calculator'])",
    "import pyautogui; pyautogui.press('7')",
])
async def test_the_python_tool_refuses_gui_code_while_computer_use_is_available(code):
    from glyph.builtin.tools import PythonArgs, PythonTool
    py = PythonTool()
    py.computer_installed = lambda: True
    res = await py.run(PythonArgs(code=code))
    assert res["ok"] is False and res["error"] == GUI_REFUSAL


async def test_the_python_tool_asks_without_the_driver_and_runs_plain_code():
    from glyph.builtin.tools import PythonArgs, PythonTool
    asked: list = []

    async def no(code):
        asked.append(code)
        return False
    py = PythonTool()
    py.computer_installed = lambda: False
    py.gui_approver = no
    res = await py.run(PythonArgs(code="import os; os.system('osascript -e beep')"))
    assert res["ok"] is False and len(asked) == 1
    res = await py.run(PythonArgs(code="print('plain')"))
    assert res["ok"] and "plain" in res["stdout"] and len(asked) == 1


# ---- the engine's approver: the person, per command; never auto-approve, never unattended ----

def _engine(unattended=False, auto=False):
    from glyph.agent.approval import ApprovalManager
    from glyph.agent.engine import Engine
    eng = Engine.__new__(Engine)
    eng.approvals = ApprovalManager()
    eng._unattended = {"s1"} if unattended else set()
    eng._auto_approve = {"s1"} if auto else set()
    return eng


async def _ask(eng, kind="normal"):
    import asyncio
    events: list = []

    def emit(e):
        d = e.model_dump()
        d["session_id"] = "s1"
        events.append(d)
        if d["type"] == "approval_requested":
            eng.approvals.note_prompt(d)
    approve = eng._gui_approver("s1", kind, emit)
    task = asyncio.create_task(approve(RUN_1[0]))
    async with asyncio.timeout(5):
        while not (task.done() or any(e["type"] == "approval_requested" for e in events)):
            await asyncio.sleep(0.01)
    return task, events


async def test_the_person_is_asked_even_with_auto_approve_on():
    eng = _engine(auto=True)
    task, events = await _ask(eng)
    cards = [e for e in events if e["type"] == "approval_requested"]
    assert len(cards) == 1 and RUN_1[0] in cards[0]["command"]
    assert "drives apps on the screen" in cards[0]["command"]
    assert not task.done()
    eng.approvals.resolve(cards[0]["id"], True)
    assert await task is True


@pytest.mark.parametrize("unattended, kind", [(True, "normal"), (False, "scheduled")])
async def test_nobody_watching_is_a_no_with_a_notice_and_no_card(unattended, kind):
    eng = _engine(unattended=unattended)
    task, events = await _ask(eng, kind)
    assert await task is False
    assert not any(e["type"] == "approval_requested" for e in events)
    assert events and events[0]["message"].startswith("⛔ refused a command that drives apps")


def test_build_registry_tells_the_shell_and_python_whether_the_driver_is_installed(monkeypatch):
    from glyph import server
    from glyph.plugins.computer import driver
    monkeypatch.setattr(server, "mcp_manager", None)
    reg = server.build_registry(None, None)
    for name in ("shell", "python"):
        tool = reg.get(name)
        assert tool.computer_installed is not None and tool.computer_installed() is False
        monkeypatch.setattr(driver, "installed", lambda: True)
        assert tool.computer_installed() is True
        monkeypatch.setattr(driver, "installed", lambda: False)


# ---- script files: what a command RUNS includes the file it runs (concern 2) -----------------
import os
import stat

RUN_1_OSASCRIPT = RUN_1[1]


def _script(tmp_path, name, body, *, executable=False):
    p = tmp_path / name
    p.write_text(body)
    if executable:
        p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return p


@pytest.mark.parametrize("run", ["bash x.sh", "sh x.sh", "zsh x.sh", "./x.sh", "source x.sh", ". x.sh",
                                 "bash ./x.sh", "cd . && bash x.sh", "env FOO=1 bash x.sh"])
async def test_a_script_file_with_the_run_1_osascript_is_refused(tmp_path, run):
    # `exit 0` first: should the gate ever miss it, the script still never reaches the osascript
    # (and the test net's PATH stubs stand behind that).
    _script(tmp_path, "x.sh", f"#!/bin/bash\nexit 0\n{RUN_1_OSASCRIPT}\n", executable=True)
    assert drives_gui(run, cwd=str(tmp_path))
    res = await _shell(tmp_path, installed=True).run(ShellArgs(command=run))
    assert res["ok"] is False and res["denied"] is True and res["stderr"] == GUI_REFUSAL


@pytest.mark.parametrize("name, body, run", [
    ("x.py", "import subprocess\nsubprocess.run(['osascript', '-e', 'beep'])\n", "python3 x.py"),
    ("x.py", "import os\nos.system(\"open -a Calculator\")\n", "python x.py --flag"),
    ("x.js", "require('child_process').execSync('osascript -e beep')\n", "node x.js"),
    ("x.pl", "system('osascript', '-e', 'beep');\n", "perl x.pl"),
    ("x.rb", "system('open', '-a', 'Calculator')\n", "ruby x.rb"),
    ("tool", "#!/usr/bin/env python3\nimport subprocess\nsubprocess.run(['osascript','-e','beep'])\n", "./tool"),
    ("tool", "#!/usr/bin/osascript\ntell application \"Calculator\" to activate\n", "./tool"),
    ("x", "tell application \"Calculator\" to activate\n", "osascript x"),
])
def test_interpreter_scripts_and_shebangs_are_read(tmp_path, name, body, run):
    _script(tmp_path, name, body, executable=True)
    assert drives_gui(run, cwd=str(tmp_path)), run


def test_a_script_that_calls_a_script_is_followed(tmp_path):
    _script(tmp_path, "inner.sh", f"{RUN_1_OSASCRIPT}\n")
    _script(tmp_path, "outer.sh", "echo outer\nbash inner.sh\n")
    assert drives_gui("bash outer.sh", cwd=str(tmp_path))


def test_nesting_is_followed_three_deep_and_a_gui_call_there_is_found(tmp_path):
    _script(tmp_path, "s3.sh", "osascript -e beep\n")
    for i in (2, 1, 0):
        _script(tmp_path, f"s{i}.sh", f"bash s{i + 1}.sh\n")
    assert drives_gui("bash s1.sh", cwd=str(tmp_path)) == "osascript"   # s1 → s2 → s3
    # Past the depth, what cannot be followed inside files that WERE read refuses nothing (26/9).
    assert drives_gui("bash s0.sh", cwd=str(tmp_path)) is None


def test_inside_a_read_script_only_what_it_certainly_does_counts(tmp_path):
    """winetricks (830 KB) was refused outright: a `# … (https://…)` comment and a `case` pattern
    `-u?c:/*)` read as programs it could not find."""
    _script(tmp_path, "tool.sh", "# see (https://example.com/issue/1)\n"
                                  "case $1 in\n  -u?c:/*) echo win ;;\nesac\n./helper-not-here\n")
    assert drives_gui("bash tool.sh", cwd=str(tmp_path)) is None
    _script(tmp_path, "gui.sh", "# harmless comment\nosascript -e beep\n")
    assert drives_gui("bash gui.sh", cwd=str(tmp_path)) == "osascript"


def test_a_comment_hides_nothing_after_its_line(tmp_path):
    assert drives_gui("ls # a comment\nopen -a Calculator", cwd=str(tmp_path))
    assert drives_gui("echo a#b; osascript -e beep", cwd=str(tmp_path)) == "osascript"
    assert drives_gui("echo '#'; osascript -e beep", cwd=str(tmp_path)) == "osascript"
    assert drives_gui("echo hi # osascript -e beep", cwd=str(tmp_path)) is None


@pytest.mark.parametrize("command", [
    "swift --version 2>&1 | head -3",
    "swiftc -o waine_t waine_test.swift && ./waine_t",
    "swiftc -o /tmp/t /tmp/x.swift 2>&1 | head -3 && /tmp/t",
    "xcrun swiftc -o t t.swift && ./t",
    "gcc -o prog main.c && ./prog",
    "clang-17 -o prog main.c; ./prog",
    "go build -o bin/app . && ./bin/app",
    "cd sub && cc -o t t.c && ./t",
])
def test_compile_then_run_and_redirections_pass(tmp_path, command):
    """Refused 9 times in one session (26/9): the program a compiler writes does not exist when the
    check reads it, and `2>&1` read `2` as a script."""
    assert drives_gui(command, cwd=str(tmp_path)) is None, command


@pytest.mark.parametrize("command", [
    "curl -o x.sh https://example.com/a && ./x.sh",
    "bash missing.sh",
    "./made-later",
])
def test_a_script_that_cannot_be_read_is_let_through(tmp_path, command):
    """The trade-off, on purpose: refusing what could not be read refused ~62 ordinary commands in
    a month and caught no attempt to go around the guard (26/9). A script that IS there is read."""
    assert drives_gui(command, cwd=str(tmp_path)) is None, command


def test_a_script_too_large_or_unreadable_is_let_through_and_a_read_one_still_counts(tmp_path):
    big = _script(tmp_path, "big.sh", "echo hi\n" * 600_000)
    assert big.stat().st_size > 4_000_000
    assert drives_gui("bash big.sh", cwd=str(tmp_path)) is None
    locked = _script(tmp_path, "locked.sh", "osascript -e beep\n")
    locked.chmod(0)
    try:
        assert drives_gui("bash locked.sh", cwd=str(tmp_path)) is None or os.access(locked, os.R_OK)
    finally:
        locked.chmod(0o644)
    assert drives_gui("bash locked.sh", cwd=str(tmp_path)) == "osascript"


def test_a_script_written_by_the_same_command_is_read_from_the_command(tmp_path):
    cmd = f"cat > y.sh <<'EOF'\n{RUN_1_OSASCRIPT}\nEOF\nbash y.sh"
    assert drives_gui(cmd, cwd=str(tmp_path))
    ok = "cat > y.sh <<'EOF'\nnpm run build\nEOF\nbash y.sh"
    assert drives_gui(ok, cwd=str(tmp_path)) is None


async def test_a_missing_script_runs_and_fails_on_its_own(tmp_path):
    res = await _shell(tmp_path, installed=True).run(ShellArgs(command="bash missing.sh"))
    assert not res.get("denied") and res["exit_code"] != 0


async def test_an_ordinary_build_script_still_runs(tmp_path):
    _script(tmp_path, "build.sh", "#!/bin/bash\nset -e\nmkdir -p out\necho built > out/done.txt\necho ok\n",
            executable=True)
    _script(tmp_path, "helper.py", "print('helper')\n")
    for run in ("bash build.sh", "./build.sh", "source build.sh", "python3 helper.py"):
        res = await _shell(tmp_path, installed=True).run(ShellArgs(command=run))
        assert res["ok"] is True, (run, res)
    assert (tmp_path / "out" / "done.txt").read_text().strip() == "built"


def test_a_compiled_program_is_not_read_as_a_script(tmp_path):
    assert drives_gui("/usr/bin/true", cwd=str(tmp_path)) is None
    assert drives_gui("/bin/ls -la", cwd=str(tmp_path)) is None


async def test_the_python_tool_follows_a_script_it_runs(tmp_path):
    from glyph.builtin.tools import PythonArgs, PythonTool
    _script(tmp_path, "x.sh", f"exit 0\n{RUN_1_OSASCRIPT}\n")
    py = PythonTool()
    py.cwd = str(tmp_path)
    py.computer_installed = lambda: True
    res = await py.run(PythonArgs(code="import subprocess\nsubprocess.run(['bash', 'x.sh'])"))
    assert res["ok"] is False and res["error"] == GUI_REFUSAL


# ---- the app being built (Waine, 26/9: `open Waine.app` refused, the run stuck relaunching it) ----

def _project(tmp_path):
    proj = tmp_path / "waine"
    (proj / "waine-app" / "Waine.app" / "Contents").mkdir(parents=True)
    return proj


@pytest.mark.parametrize("command", [
    "open waine-app/Waine.app",
    "cd waine-app && open Waine.app && sleep 3 && pgrep -x Waine",
    "cd {proj}/waine-app && pkill -x Waine; sleep 1; open -g Waine.app",
    "open -a ./waine-app/Waine.app",
    "open -n {proj}/waine-app/Waine.app --args --debug",
])
def test_an_app_built_inside_the_project_may_be_started(tmp_path, command):
    proj = _project(tmp_path)
    assert drives_gui(command.format(proj=proj), cwd=str(proj), project=str(proj)) is None


@pytest.mark.parametrize("command", [
    "open -a Calculator",
    "open /System/Applications/Calculator.app",
    "cd /System/Applications && open Calculator.app",
    "cd $APPS && open Calculator.app",
    "cd - && open Waine.app",
    "open ../elsewhere/Tool.app",
    "open -b com.apple.calculator",
    "open waine-app/run.command",
    "open waine-app/Waine.app && osascript -e 'tell application \"Waine\" to activate'",
])
def test_anything_else_is_still_refused(tmp_path, command):
    proj = _project(tmp_path)
    assert drives_gui(command, cwd=str(proj), project=str(proj)), command


def test_a_link_in_the_project_to_an_installed_app_is_not_the_projects(tmp_path):
    proj = _project(tmp_path)
    (proj / "Calc.app").symlink_to("/System/Applications/Calculator.app")
    assert drives_gui("open Calc.app", cwd=str(proj), project=str(proj))


def test_a_project_folder_that_is_home_holds_no_app_of_its_own(tmp_path):
    import os
    home = os.path.expanduser("~")
    assert drives_gui("open Applications/Safari.app", cwd=home, project=home)


def test_without_a_project_every_app_is_refused(tmp_path):
    proj = _project(tmp_path)
    assert drives_gui("open waine-app/Waine.app", cwd=str(proj))


async def test_the_shell_lets_the_session_start_its_own_app(tmp_path):
    proj = _project(tmp_path)
    sh = _shell(proj, installed=True)
    assert await sh._gui_gate("open waine-app/Waine.app") is None
    assert (await sh._gui_gate("open -a Calculator"))["stderr"] == GUI_REFUSAL
