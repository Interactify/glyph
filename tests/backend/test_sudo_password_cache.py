"""The sudo password is asked for ONCE per machine per session.

Two behaviours together make that true, and each is tested here:

  * the engine's cache holds a password for as long as the session lives (it used to expire
    after ~5 minutes, which re-prompted in the middle of a long server update), and
  * the shell keys that cache per host, so `ssh a "sudo …"` and `ssh b "sudo …"` don't
    overwrite each other's password and ping-pong prompts between two machines.

Throughout: the password lives in backend RAM only. It must never reach an event, and
`forget_sudo` must be able to drop it.
"""
import tempfile

import pytest

from glyph.agent.engine import Engine
from glyph.tools.shell import ShellTool, ShellArgs


# --- the shell side: which cache key does a command ask under? ------------------------------


@pytest.fixture
def short_home(monkeypatch):
    """GLYPH_HOME on a short path: the ssh askpass socket lives under it, and macOS caps an
    AF_UNIX path at 104 chars — pytest's tmp_path (/private/var/folders/…) blows past it."""
    home = tempfile.mkdtemp()
    monkeypatch.setattr("glyph.config.GLYPH_HOME", home)
    return home


def _recording_shell(monkeypatch, stderr="", ok=True):
    """A ShellTool whose _exec is faked, plus the list of (force, key, prompt) it asked for."""
    tool = ShellTool()
    asked: list[tuple] = []

    async def provider(force, key="sudo", prompt="sudo password required"):
        asked.append((force, key, prompt))
        return "hunter2"

    async def fake_exec(command, pw_input, args, extra_env=None, waiting=None):
        return {"ok": ok, "exit_code": 0 if ok else 1, "stdout": "", "stderr": stderr,
                "truncated": False, "timed_out": False}

    tool.password_provider = provider
    monkeypatch.setattr(tool, "_exec", fake_exec)
    return tool, asked


@pytest.mark.asyncio
async def test_local_sudo_asks_under_the_plain_sudo_key(monkeypatch, short_home):
    tool, asked = _recording_shell(monkeypatch)
    await tool.run(ShellArgs(command="sudo apt update"))
    assert [k for _, k, _ in asked] == ["sudo"]


@pytest.mark.asyncio
async def test_remote_sudo_asks_under_a_per_host_key(monkeypatch, short_home):
    tool, asked = _recording_shell(monkeypatch)
    await tool.run(ShellArgs(command='ssh prod "sudo apt update"'))
    assert [k for _, k, _ in asked] == ["sudo:prod"]


@pytest.mark.asyncio
async def test_the_prompt_names_the_host_it_is_for(monkeypatch, short_home):
    # The card the user answers has to say WHICH machine wants the password — otherwise two
    # servers with different sudo passwords produce two identical-looking prompts.
    tool, asked = _recording_shell(monkeypatch)
    await tool.run(ShellArgs(command='ssh prod "sudo apt update"'))
    assert "prod" in asked[0][2]


@pytest.mark.asyncio
async def test_two_hosts_do_not_share_one_cache_entry(monkeypatch, short_home):
    tool, asked = _recording_shell(monkeypatch)
    await tool.run(ShellArgs(command='ssh a "sudo apt update"'))
    await tool.run(ShellArgs(command='ssh b "sudo apt update"'))
    assert [k for _, k, _ in asked] == ["sudo:a", "sudo:b"]


@pytest.mark.asyncio
async def test_a_wrong_password_is_re_asked_under_the_same_host_key(monkeypatch, short_home):
    # The retry must land on the key it failed under. Asking under "sudo" would store the
    # correction in the wrong slot — the host would ask again on the very next command.
    tool, asked = _recording_shell(monkeypatch, stderr="sudo: 3 incorrect password attempts", ok=False)
    await tool.run(ShellArgs(command='ssh prod "sudo apt update"'))
    assert [(f, k) for f, k, _ in asked] == [(False, "sudo:prod"), (True, "sudo:prod")]


# --- the engine side: how long does the cache hold, and can it be dropped? -------------------


class _Approvals:
    """Stand-in for ApprovalManager: hands back queued answers, counts the asks."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = 0

    async def request(self, pid):
        self.asked += 1
        return self.answers.pop(0) if self.answers else ""


def _engine(*answers):
    eng = Engine.__new__(Engine)
    eng._sudo_pw = {}
    eng.approvals = _Approvals(*answers)
    events: list = []
    return eng, eng.approvals, events, events.append


@pytest.mark.asyncio
async def test_a_cached_password_is_reused_without_a_second_prompt():
    eng, approvals, events, emit = _engine("hunter2")
    first = await eng._password_for("s1", emit, False, "sudo", "p")
    second = await eng._password_for("s1", emit, False, "sudo", "p")
    assert (first, second) == ("hunter2", "hunter2")
    assert approvals.asked == 1
    assert len(events) == 1, "a cached password must not emit a second prompt"


@pytest.mark.asyncio
async def test_the_cache_outlives_the_old_five_minute_window(monkeypatch):
    # The bug: `exp = now + 300` re-prompted mid-update. Time passing must change nothing.
    # A shim stands in for the whole module rather than patching time.monotonic itself — that
    # function is also asyncio's event-loop clock, and freezing it globally is not worth the risk.
    import types
    import glyph.agent.engine as engine_mod
    clock = [1000.0]
    monkeypatch.setattr(engine_mod, "time",
                        types.SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0]))
    eng, approvals, events, emit = _engine("hunter2")
    await eng._password_for("s1", emit, False, "sudo", "p")
    clock[0] += 24 * 60 * 60  # a day later, same session
    assert await eng._password_for("s1", emit, False, "sudo", "p") == "hunter2"
    assert approvals.asked == 1


@pytest.mark.asyncio
async def test_each_host_keeps_its_own_password():
    eng, approvals, events, emit = _engine("pw-a", "pw-b")
    assert await eng._password_for("s1", emit, False, "sudo:a", "p") == "pw-a"
    assert await eng._password_for("s1", emit, False, "sudo:b", "p") == "pw-b"
    assert await eng._password_for("s1", emit, False, "sudo:a", "p") == "pw-a"
    assert approvals.asked == 2, "host b's password must not have displaced host a's"


@pytest.mark.asyncio
async def test_force_re_asks_and_replaces_the_cached_password():
    eng, approvals, events, emit = _engine("wrong", "right")
    await eng._password_for("s1", emit, False, "sudo", "p")
    assert await eng._password_for("s1", emit, True, "sudo", "p") == "right"
    assert await eng._password_for("s1", emit, False, "sudo", "p") == "right"
    assert approvals.asked == 2


@pytest.mark.asyncio
async def test_an_empty_answer_caches_nothing():
    eng, approvals, events, emit = _engine("", "hunter2")
    assert await eng._password_for("s1", emit, False, "sudo", "p") is None
    assert await eng._password_for("s1", emit, False, "sudo", "p") == "hunter2"
    assert approvals.asked == 2


@pytest.mark.asyncio
async def test_sessions_do_not_share_passwords():
    eng, approvals, events, emit = _engine("pw-1", "pw-2")
    assert await eng._password_for("s1", emit, False, "sudo", "p") == "pw-1"
    assert await eng._password_for("s2", emit, False, "sudo", "p") == "pw-2"
    assert await eng._password_for("s1", emit, False, "sudo", "p") == "pw-1"


@pytest.mark.asyncio
async def test_forget_sudo_drops_the_sessions_passwords():
    # "For as long as the session lives" is only honest if something ends it. Without this the
    # passwords of dead sessions sit in RAM until the server restarts.
    eng, approvals, events, emit = _engine("hunter2", "hunter3")
    await eng._password_for("s1", emit, False, "sudo", "p")
    eng.forget_sudo("s1")
    assert await eng._password_for("s1", emit, False, "sudo", "p") == "hunter3"
    assert approvals.asked == 2


def test_forget_sudo_on_an_unknown_session_is_harmless():
    eng, *_ = _engine()
    eng.forget_sudo("never-seen")


@pytest.mark.asyncio
async def test_the_password_never_reaches_an_emitted_event():
    eng, approvals, events, emit = _engine("hunter2")
    await eng._password_for("s1", emit, False, "sudo", "sudo password for prod")
    assert events and not any("hunter2" in str(e.model_dump()) for e in events)


@pytest.mark.asyncio
async def test_no_approvals_channel_means_no_password():
    eng, *_rest = _engine()
    eng.approvals = None
    assert await eng._password_for("s1", lambda e: None, False, "sudo", "p") is None


# --- which machine is the sudo actually on? -------------------------------------------------
#
# Getting this wrong is not cosmetic: keying a LOCAL sudo under `sudo:prod` means the local
# password is later fed to prod's sudo. It fails and re-prompts, but it is still the wrong
# password sent to the wrong machine, so the rule is positional rather than "mentions ssh".


@pytest.mark.parametrize("command, key", [
    ('ssh prod "sudo apt update"', "sudo:prod"),          # quoted remote command
    ("ssh prod sudo apt update", "sudo:prod"),            # unquoted remote command
    ("ssh -p 2222 alice@prod 'sudo reboot'", "sudo:alice@prod"),
    ("sudo apt update", "sudo"),                          # no ssh at all
    ("ssh prod uptime && sudo ls", "sudo"),               # sudo is LOCAL, after the ssh returns
    ("sudo ls && ssh prod uptime", "sudo"),               # sudo is LOCAL, before the ssh
    ("rsync -e ssh ./a prod:/b && sudo ls", "sudo"),      # ssh is an argument, not a command
])
def test_sudo_cache_key_names_the_machine_the_sudo_runs_on(command, key):
    from glyph.tools.shell import _sudo_cache_key
    assert _sudo_cache_key(command)[0] == key


def test_a_local_sudo_key_carries_a_generic_prompt():
    from glyph.tools.shell import _sudo_cache_key
    assert _sudo_cache_key("sudo apt update")[1] == "sudo password required"


# --- the passwords must be dropped when the session they belong to is gone ------------------


class _StubEngine:
    """Only what the delete endpoints touch."""

    def __init__(self):
        self.forgotten: list[str] = []

    def forget_sudo(self, session_id):
        self.forgotten.append(session_id)

    async def remove(self, session_id):
        pass

    async def disarm_pause_after_task(self, session_id):
        pass


class _StubDb:
    def __init__(self, sessions=()):
        self._sessions = list(sessions)

    async def get_project(self, project_id):
        return {"id": project_id, "root_dir": ""} if project_id == "p1" else None

    async def list_parts(self, project_id):
        return []

    async def list_sessions(self, project_id):
        return [s for s in self._sessions if s["project_id"] == project_id]

    async def get_session(self, session_id):
        return next((s for s in self._sessions if s["id"] == session_id), None)

    async def delete_session(self, session_id):
        pass

    async def delete_project(self, project_id):
        pass


@pytest.fixture
def stub_app(monkeypatch):
    from glyph import server
    eng, db = _StubEngine(), _StubDb()
    monkeypatch.setattr(server.app.state, "engine", eng, raising=False)
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    return server, eng, db


@pytest.mark.asyncio
async def test_deleting_a_session_forgets_its_passwords(stub_app):
    server, eng, _db = stub_app
    await server.delete_session("s1")
    assert eng.forgotten == ["s1"]


@pytest.mark.asyncio
async def test_deleting_a_project_forgets_its_sessions_passwords(stub_app, monkeypatch, tmp_path):
    server, eng, db = stub_app
    db._sessions = [{"id": "s1", "project_id": "p1"}, {"id": "s2", "project_id": "p1"},
                    {"id": "other", "project_id": "p2"}]
    monkeypatch.setattr(server, "_autopilot_tasks", {})
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / pid))

    async def _noop_release(pid):
        pass
    from glyph.plugins.godot import provisioning
    monkeypatch.setattr(provisioning, "_release_provisioned", _noop_release)

    await server.delete_project("p1")
    assert sorted(eng.forgotten) == ["s1", "s2"]


# --- a re-ask must be able to help ----------------------------------------------------------
#
# `_SUDO_AUTH_FAIL` lumped two different failures together. "try again" / "incorrect password"
# mean the password we sent was WRONG, and asking again is exactly right. But "a password is
# required" / "a terminal is required" / "no askpass" mean sudo never GOT one — `sudo -n`, no
# tty, no helper. Re-prompting there asks the human to fix something the password was never the
# cause of, and the retry fails identically. Worse, when nobody answers that pointless prompt,
# the engine used to read the empty answer as "drop it" and threw away a correct password.


@pytest.mark.parametrize("stderr, re_asks", [
    ("sudo: 3 incorrect password attempts", True),
    ("sudo: 1 incorrect password attempt", True),
    # A bare "Sorry, try again." carries no "sudo", and the predicate deliberately requires it
    # so another program saying the same words cannot trigger a password prompt. With `-S` sudo
    # exhausts stdin and prints the "sudo: N incorrect password attempt" line above anyway.
    ("Sorry, try again.", False),
    ("sudo: a password is required", False),          # `sudo -n` — never prompted at all
    ("sudo: a terminal is required to read the password", False),
    ("sudo: no askpass program specified", False),
    ("sudo: no password was provided", False),        # stdin delivery failed, not the password
    ("ssh: connect to host prod port 22: Connection refused", False),   # not a sudo failure
])
@pytest.mark.asyncio
async def test_only_a_wrong_password_is_worth_asking_about_again(monkeypatch, short_home,
                                                                 stderr, re_asks):
    tool, asked = _recording_shell(monkeypatch, stderr=stderr, ok=False)
    await tool.run(ShellArgs(command='ssh prod "sudo -n systemctl status web"'))
    assert len(asked) == (2 if re_asks else 1)


@pytest.mark.asyncio
async def test_an_unanswered_re_ask_keeps_the_password_we_had():
    # An empty answer means NOBODY ANSWERED — an unattended run always lands here, and an
    # attended one does whenever the card is dismissed. It does not mean "revoke this
    # password". If what we hold really is wrong, the next command fails and forces another
    # ask anyway, so keeping it costs nothing; dropping it loses a password the human typed.
    eng, approvals, events, emit = _engine("hunter2", "")
    await eng._password_for("s1", emit, False, "sudo:prod", "p")
    assert await eng._password_for("s1", emit, True, "sudo:prod", "p") is None
    assert await eng._password_for("s1", emit, False, "sudo:prod", "p") == "hunter2"
    assert approvals.asked == 2


@pytest.mark.asyncio
async def test_a_command_that_never_delivered_the_password_does_not_lose_it(monkeypatch, short_home):
    # The whole chain, end to end: the human answers once, the command fails with `sudo -n`,
    # and the password is still there for the next command on that host.
    tool = ShellTool()
    asked = []

    async def provider(force, key="sudo", prompt=""):
        asked.append(force)
        return "correct-horse" if not force else ""

    held = {}

    async def fake_exec(command, pw_input, args, extra_env=None, waiting=None):
        held["pw"] = pw_input
        return {"ok": False, "exit_code": 1, "stdout": "",
                "stderr": "sudo: a password is required",
                "truncated": False, "timed_out": False}

    tool.password_provider = provider
    monkeypatch.setattr(tool, "_exec", fake_exec)
    await tool.run(ShellArgs(command='ssh prod "sudo -n systemctl status web"'))
    assert held["pw"] == b"correct-horse\n"
    assert asked == [False], "a sudo that never got the password must not re-ask the human"


# --- one machine, however the command happens to spell it ------------------------------------
#
# The cache key took the command's TEXT literally, so `ssh beta.example.com "sudo …"` and
# `ssh alice@beta.example.com "sudo …"` landed in different slots and the human was asked twice
# for one machine. Observed in a real run: the main agent wrote `alice@host` throughout and a
# sub-agent then wrote the bare host, which is exactly the spelling difference that costs a
# prompt. ssh itself is never in doubt — `ssh -G` answers with the user and host it will
# actually use — so the key is now what ssh says, not what the command happened to say.


def _dump(user="tas", hostname="beta.example.com", port="22"):
    return f"user {user}\nhostname {hostname}\nport {port}\naddressfamily any\n"


@pytest.fixture(autouse=True)
def fake_ssh_config(monkeypatch):
    """Stand in for `ssh -G`, for every test in this module.

    Autouse on purpose: without it a test that runs an ssh command would resolve the host against
    the developer's own ~/.ssh/config, and its cache key would depend on whose machine it ran on.
    An unregistered host dumps nothing, so `_ssh_identity` falls back to the raw token — which is
    what the tests written before the resolver existed already expect."""
    from glyph.tools import shell as sh
    sh._SSH_IDENTITY_CACHE.clear()
    asked: list[str] = []
    table = {}

    async def dump(raw):
        asked.append(raw)
        return table.get(raw, "")

    monkeypatch.setattr(sh, "_ssh_config_dump", dump)
    return table, asked


@pytest.mark.asyncio
async def test_the_same_machine_spelled_two_ways_shares_one_password(fake_ssh_config, monkeypatch,
                                                                     short_home):
    table, _asked = fake_ssh_config
    table["beta.example.com"] = _dump()
    table["alice@beta.example.com"] = _dump()

    tool, asked = _recording_shell(monkeypatch)
    await tool.run(ShellArgs(command='ssh alice@beta.example.com "sudo apt update"'))
    await tool.run(ShellArgs(command='ssh beta.example.com "sudo apt upgrade"'))

    keys = [k for _, k, _ in asked]
    assert keys[0] == keys[1], f"one machine, two cache slots: {keys}"


@pytest.mark.asyncio
async def test_two_different_accounts_on_one_host_stay_apart(fake_ssh_config, monkeypatch,
                                                             short_home):
    # The distinction the original keying was reaching for, kept — but now because ssh reports a
    # different user, not because the command was written differently.
    table, _asked = fake_ssh_config
    table["root@beta.example.com"] = _dump(user="root")
    table["alice@beta.example.com"] = _dump(user="tas")

    tool, asked = _recording_shell(monkeypatch)
    await tool.run(ShellArgs(command='ssh root@beta.example.com "sudo apt update"'))
    await tool.run(ShellArgs(command='ssh alice@beta.example.com "sudo apt update"'))

    keys = [k for _, k, _ in asked]
    assert keys[0] != keys[1], f"two accounts sharing one password slot: {keys}"


@pytest.mark.asyncio
async def test_a_host_on_a_nonstandard_port_is_its_own_machine(fake_ssh_config):
    from glyph.tools.shell import _ssh_identity
    table, _asked = fake_ssh_config
    table["a"] = _dump(port="22")
    table["b"] = _dump(port="2222")
    assert await _ssh_identity("a") != await _ssh_identity("b")


@pytest.mark.asyncio
async def test_an_unreadable_ssh_config_falls_back_to_what_was_written(fake_ssh_config):
    # `ssh -G` can fail (no ssh on PATH, a config it refuses). Falling back to the raw token is
    # the old behaviour: possibly an extra prompt, never a password sent to the wrong machine.
    from glyph.tools.shell import _ssh_identity
    _table, _asked = fake_ssh_config          # nothing registered → empty dump
    assert await _ssh_identity("whatever-host") == "whatever-host"


@pytest.mark.asyncio
async def test_ssh_is_asked_once_per_spelling_not_once_per_command(fake_ssh_config):
    from glyph.tools.shell import _ssh_identity
    table, asked = fake_ssh_config
    table["beta.example.com"] = _dump()
    for _ in range(5):
        await _ssh_identity("beta.example.com")
    assert asked == ["beta.example.com"], f"resolved {len(asked)} times instead of caching"


#: Verbatim from beta.acme.example on 2026-09-20, seq 1188/1189/1190 — `echo … | sudo tee …`.
#: sudo's stdin is the pipe, so the password Glyph had never reached it; sudo read the config line
#: as the password, said so, ran out of input, and said THAT too.
_SUDO_EXHAUSTED_STDIN = (
    "Pseudo-terminal will not be allocated because stdin is not a terminal.\n"
    "[sudo] password for alice: Sorry, try again.\n"
    "[sudo] password for alice: \n"
    "sudo: no password was provided\n"
    "sudo: 1 incorrect password attempt\n"
)


def test_sudo_saying_both_things_at_once_is_not_a_wrong_password():
    """Every phrase above is already tested — one at a time. Real sudo prints them TOGETHER: when
    it exhausts stdin it reports the attempt it made AND that no password was provided. Nothing
    decided which one wins, so "incorrect password attempt" did, and the human was asked again for
    a password that had never been the problem. Three times in two minutes, each one answered."""
    from glyph.tools.shell import _sudo_wrong_password
    assert _sudo_wrong_password(_SUDO_EXHAUSTED_STDIN) is False


def test_a_genuinely_wrong_password_is_still_worth_asking_about():
    """The precedence must not disarm the real case: typing it wrong says only the one thing."""
    from glyph.tools.shell import _sudo_wrong_password
    assert _sudo_wrong_password(
        "[sudo] password for alice: Sorry, try again.\n"
        "sudo: 3 incorrect password attempts\n") is True


def test_a_sudo_behind_a_pipe_is_told_why_no_password_could_reach_it():
    """`echo … | sudo tee …` cannot be given a password: sudo's stdin IS the pipe, so `sudo -S`
    reads the piped data as the password. No number of prompts fixes that — the command has to be
    written differently. Saying so is the difference between the model correcting itself and the
    person being asked a fourth time."""
    from glyph.tools.shell import _piped_sudo_hint

    cmd = 'ssh host \'echo "tas ALL=(root) NOPASSWD: /usr/local/sbin/x" | sudo tee /etc/sudoers.d/x\''
    hint = _piped_sudo_hint(cmd, _SUDO_EXHAUSTED_STDIN)
    assert hint and "stdin" in hint.lower()
    assert "sudo" in hint.lower()


def test_an_ordinary_sudo_failure_gets_no_such_hint():
    """The hint must name a real cause, not decorate every sudo error."""
    from glyph.tools.shell import _piped_sudo_hint
    assert _piped_sudo_hint("sudo ls /root", "sudo: 3 incorrect password attempts") is None
    assert _piped_sudo_hint("echo x | sudo tee f", "") is None      # it worked



@pytest.mark.asyncio
async def test_the_piped_sudo_hint_reaches_the_model(monkeypatch, short_home):
    """A diagnosis the model never sees changes nothing — the failure it reads has to carry it."""
    tool, asked = _recording_shell(monkeypatch, stderr=_SUDO_EXHAUSTED_STDIN, ok=False)
    result = await tool.run(ShellArgs(
        command='echo "tas ALL=(root) NOPASSWD: /usr/local/sbin/x" | sudo tee /etc/sudoers.d/x'))

    assert "hint" in result, result
    assert "stdin" in result["hint"].lower()
    # and it did not ask again for a password that was never the problem
    assert [f for f, _, _ in asked] == [False], asked


@pytest.mark.asyncio
async def test_an_ordinary_sudo_success_carries_no_hint(monkeypatch, short_home):
    tool, _ = _recording_shell(monkeypatch)
    result = await tool.run(ShellArgs(command="sudo apt update"))
    assert "hint" not in result
