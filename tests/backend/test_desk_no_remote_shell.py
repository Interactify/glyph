"""A desk run never logs into another machine (30/11: a Tester ssh'd to beta and ran mysql as root
looking for a login). Its shell refuses remote shells and copies; everything else still runs."""
import pytest

from glyph.agent.desk_kinds import wire_fix, wire_test
from glyph.agent.investigate import wire_investigate
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellArgs, ShellTool, opens_remote_shell

REMOTE = ["ssh beta.example.com 'docker ps'", "cd x && ssh host ls", "scp a host:/b", "rsync -av ./x host:/y",
          "rsync -e ssh a b", "DOCKER_HOST=ssh://h docker ps", "docker -H ssh://h ps",
          "for i in 1; do ssh h; done", "x=$(ssh h cat f)", "sftp host", "env FOO=1 ssh h"]
LOCAL = ["grep -rn ssh .", 'echo "use ssh later"', "rsync -av ./a ./b", "ls ~/.ssh", "docker compose ps",
         "curl -s https://beta.example.com/app", "cat deploy.sh | grep ssh", "npm test"]


@pytest.mark.parametrize("command", REMOTE)
def test_remote_commands_are_seen(command):
    assert opens_remote_shell(command)


@pytest.mark.parametrize("command", LOCAL)
def test_local_commands_are_not(command):
    assert not opens_remote_shell(command)


@pytest.mark.asyncio
async def test_a_no_remote_shell_refuses_ssh_and_runs_the_rest(tmp_path):
    shell = ShellTool()
    shell.cwd = str(tmp_path)
    shell.no_remote = True
    out = await shell.run(ShellArgs(command="ssh beta.example.com 'docker ps'"))
    assert out["ok"] is False and out.get("denied") and "browser" in out["stderr"]
    assert (await shell.run(ShellArgs(command="echo ok")))["stdout"].strip() == "ok"


@pytest.mark.parametrize("kind,wire", [("fix", lambda r, s, d: wire_fix(r, s, d, set())),
                                       ("test_pr", lambda r, s, d: wire_test(r, s, d, set())),
                                       ("investigate", lambda r, s, d: wire_investigate(r, s, d, set()))])
def test_every_desk_kind_with_a_shell_gets_no_remote(tmp_path, kind, wire):
    reg = ToolRegistry([ShellTool()])
    wire(reg, {"kind": kind}, str(tmp_path))
    assert reg.get("shell").no_remote is True


def test_an_ordinary_chat_keeps_ssh(tmp_path):
    assert ShellTool().no_remote is False
