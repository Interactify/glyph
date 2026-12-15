"""When a part will not start for a test run: ask once, remember only "leave it out"."""
import asyncio
import json

from glyph.knowledge.gaps import GapStore
from glyph.knowledge.project_facts import ProjectFacts
from glyph.tools.whole_system import WholeSystemArgs, WholeSystemTool, run_check
from glyph.whole.ask import start_deciding
from tests.backend.whole_fixtures import (PY, Commands, commit, leftover, make_repo, marker_for, smoke,
                                          system)


class Asker:
    def __init__(self, answer, delay: float = 0.0, on_ask=None):
        self.answer, self.delay, self.on_ask = answer, delay, on_ask
        self.calls = []

    async def __call__(self, question, options=None):
        self.calls.append((question, list(options or [])))
        if self.on_ask:
            self.on_ask()
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.answer(options) if callable(self.answer) else self.answer


LEAVE = lambda opts: opts[0]                                    # noqa: E731
STOP = lambda opts: opts[1]                                     # noqa: E731
RETRY = lambda opts: opts[2]                                    # noqa: E731


def _allowed(pdir):
    from glyph.whole.ask import allow_live
    allow_live(ProjectFacts(str(pdir)), "said in this test")


async def _check(tmp_path, parts, asker):
    pdir = str(tmp_path / "pdir")
    _allowed(pdir)
    return await run_check("p1", parts, project_dir=pdir, asker=asker, smoke=smoke,
                           run_command=Commands())


async def test_check_asks_once_and_remembers_leave_out(tmp_path):
    parts = system(tmp_path, stand_in=False)
    asker = Asker(LEAVE)
    res = await _check(tmp_path, parts, asker)
    assert len(asker.calls) == 1
    question, options = asker.calls[0]
    assert question == ("worker would not start for a test run: licence server not reachable. "
                        "What should I do?")
    assert options[0].endswith("(recommended)") and options[0].startswith("Leave worker out")
    assert res["ok"] is True
    assert [p["part"] for p in res["left_out"]] == ["worker"]

    res = await _check(tmp_path, parts, asker)
    assert len(asker.calls) == 1                     # remembered, not asked again
    assert "worker left out — you said on " in res["verdict"]
    by = {p["part"]: p for p in res["parts"]}
    assert by["worker"]["state"] == "left_out" and by["worker"]["services"] == []
    assert leftover(marker_for(tmp_path)) == []


async def test_a_changed_start_instruction_asks_again(tmp_path):
    parts = system(tmp_path, stand_in=False)
    asker = Asker(LEAVE)
    await _check(tmp_path, parts, asker)
    m = marker_for(tmp_path)
    commit(tmp_path / "worker", {"Procfile": f"worker: {PY} needs_licence.py --changed --marker {m}\n"})
    await _check(tmp_path, parts, asker)
    assert len(asker.calls) == 2


async def test_unattended_never_guesses(tmp_path):
    parts = system(tmp_path, stand_in=False)
    asker = Asker("")
    res = await _check(tmp_path, parts, asker)
    assert len(asker.calls) == 1
    assert "nobody could be asked" in {p["part"]: p["why"] for p in res["left_out"]}["worker"]
    facts = json.loads((tmp_path / "pdir" / "project_facts.json").read_text()) \
        if (tmp_path / "pdir" / "project_facts.json").exists() else {}
    assert "whole_system.down.worker" not in facts
    assert [g.kind for g in GapStore(tmp_path / "pdir").open()].count("part_would_not_start") == 1
    # and with no asker at all (the API route): the same, without asking anyone
    res = await _check(tmp_path, parts, None)
    assert "worker left out — nobody could be asked" in res["verdict"]


async def test_stop_ends_the_check_and_says_why(tmp_path):
    parts = system(tmp_path, stand_in=False)
    res = await _check(tmp_path, parts, Asker(STOP))
    assert res["ok"] is False
    assert res["error"].startswith("The person chose to stop at worker: Stop — I will make worker start")
    assert "whole_system.down.worker" not in ProjectFacts(str(tmp_path / "pdir"))._load()
    assert leftover(marker_for(tmp_path)) == []


async def test_a_typed_answer_reaches_the_model_verbatim(tmp_path):
    parts = system(tmp_path, stand_in=False)
    said = "the licence box is off until Monday, skip it for now"
    res = await _check(tmp_path, parts, Asker(said))
    assert res["answers"] == {"worker": said}
    assert said in res["error"]
    assert "whole_system.down.worker" not in ProjectFacts(str(tmp_path / "pdir"))._load()


async def test_nothing_runs_while_the_person_is_asked_and_retry_tries_once_more(tmp_path):
    """Minor 9: the question never holds the running system (or the project's lock) hostage — the
    run is stopped before asking and started again from scratch with the answer."""
    from glyph.whole.run import _whole_lock
    marker = marker_for(tmp_path)
    parts = system(tmp_path, stand_in=False)
    seen = {}

    def at_ask():
        seen["running"] = leftover(marker)
        seen["locked"] = _whole_lock("p1").locked()

    asker = Asker(RETRY, on_ask=at_ask)
    pdir = str(tmp_path / "pdir")
    async with start_deciding("p1", parts, project_dir=pdir, facts=ProjectFacts(pdir), asker=asker,
                              gaps=GapStore(pdir), smoke=smoke, run_command=Commands()) as (run, d):
        assert seen == {"running": [], "locked": False}
        assert d.retried == ["worker"]
        assert len(asker.calls) == 1                         # asks no more after the retry
        assert "still would not start after one more try" in d.left_out["worker"]
        assert [r.state for r in run.rows_for("api")] == ["ready"]    # the second start is live
    assert leftover(marker) == []


async def test_waiting_for_the_person_does_not_time_the_tool_out(tmp_path):
    from glyph.agent.loop import _run_bounded_by_work
    m = marker_for(tmp_path)
    parts = [("worker", str(tmp_path / "worker")), ("docs", str(tmp_path / "docs"))]
    make_repo(tmp_path / "worker", {"Procfile": f"worker: {PY} -c 'import sys; print(\"no licence\"); "
                                                f"sys.exit(1)' --marker {m}\n"})
    make_repo(tmp_path / "docs", {"README.md": "x\n"})
    tool = WholeSystemTool(project=lambda: (parts, "p1"), run_command=Commands(), smoke=smoke)
    tool.project_dir = str(tmp_path / "pdir")
    tool.asker = Asker(LEAVE, delay=3.0)
    res = await _run_bounded_by_work(tool, WholeSystemArgs(action="check"), 2.0)
    assert res["ok"] is True and [p["part"] for p in res["left_out"]] == ["worker"]
