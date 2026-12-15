"""ensure_searxng(): best-effort, idempotent autostart of the SearXNG container."""
from glyph import config
from glyph.searxng import ensure_searxng


class FakeRunner:
    """Records docker commands and replays scripted (returncode, output) per command prefix."""
    def __init__(self, results):
        self.results = results          # dict: first-two-args tuple -> (rc, out)
        self.calls = []

    async def __call__(self, args):
        self.calls.append(args)
        key = tuple(args[:2])
        return self.results.get(key, (0, ""))


async def test_disabled_makes_no_docker_calls(monkeypatch):
    monkeypatch.setattr(config, "SEARXNG_AUTOSTART", False)
    run = FakeRunner({})
    assert await ensure_searxng(run=run) == "disabled"
    assert run.calls == []


async def test_docker_down_skips_start_and_run(monkeypatch):
    monkeypatch.setattr(config, "SEARXNG_AUTOSTART", True)
    run = FakeRunner({("docker", "info"): (1, "Cannot connect to the Docker daemon")})
    assert await ensure_searxng(run=run) == "docker-down"
    assert [c[:2] for c in run.calls] == [["docker", "info"]]  # no start/run attempted


async def test_existing_container_is_started_not_recreated(monkeypatch):
    monkeypatch.setattr(config, "SEARXNG_AUTOSTART", True)
    run = FakeRunner({("docker", "info"): (0, ""), ("docker", "start"): (0, "glyph-searxng")})
    assert await ensure_searxng(run=run) == "started"
    verbs = [c[1] for c in run.calls]
    assert "start" in verbs and "run" not in verbs


async def test_missing_container_is_created_with_correct_args(monkeypatch):
    monkeypatch.setattr(config, "SEARXNG_AUTOSTART", True)
    monkeypatch.setattr(config, "SEARXNG_CONTAINER", "glyph-searxng")
    monkeypatch.setattr(config, "SEARXNG_PORT", "8888")
    monkeypatch.setattr(config, "SEARXNG_IMAGE", "searxng/searxng")
    run = FakeRunner({
        ("docker", "info"): (0, ""),
        ("docker", "start"): (1, "No such container: glyph-searxng"),
        ("docker", "run"): (0, "deadbeef"),
    })
    assert await ensure_searxng(run=run) == "created"
    run_cmd = next(c for c in run.calls if c[1] == "run")
    joined = " ".join(run_cmd)
    assert "--name glyph-searxng" in joined
    assert "8888:8080" in joined
    # Published on loopback only, like the search browser — not on every interface.
    ports = [run_cmd[i + 1] for i, a in enumerate(run_cmd) if a == "-p"]
    assert ports == ["127.0.0.1:8888:8080"]
    assert "searxng/searxng" in joined
    assert "/etc/searxng" in joined          # the config-dir volume mount
