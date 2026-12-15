"""A scratch Glyph: booted from the named code, on its own port, with a fresh database seeded with
model settings only — and stopped, with its whole process group, on every path."""
import json
import os
import signal
import socket
import sqlite3
import sys
from pathlib import Path

import httpx
import pytest

from glyph.bench import source
from glyph.bench.scratch import Scratch, ScratchError, ScratchSpec, check_port
from tests.backend.bench_fixtures import SENTINEL, build_source_db

WORKTREE = Path(__file__).resolve().parents[2]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _spec(tmp_path, code=WORKTREE, port=None) -> ScratchSpec:
    return ScratchSpec(code=code, python=Path(sys.executable), port=port or free_port(),
                       root=tmp_path / "scratch")


def test_env_strips_every_glyph_variable_and_sets_its_own(tmp_path, monkeypatch):
    monkeypatch.setenv("GLYPH_DB", "/nope")
    monkeypatch.setenv("GLYPH_HOME", "/nope-home")
    monkeypatch.setenv("GLYPH_SOMETHING_ELSE", "x")
    monkeypatch.setenv("GLYPH_SEARXNG_AUTOSTART", "1")
    monkeypatch.delenv("GLYPH_API_KEYS", raising=False)
    spec = _spec(tmp_path, port=8799)
    env = Scratch(spec).env()
    root = spec.root
    assert env["GLYPH_DB"] == str(root / "glyph.db")
    assert env["GLYPH_HOME"] == str(root / "home")
    assert env["GLYPH_WORKSPACE"] == str(root / "workspace")
    assert env["GLYPH_PORT"] == "8799" and env["GLYPH_HOST"] == "127.0.0.1"
    for flag in ("GLYPH_SEARXNG_AUTOSTART", "GLYPH_SEARCH_BROWSER_AUTOSTART",
                 "GLYPH_AGENT_BROWSER_AUTOSTART"):
        assert env[flag] == "0"
    assert "GLYPH_SOMETHING_ELSE" not in env
    assert "GLYPH_API_KEYS" not in env
    assert env["PYTHONPATH"] == str(WORKTREE / "backend")
    assert env["GLYPH_BENCH_CODE"] == str(WORKTREE)
    assert env["GLYPH_BENCH_SCRATCH"] == "1"
    assert env["GLYPH_BENCH_PARENT"] == str(os.getpid())
    assert set(k for k in env if k.startswith("GLYPH_")) == {
        "GLYPH_PORT", "GLYPH_HOST", "GLYPH_DB", "GLYPH_HOME", "GLYPH_WORKSPACE",
        "GLYPH_SEARXNG_AUTOSTART", "GLYPH_SEARCH_BROWSER_AUTOSTART",
        "GLYPH_AGENT_BROWSER_AUTOSTART", "GLYPH_BENCH_CODE", "GLYPH_BENCH_SCRATCH",
        "GLYPH_BENCH_PARENT"}


def test_env_is_an_allowlist_that_inherits_no_credential(tmp_path, monkeypatch):
    """Anything in the person's shell — an agent socket, a token, a cloud key — would reach every
    command the agent runs. Only what a process needs to run is inherited."""
    for k, v in {"SSH_AUTH_SOCK": "/tmp/agent.sock", "GH_TOKEN": "gh-SECRET", "GITHUB_TOKEN": "x",
                 "OPENAI_API_KEY": "sk-SECRET", "AWS_SECRET_ACCESS_KEY": "aws", "NPM_TOKEN": "npm",
                 "GIT_ASKPASS": "/bin/askpass", "SSH_ASKPASS": "/bin/askpass", "XDG_CONFIG_HOME": "/x",
                 "HOME": "/Users/someone", "LANG": "da_DK.UTF-8", "LC_ALL": "da_DK.UTF-8",
                 "TERM": "xterm", "TMPDIR": "/tmp/", "DOCKER_HOST": "unix:///var/run/docker.sock",
                 "COMPOSE_PROJECT_NAME": "theirs", "TMUX": "/tmp/tmux-1/default,1,0"}.items():
        monkeypatch.setenv(k, v)
    sc = Scratch(_spec(tmp_path))
    env = sc.env()
    inherited = {k for k in env if not k.startswith("GLYPH_")} - {
        "HOME", "GIT_CONFIG_NOSYSTEM", "GIT_TERMINAL_PROMPT", "TMUX_TMPDIR", "DOCKER_HOST",
        "PYTHONPATH", "PLAYWRIGHT_BROWSERS_PATH", "GIT_SSH_COMMAND"}
    assert {k for k in inherited if not k.startswith("LC_")} == {"PATH", "LANG", "TERM", "TMPDIR"}
    assert env["LC_ALL"] == "da_DK.UTF-8"
    assert env["HOME"] == str(sc.user_home) and sc.user_home.is_relative_to(sc.spec.root)
    assert "SECRET" not in json.dumps(env)
    assert env["DOCKER_HOST"] != "unix:///var/run/docker.sock"


def _git_env(sc, request):
    sc.prepare_dirs()
    request.addfinalizer(sc.kill_tmux_dir)
    return sc.env()


def test_git_push_and_gh_fail_inside_the_scratch(tmp_path, monkeypatch, request):
    """Whatever a run does, it cannot push anywhere with the person's credentials: every push URL is
    rewritten to a scheme git has no transport for, there is no credential helper, ssh is off, and
    gh finds no login. No network is touched — the rewrite fails before any connection."""
    import subprocess
    sc = Scratch(_spec(tmp_path))
    env = _git_env(sc, request)
    run = lambda *a, cwd=None: subprocess.run(list(a), cwd=cwd, env=env, capture_output=True,
                                             text=True, timeout=30)
    bare = tmp_path / "bare.git"
    assert run("git", "init", "-q", "--bare", str(bare)).returncode == 0
    work = tmp_path / "work"
    assert run("git", "init", "-q", str(work)).returncode == 0
    (work / "f").write_text("x")
    assert run("git", "add", "f", cwd=work).returncode == 0
    commit = run("git", "commit", "-q", "-m", "m", cwd=work)
    assert commit.returncode == 0, "a minimal identity lets a run commit locally"
    for url in (str(bare), f"file://{bare}", "https://github.invalid/o/r.git",
                "http://github.invalid/o/r.git", "ssh://git@github.invalid/o/r.git",
                "git@github.invalid:o/r.git", "git://github.invalid/o/r.git"):
        r = run("git", "push", url, "HEAD:refs/heads/main", cwd=work)
        assert r.returncode != 0, url
        assert "invalid" in r.stderr.lower() and "remote helper" in r.stderr.lower() \
            or "not a git command" in r.stderr.lower(), (url, r.stderr)
    assert run("git", "--git-dir", str(bare), "for-each-ref").stdout == ""
    assert run("git", "config", "--get-all", "credential.helper").stdout.strip() == ""
    assert run("git", "config", "core.sshCommand").stdout.strip() == "false"
    import shutil
    if shutil.which("gh", path=env["PATH"]):
        r = run("gh", "auth", "token")
        assert r.returncode != 0, "gh must find no login in the scratch"


def test_docker_points_nowhere_unless_allowed(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    sc = Scratch(_spec(tmp_path))
    env = sc.env()
    assert env["DOCKER_HOST"].startswith("unix://")
    sock = env["DOCKER_HOST"][len("unix://"):]
    assert Path(sock).is_relative_to(sc.spec.root) and not Path(sock).exists()
    assert "COMPOSE_PROJECT_NAME" not in env
    import shutil, subprocess
    if shutil.which("docker", path=env["PATH"]):
        r = subprocess.run(["docker", "ps"], env=env, capture_output=True, text=True, timeout=30)
        assert r.returncode != 0

    a = Scratch(ScratchSpec(code=WORKTREE, python=Path(sys.executable), port=free_port(),
                            root=tmp_path / "a", allow_docker=True)).env()
    b = Scratch(ScratchSpec(code=WORKTREE, python=Path(sys.executable), port=free_port(),
                            root=tmp_path / "b", allow_docker=True)).env()
    assert a["DOCKER_HOST"] == "unix:///var/run/docker.sock", "the runner's own docker, when allowed"
    assert a["COMPOSE_PROJECT_NAME"].startswith("glyph-bench-")
    assert a["COMPOSE_PROJECT_NAME"] != b["COMPOSE_PROJECT_NAME"]


def test_the_deadline_and_the_tmux_socket_are_the_scratchs_own(tmp_path):
    sc = Scratch(ScratchSpec(code=WORKTREE, python=Path(sys.executable), port=free_port(),
                             root=tmp_path / "s", deadline=1234567890.0))
    env = sc.env()
    assert env["GLYPH_BENCH_DEADLINE"] == "1234567890"
    assert env["TMUX_TMPDIR"] == str(sc.tmux_dir)
    assert len(str(sc.tmux_dir / "tmux-9999" / "default")) <= 100
    long_root = tmp_path / ("x" * 120)
    far = Scratch(ScratchSpec(code=WORKTREE, python=Path(sys.executable), port=free_port(),
                              root=long_root))
    assert len(str(far.tmux_dir / "tmux-9999" / "default")) <= 100, "a unix socket path is short"


async def test_stop_reaps_a_group_that_ignores_sigterm(tmp_path):
    """The SIGKILL fallback: a child that ignores SIGTERM must not hang `stop` (review M6)."""
    import asyncio as _a
    sc = Scratch(_spec(tmp_path))
    sc.proc = await _a.create_subprocess_exec(
        sys.executable, "-c",
        "import signal,subprocess,sys,time; signal.signal(15, signal.SIG_IGN); "
        "subprocess.Popen([sys.executable, '-c', 'import signal,time; signal.signal(15, signal.SIG_IGN); time.sleep(99)']); "
        "time.sleep(99)", start_new_session=True)
    sc.pgid = sc.proc.pid
    await _a.sleep(0.5)
    await _a.wait_for(sc.stop(timeout=1), 20)
    assert sc.proc.returncode is not None
    assert _group_gone(sc.pgid)


def test_the_env_key_variable_is_the_only_key_path(tmp_path, monkeypatch):
    monkeypatch.setenv("GLYPH_API_KEYS", '{"primary": "k"}')
    assert Scratch(_spec(tmp_path)).env()["GLYPH_API_KEYS"] == '{"primary": "k"}'


def test_port_8765_and_a_busy_port_are_refused(monkeypatch):
    with pytest.raises(ScratchError, match="8765"):
        check_port(8765)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        busy = s.getsockname()[1]
        with pytest.raises(ScratchError, match="in use"):
            check_port(busy)
    monkeypatch.setenv("GLYPH_PORT", "8123")
    with pytest.raises(ScratchError, match="8123"):
        check_port(8123)
    check_port(free_port())


def test_seeding_while_running_is_refused(tmp_path):
    sc = Scratch(_spec(tmp_path))

    class Alive:
        returncode = None
    sc.proc = Alive()
    with pytest.raises(ScratchError):
        sc.seed_settings({"llm_model": "m"})


def _files_contain(root: Path, needle: str) -> list[str]:
    hits = []
    for p in root.rglob("*"):
        if p.is_file() and needle.encode() in p.read_bytes():
            hits.append(str(p))
    return hits


def _group_gone(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


@pytest.fixture
def scratch_env(tmp_path, monkeypatch):
    """HOME in tmp_path; no key in the environment; a fake source DB full of sentinels."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("GLYPH_API_KEYS", raising=False)
    src = tmp_path / "source.db"
    build_source_db(src)
    return src


@pytest.mark.slow
async def test_a_scratch_boots_from_the_named_code_seeds_and_stops(tmp_path, scratch_env):
    rows = source.read_model_settings(scratch_env)
    sc = Scratch(_spec(tmp_path))
    pgids = []
    try:
        await sc.prepare(rows, timeout=90)
        pgids.append(sc.pgid)
        async with httpx.AsyncClient(base_url=sc.base_url, timeout=10) as http:
            got = (await http.get("/api/settings")).json()
        assert got["model"] == "test-model"
        assert got["api_key_set"] is False
        assert [s["id"] for s in got["model_servers"]] == ["primary", "mac", "free"]
        assert not any(s["api_key_set"] for s in got["model_servers"])
    finally:
        await sc.stop()
    assert pgids and all(_group_gone(p) for p in pgids)
    assert sc.proc.returncode is not None
    assert _files_contain(sc.spec.root, SENTINEL) == []
    con = sqlite3.connect(sc.spec.root / "glyph.db")
    try:
        assert con.execute("SELECT count(*) FROM settings WHERE value LIKE ?",
                           (f"%{SENTINEL}%",)).fetchone()[0] == 0
    finally:
        con.close()


@pytest.mark.slow
async def test_an_env_key_reaches_the_scratch_and_no_file_under_it(tmp_path, scratch_env,
                                                                   monkeypatch):
    """The key path end to end: GLYPH_API_KEYS in the runner's environment authenticates the
    scratch, and a settings save inside the scratch still writes it nowhere."""
    monkeypatch.setenv("GLYPH_API_KEYS", json.dumps({"primary": f"{SENTINEL}-env"}))
    sc = Scratch(_spec(tmp_path))
    try:
        await sc.prepare(source.read_model_settings(scratch_env), timeout=90)
        async with httpx.AsyncClient(base_url=sc.base_url, timeout=30) as http:
            got = (await http.get("/api/settings")).json()
            assert got["api_key_set"] is True
            assert (await http.put("/api/settings", json=got)).json()["ok"] is True
    finally:
        await sc.stop()
    assert _files_contain(sc.spec.root, SENTINEL) == []


@pytest.mark.slow
async def test_boot_refuses_code_that_does_not_import_from_itself(tmp_path, scratch_env):
    """A checkout without its own backend would import Glyph from wherever the venv's editable
    install points — another checkout's code, measured as this one's."""
    other = tmp_path / "not-a-checkout"
    other.mkdir()
    sc = Scratch(_spec(tmp_path, code=other))
    with pytest.raises(ScratchError, match="not inside"):
        await sc.boot(timeout=60)
    assert sc.proc.returncode is not None
    assert _group_gone(sc.pgid)


def _pid_gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    # a zombie still answers kill(0); ps knows better
    import subprocess
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
    return not out.strip() or out.strip().startswith("Z")


def _socket_dir(sock: Path) -> str:
    """`sock`, with the private directory tmux would have made for it under TMUX_TMPDIR (0700) —
    `-S` does not create one."""
    sock.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(sock.parent, 0o700)
    return str(sock)


async def _until(pred, timeout: float, step: float = 0.25) -> bool:
    import asyncio as _a
    import time as _t
    end = _t.monotonic() + timeout
    while _t.monotonic() < end:
        if pred():
            return True
        await _a.sleep(step)
    return pred()


@pytest.mark.slow
async def test_a_scratch_stops_itself_at_its_deadline(tmp_path, scratch_env):
    """The runner's poll loop is not the only bound: a scratch whose runner cannot stop it (killed,
    hung) stops itself once GLYPH_BENCH_DEADLINE passes (review I2)."""
    import shutil
    import subprocess
    import time as _t
    sc = Scratch(ScratchSpec(code=WORKTREE, python=Path(sys.executable), port=free_port(),
                             root=tmp_path / "scratch", deadline=_t.time() + 8))
    senv = sc.env()
    try:
        await sc.boot(timeout=60)
        pid = sc.proc.pid
        pane = None
        if shutil.which("tmux"):
            # a dev environment it started: the scratch's own tmux server must go with it. Named by
            # its socket (-S), never by TMUX_TMPDIR alone: that falls back to the person's default
            # server when its directory is missing (conftest `_tmux_names_its_socket`).
            sock = _socket_dir(sc.tmux_socket)
            subprocess.run(["tmux", "-S", sock, "-f", "/dev/null", "new-session", "-d", "-s",
                            "glyph-dev", "sleep 302"], env=senv, check=True)
            pane = int(subprocess.run(["tmux", "-S", sock, "list-panes", "-t", "glyph-dev", "-F",
                                       "#{pane_pid}"], env=senv, capture_output=True,
                                      text=True).stdout.split()[0])
        assert await _until(lambda: sc.proc.returncode is not None, 60), sc.log_tail()
        assert _pid_gone(pid)
        assert await _until(lambda: _group_gone(sc.pgid), 10)
        assert "deadline" in sc.log_tail()
        if pane is not None:
            assert await _until(lambda: _pid_gone(pane), 15), "its tmux outlived the scratch"
            assert subprocess.run(["tmux", "-S", str(sc.tmux_socket), "ls"],
                                  capture_output=True).returncode != 0
    finally:
        await sc.stop()


@pytest.mark.slow
async def test_nothing_the_scratch_ran_in_tmux_survives_stop_and_the_persons_tmux_is_untouched(
        tmp_path, scratch_env, monkeypatch):
    """A dev environment started through tmux lives in a tmux server, outside every process group.
    The scratch gets its own tmux server (TMUX_TMPDIR under its root), never sees the person's, and
    `stop` kills it — with what it runs (review I3)."""
    import shutil
    import subprocess
    if not shutil.which("tmux"):
        pytest.skip("tmux is not installed")
    person = Path("/tmp") / f"gbp-{os.getpid()}-{tmp_path.name[-6:]}"
    person.mkdir()
    penv = {"PATH": os.environ["PATH"], "TMUX_TMPDIR": str(person), "HOME": str(tmp_path)}
    # the person's own tmux, with a Glyph dev environment the scratch must not adopt or kill
    monkeypatch.setenv("TMUX_TMPDIR", str(person))
    psock = _socket_dir(person / f"tmux-{os.getuid()}" / "default")
    subprocess.run(["tmux", "-S", psock, "-f", "/dev/null", "new-session", "-d", "-s",
                    "glyph-personproj", "sleep 300"], env=penv, check=True)
    sc = Scratch(_spec(tmp_path))
    try:
        await sc.boot(timeout=60)
        senv = sc.env()
        sock = _socket_dir(sc.tmux_socket)
        subprocess.run(["tmux", "-S", sock, "-f", "/dev/null", "new-session", "-d", "-s",
                        "glyph-dev", "sleep 301"], env=senv, check=True)
        pane = int(subprocess.run(["tmux", "-S", sock, "list-panes", "-t", "glyph-dev", "-F",
                                   "#{pane_pid}"], env=senv, capture_output=True,
                                  text=True).stdout.split()[0])
        con = sqlite3.connect(sc.db_path)
        try:
            adopted = con.execute("SELECT count(*) FROM process WHERE command LIKE '%personproj%'"
                                  ).fetchone()[0]
        finally:
            con.close()
        assert adopted == 0, "the scratch saw the person's tmux sessions"
    finally:
        await sc.stop()
    try:
        assert await _until(lambda: _pid_gone(pane), 10), "the dev process survived stop"
        r = subprocess.run(["tmux", "-S", str(sc.tmux_socket), "ls"], capture_output=True, text=True)
        assert r.returncode != 0, "the scratch's tmux server survived stop"
        mine = subprocess.run(["tmux", "-S", str(person / f"tmux-{os.getuid()}" / "default"), "ls"],
                              capture_output=True, text=True)
        assert "glyph-personproj" in mine.stdout, "the person's tmux was touched"
    finally:
        psock = person / f"tmux-{os.getuid()}" / "default"
        if psock.exists():
            subprocess.run(["tmux", "-S", str(psock), "kill-server"], capture_output=True)
        shutil.rmtree(person, ignore_errors=True)


def test_tmux_is_only_ever_told_the_scratchs_own_socket(tmp_path, monkeypatch):
    """With TMUX_TMPDIR pointing at a directory that no longer exists, tmux silently falls back to
    /tmp/tmux-<uid>/default — the person's own server. A second `stop`, or a stop after the
    scratch's cleaner removed its socket directory, would then have run `kill-server` there.
    Every tmux call names the scratch's socket explicitly, and none is made once it is gone."""
    import subprocess
    from glyph.bench import scratch as scratch_mod
    calls = []
    real = subprocess.run

    def spy(argv, *a, **k):
        if argv and argv[0] == "tmux":
            calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 1, "", "")
        return real(argv, *a, **k)
    monkeypatch.setattr(scratch_mod.subprocess, "run", spy)
    sc = Scratch(_spec(tmp_path))
    sc.prepare_dirs()
    sc.tmux_socket.parent.mkdir(parents=True, exist_ok=True)
    sc.tmux_socket.touch()
    sc.kill_tmux()
    assert calls == [["tmux", "-S", str(sc.tmux_socket), "kill-server"]]
    calls.clear()
    sc.tmux_socket.unlink()
    sc.kill_tmux()
    sc.kill_tmux_dir()
    sc.kill_tmux()
    assert calls == [], "no tmux call once the scratch's socket is gone"
    assert "-S" in scratch_mod.CLEANER and "kill-server" in scratch_mod.CLEANER
    assert 'subprocess.run(["tmux", "kill-server"]' not in scratch_mod.CLEANER


def test_an_allowed_scratch_finds_the_runners_docker_plugins_and_no_credential(tmp_path, monkeypatch):
    """The scratch's HOME is its own, so the docker CLI would not find `compose` or `buildx` (they
    are plugins under the runner's ~/.docker). The scratch's docker config names the plugin
    directories and nothing else: no auths, no credential store."""
    home = tmp_path / "person"
    plugins = home / ".docker" / "cli-plugins"
    plugins.mkdir(parents=True)
    (plugins / "docker-compose").write_text("#!/bin/sh\necho compose\n")
    (home / ".docker" / "config.json").write_text(json.dumps(
        {"auths": {"registry.example": {"auth": SENTINEL}}, "credsStore": "osxkeychain"}))
    monkeypatch.setenv("HOME", str(home))
    sc = Scratch(ScratchSpec(code=WORKTREE, python=Path(sys.executable), port=free_port(),
                             root=tmp_path / "scratch", allow_docker=True))
    sc.prepare_dirs()
    text = (sc.user_home / ".docker" / "config.json").read_text()
    assert str(plugins) in json.loads(text)["cliPluginsExtraDirs"]
    assert SENTINEL not in text and "credsStore" not in text and "auths" not in text


def test_a_scratch_without_docker_gets_no_docker_config(tmp_path):
    sc = Scratch(_spec(tmp_path))
    sc.prepare_dirs()
    assert not (sc.user_home / ".docker").exists()


def test_docker_compose_runs_inside_an_allowed_scratch(tmp_path):
    import shutil, subprocess
    if not shutil.which("docker"):
        pytest.skip("no docker on this machine")
    if subprocess.run(["docker", "compose", "version"], capture_output=True).returncode != 0:
        pytest.skip("the runner itself has no docker compose")
    sc = Scratch(ScratchSpec(code=WORKTREE, python=Path(sys.executable), port=free_port(),
                             root=tmp_path / "scratch", allow_docker=True))
    sc.prepare_dirs()
    r = subprocess.run(["docker", "compose", "version"], env=sc.env(), capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr


def test_effort_calibration_is_written_into_the_scratch_home_only_while_stopped(tmp_path):
    sc = Scratch(_spec(tmp_path))
    data = {"http://router:8080/v1|m": {"wire": {"low": "low"}}}
    sc.seed_effort_calibration(data)
    assert json.loads((sc.home / "effort_calibration.json").read_text()) == data

    class Alive:
        returncode = None
    sc.proc = Alive()
    with pytest.raises(ScratchError):
        sc.seed_effort_calibration(data)


def test_no_calibration_writes_no_file(tmp_path):
    sc = Scratch(_spec(tmp_path))
    sc.seed_effort_calibration({})
    assert not (sc.home / "effort_calibration.json").exists()


async def test_prepare_seeds_the_calibration_before_the_server_that_reads_it_boots(tmp_path, monkeypatch):
    sc = Scratch(_spec(tmp_path))
    seen = []

    async def boot(timeout=90):
        seen.append((sc.home / "effort_calibration.json").exists())

    async def stop(timeout=30):
        pass
    monkeypatch.setattr(sc, "boot", boot)
    monkeypatch.setattr(sc, "stop", stop)
    monkeypatch.setattr(sc, "seed_settings", lambda rows: None)
    await sc.prepare({"llm_model": "m"}, effort_calibration={"http://r/v1|m": {"wire": {"low": ""}}})
    assert seen == [False, True]
