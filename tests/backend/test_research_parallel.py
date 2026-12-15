"""Deep-research sub-questions run concurrently, bounded by the researcher model's server.

Within one round every sub-question used to run one after another, so a server started with
several parallel slots (vLLM's MAX_NUM_SEQS) stood mostly idle through the longest phase of a deep
research. These tests hold the rules the concurrent version must keep:

* at most `parallel` researchers at once (the server of the researcher llm; unknown → 1);
* findings reach synthesis — and the incrementally persisted report — in SUB-QUESTION order, not in
  the order the researchers happened to finish;
* the inactivity watchdog is per sub-question: one researcher's progress never keeps a silent one
  alive, and only the silent one is skipped;
* a failure in one branch is that branch's finding, not the run's crash;
* stop cancels the researchers that are running and starts no more.
"""
import asyncio
import re
import time

from glyph.agent import research
from glyph.agent.llm import AssistantTurn
from glyph.agent.research import deep_research
from glyph.knowledge.store import KnowledgeStore
from glyph.model_servers import ModelServer

REPORT = "## Summary\nok\n## Sources\n- http://a"


class FakeLLM:
    """Plays the orchestration calls (decompose, synthesise, gaps) in order and remembers every
    prompt, so a test can read what synthesis was given."""

    def __init__(self, contents, parallel=None):
        self.contents = list(contents)
        self.prompts: list[str] = []
        if parallel is not None:
            self.server = ModelServer("test-parallel", "Test", "http://test-parallel.invalid",
                                      "", parallel)

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        self.prompts.append("\n".join(str(m.get("content", "")) for m in messages))
        c = self.contents.pop(0) if self.contents else ""
        return AssistantTurn(content=c, tool_calls=[])


def _store(tmp_path):
    return KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))


def _events():
    out = []
    return out, out.append


def _subq(task: str) -> str:
    """The sub-question a researcher was handed (the task may carry a context block first)."""
    return task.strip().splitlines()[-1]


async def test_four_subquestions_on_a_two_slot_server_run_two_at_a_time(tmp_path):
    llm = FakeLLM(["a\nb\nc\nd", REPORT, ""], parallel=2)
    running, peak, started = {"n": 0}, {"n": 0}, []

    async def researcher(task):
        started.append(_subq(task))
        running["n"] += 1
        peak["n"] = max(peak["n"], running["n"])
        try:
            await asyncio.sleep(0.05)
        finally:
            running["n"] -= 1
        return f"found {_subq(task)}"

    out, emit = _events()
    report = await deep_research("topic", "grundig", llm=llm, registry_factory=lambda: None,
                                 store=_store(tmp_path), emit=emit, researcher=researcher)
    assert report == REPORT
    assert sorted(started) == ["a", "b", "c", "d"]      # all four ran
    assert peak["n"] == 2                                # ...never more than the server's two slots


async def test_a_client_with_no_known_server_runs_one_at_a_time(tmp_path):
    llm = FakeLLM(["a\nb\nc", REPORT, ""])               # no `server` attribute at all
    running, peak = {"n": 0}, {"n": 0}

    async def researcher(task):
        running["n"] += 1
        peak["n"] = max(peak["n"], running["n"])
        await asyncio.sleep(0.02)
        running["n"] -= 1
        return "x"

    out, emit = _events()
    await deep_research("topic", "hurtig", llm=llm, registry_factory=lambda: None,
                        store=_store(tmp_path), emit=emit, researcher=researcher)
    assert peak["n"] == 1


async def test_findings_are_combined_in_subquestion_order_whatever_order_they_finish(tmp_path):
    llm = FakeLLM(["a\nb\nc\nd", REPORT, ""], parallel=4)
    delay = {"a": 0.20, "b": 0.15, "c": 0.10, "d": 0.01}  # d finishes first, a last
    finished = []

    async def researcher(task):
        q = _subq(task)
        await asyncio.sleep(delay[q])
        finished.append(q)
        return f"finding-{q}"

    recorded: list[str] = []

    async def record(text):
        recorded.append(text)

    out, emit = _events()
    report = await deep_research("topic", "grundig", llm=llm, registry_factory=lambda: None,
                                 store=_store(tmp_path), emit=emit, researcher=researcher,
                                 record=record)
    assert finished == ["d", "c", "b", "a"]              # the precondition: out of order
    synth = llm.prompts[1]
    pos = [synth.index(f"finding-{q}") for q in "abcd"]
    assert pos == sorted(pos), "synthesis must see the findings in sub-question order"

    # The report is persisted as each sub-question finishes, each write in sub-question order, and
    # the synthesised report is the last word.
    assert recorded[-1] == report
    progress = recorded[:-1]
    assert len(progress) == 4
    assert "finding-d" in progress[0] and "finding-a" not in progress[0]
    for text in progress:
        seen = [q for q in "abcd" if f"finding-{q}" in text]
        idx = [text.index(f"finding-{q}") for q in seen]
        assert idx == sorted(idx), f"progress write out of order: {text!r}"
    assert all(f"finding-{q}" in progress[-1] for q in "abcd")


async def test_only_the_silent_subquestion_is_skipped(tmp_path):
    """The watchdog's clock is per sub-question: `a` reports progress throughout and runs far
    longer than the inactivity window, `b` goes silent. With one shared clock `a`'s progress would
    keep `b` alive; per sub-question, only `b` is cut off."""
    llm = FakeLLM(["a\nb\nc", REPORT, ""], parallel=3)

    async def researcher(task):
        q = _subq(task)
        if q == "a":
            for _ in range(10):                       # 0.5s of steady progress
                await asyncio.sleep(0.05)
                research.note_activity()
            return "finding-a"
        if q == "b":
            await asyncio.sleep(30)                   # silent
            return "never"
        return "finding-c"

    out, emit = _events()
    t0 = time.monotonic()
    await deep_research("topic", "hurtig", llm=llm, registry_factory=lambda: None,
                        store=_store(tmp_path), emit=emit, researcher=researcher,
                        subq_inactivity=0.2)
    assert time.monotonic() - t0 < 5
    synth = llm.prompts[1]
    assert "finding-a" in synth and "finding-c" in synth
    assert "### b\n_(no findings — sub-question stalled)_" in synth
    silent = [e.message for e in out if getattr(e, "type", None) == "notice" and "went completely silent" in e.message]
    assert len(silent) == 1 and silent[0].endswith(": b")


async def test_a_failing_branch_is_its_own_finding_not_the_runs_crash(tmp_path, caplog):
    llm = FakeLLM(["a\nb\nc", REPORT, ""], parallel=3)

    async def researcher(task):
        q = _subq(task)
        if q == "b":
            raise RuntimeError("boom")
        return f"finding-{q}"

    out, emit = _events()
    report = await deep_research("topic", "hurtig", llm=llm, registry_factory=lambda: None,
                                 store=_store(tmp_path), emit=emit, researcher=researcher)
    assert report == REPORT
    synth = llm.prompts[1]
    assert "finding-a" in synth and "finding-c" in synth
    assert "### b\n_(no findings — sub-question failed: boom)_" in synth
    # the traceback still reaches the server log — a real bug must not become only a notice
    failed = [r for r in caplog.records if "sub-question" in r.getMessage() and r.exc_info]
    assert failed and "boom" in str(failed[0].exc_info[1])


async def test_stop_cancels_the_running_researchers_and_starts_no_more(tmp_path):
    llm = FakeLLM(["a\nb\nc\nd", REPORT, ""], parallel=2)
    stop = {"now": False}
    started, cancelled = [], []

    async def researcher(task):
        q = _subq(task)
        started.append(q)
        if len(started) == 2:
            stop["now"] = True                        # the person presses stop mid-round
        try:
            for _ in range(600):                      # would run 30s, reporting progress
                await asyncio.sleep(0.05)
                research.note_activity()
        except asyncio.CancelledError:
            cancelled.append(q)
            raise
        return "never"

    out, emit = _events()
    t0 = time.monotonic()
    report = await deep_research("topic", "grundig", llm=llm, registry_factory=lambda: None,
                                 store=_store(tmp_path), emit=emit, researcher=researcher,
                                 should_stop=lambda: stop["now"])
    assert time.monotonic() - t0 < 5, "stop must reach the running branches"
    assert sorted(started) == ["a", "b"]              # c and d never started
    assert sorted(cancelled) == ["a", "b"]            # both running ones were cancelled
    assert report == REPORT                           # the run still ends with a report


async def test_the_phase_label_counts_running_and_done(tmp_path):
    """The real researcher stamps the phase onto every sub-agent's context reading; with several
    running at once it reads `Research k running · d/n done`, never a single `i/n`."""

    class ProtocolLLM(FakeLLM):
        async def complete(self, messages, tools, **kw):
            text = " ".join(m.get("content", "") for m in messages
                            if isinstance(m.get("content"), str))
            if "Follow this protocol EXACTLY" in text:
                await asyncio.sleep(0.02)
                return AssistantTurn(content="Finding: x — http://a", tool_calls=[])
            return await super().complete(messages, tools, **kw)

    llm = ProtocolLLM(["a\nb\nc", REPORT, ""], parallel=2)
    from glyph.tools.base import ToolRegistry
    out, emit = _events()
    await deep_research("topic", "hurtig", llm=llm, registry_factory=lambda: ToolRegistry([]),
                        store=_store(tmp_path), emit=emit)
    labels = [e.label for e in out if getattr(e, "type", None) == "context_usage"
              and (e.label or "").startswith("Research")]
    assert labels, "no sub-agent context reading carried a phase label"
    for label in labels:
        m = re.fullmatch(r"Research (\d) running · (\d)/3 done", label)
        assert m, label
        assert 1 <= int(m.group(1)) <= 2
