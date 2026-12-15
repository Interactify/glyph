"""A benchmark can name the effort its task runs at, a `setup` command that builds the state the
question is about before it is asked, and an `after` command that scores and cleans up once the
run is over — on every path, so a timed-out or failed run is still scored and its containers still
removed."""
import os
from pathlib import Path

import httpx
import pytest

from glyph.bench import run as runmod
from glyph.bench.definition import DefinitionError, load
from tests.backend.test_bench_run import FakeScratch, _bench, _posts, _run, _world


class EnvScratch(FakeScratch):
    """A fake scratch with the env a real one gives its child."""

    def env(self):
        return {"PATH": os.environ.get("PATH", ""), "COMPOSE_PROJECT_NAME": "glyph-bench-fake"}


def _hooked_world(tmp_path, steps, **bench_kw):
    w = _world(tmp_path, steps, bench=_bench(tmp_path, **bench_kw))
    made = w["scratches"]

    def factory(spec):
        s = EnvScratch(spec)
        made.append(s)
        return s
    w["setup"].scratch_factory = factory
    return w


DONE = [{"status": "done", "queue": False, "messages": [("assistant", "the answer")]}]


async def test_effort_is_sent_with_the_task(tmp_path):
    w = _hooked_world(tmp_path, DONE, effort="low")
    rec = await _run(w)
    (_, body), = _posts(w["fake"], f"/api/sessions/{w['fake'].sid}/tasks")
    assert body["reasoning_effort"] == "low"
    assert rec.effort == "low"


async def test_no_effort_leaves_the_task_without_one(tmp_path):
    w = _hooked_world(tmp_path, DONE)
    await _run(w)
    (_, body), = _posts(w["fake"], f"/api/sessions/{w['fake'].sid}/tasks")
    assert "reasoning_effort" not in body


def _toml(tmp_path, extra: str) -> Path:
    p = tmp_path / "b.toml"
    p.write_text('id = "b"\ntitle = "t"\nsource = "repo"\nprompt = "p"\nclarify_answer = "c"\n'
                 + extra)
    return p


def test_unknown_effort_is_refused(tmp_path):
    with pytest.raises(DefinitionError, match="effort"):
        load(_toml(tmp_path, 'effort = "turbo"\n'))


def test_effort_setup_and_after_are_read_from_the_definition(tmp_path):
    b = load(_toml(tmp_path, 'effort = "low"\nsetup = "./s.sh"\nafter = "./a.sh"\n'))
    assert (b.effort, b.setup, b.after) == ("low", "./s.sh", "./a.sh")


async def test_setup_runs_in_the_work_root_before_the_prompt(tmp_path):
    seen = {}
    w = _hooked_world(tmp_path, DONE, setup='pwd -P > setup.txt; echo "$BENCH_RUN_ID" >> setup.txt')
    fake = w["fake"]
    original = fake.handler

    def handler(request):
        if request.url.path.endswith("/tasks"):
            work = Path(w["out"]) / "work"
            seen["files"] = [p.read_text() for p in work.glob("*/setup.txt")]
        return original(request)
    w["http"]._transport = httpx.MockTransport(handler)
    rec = await _run(w)
    assert len(seen["files"]) == 1, "setup ran before the task was posted"
    lines = seen["files"][0].splitlines()
    assert lines == [os.path.realpath(rec.work_root), rec.run_id]
    assert rec.setup_result["exit"] == 0


async def test_failed_setup_skips_the_prompt_and_after_still_runs(tmp_path):
    w = _hooked_world(tmp_path, DONE, setup="echo broken; exit 3", after="echo scored")
    rec = await _run(w)
    assert _posts(w["fake"], f"/api/sessions/{w['fake'].sid}/tasks") == []
    assert rec.status == "setup_failed"
    assert rec.setup_result["exit"] == 3 and "broken" in rec.setup_result["tail"]
    assert rec.after_result["exit"] == 0 and "scored" in rec.after_result["tail"]
    assert w["scratches"][-1].stopped == 1


async def test_after_runs_when_the_run_times_out(tmp_path):
    w = _hooked_world(tmp_path, [{"status": "running"}], max_minutes=1,
                      after='echo "after $COMPOSE_PROJECT_NAME"')
    rec = await _run(w)
    assert rec.timed_out is True
    assert rec.after_result["tail"].strip() == "after glyph-bench-fake"


async def test_after_runs_once_the_scratch_is_stopped(tmp_path):
    w = _hooked_world(tmp_path, DONE, after="echo done")
    order = []
    w["scratches"].clear()

    def factory(spec):
        s = EnvScratch(spec, on_stop=lambda _s: order.append("stop"))
        w["scratches"].append(s)
        return s
    w["setup"].scratch_factory = factory
    real = runmod.run_hook

    def spy(command, cwd, env, timeout_s=900):
        order.append(command)
        return real(command, cwd, env, timeout_s)
    runmod.run_hook = spy
    try:
        await _run(w)
    finally:
        runmod.run_hook = real
    assert order == ["stop", "echo done"]


def test_hook_output_tail_is_capped(tmp_path):
    got = runmod.run_hook("printf 'x%.0s' $(seq 1 10000); printf END", tmp_path,
                          {"PATH": os.environ.get("PATH", "")})
    assert got["exit"] == 0
    assert len(got["tail"]) == 4000 and got["tail"].endswith("END")


def test_a_hook_that_hangs_is_stopped_and_says_so(tmp_path):
    got = runmod.run_hook("echo started; sleep 30", tmp_path, {"PATH": os.environ.get("PATH", "")},
                          timeout_s=1)
    assert got["exit"] == -1 and "started" in got["tail"]


async def test_the_record_names_the_compose_project_when_docker_is_allowed(tmp_path):
    w = _hooked_world(tmp_path, DONE)
    w["setup"].allow_docker = True
    rec = await _run(w)
    assert rec.compose_project == "glyph-bench-fake"


def test_a_hook_that_leaves_a_background_child_returns_its_own_exit_and_the_child_is_reaped(tmp_path):
    import time
    marker = tmp_path / "child-alive"
    t0 = time.monotonic()
    got = runmod.run_hook(f"(sleep 30; touch {marker}) & echo started; exit 0", tmp_path,
                          {"PATH": os.environ.get("PATH", "")}, timeout_s=10)
    assert got["exit"] == 0 and "started" in got["tail"]
    assert time.monotonic() - t0 < 5, "waited for the child, not the shell"
    r = __import__("subprocess").run(["pgrep", "-f", f"touch {marker}"], capture_output=True)
    assert r.returncode != 0, "the hook's background child outlived it"


RUNNER_ONLY = ("GLYPH_API_KEYS", "GLYPH_BENCH_CODE", "GLYPH_BENCH_PARENT", "GLYPH_BENCH_DEADLINE",
               "PYTHONPATH")


class LeakyEnvScratch(EnvScratch):
    def env(self):
        return {**super().env(), **{k: f"runner-only-{k}" for k in RUNNER_ONLY}}


async def test_hooks_never_see_the_variables_the_scratch_strips_from_itself(tmp_path):
    w = _hooked_world(tmp_path, DONE, setup="env > ../setup-env.txt", after="env > ../after-env.txt")
    w["scratches"].clear()

    def factory(spec):
        s = LeakyEnvScratch(spec)
        w["scratches"].append(s)
        return s
    w["setup"].scratch_factory = factory
    rec = await _run(w)
    for name in ("setup-env.txt", "after-env.txt"):
        text = (Path(rec.work_root).parent / name).read_text()
        assert "runner-only-" not in text, name
        assert "COMPOSE_PROJECT_NAME=glyph-bench-fake" in text


async def test_an_after_that_cannot_run_is_recorded_and_the_run_kept(tmp_path, monkeypatch):
    w = _hooked_world(tmp_path, DONE, after="echo never")

    def boom(*a, **k):
        raise FileNotFoundError("work root is gone")
    monkeypatch.setattr(runmod, "run_hook", boom)
    rec = await _run(w)
    assert rec.status == "done" and rec.answer == "the answer"
    assert rec.after_result["exit"] is None and "work root is gone" in rec.after_result["error"]
