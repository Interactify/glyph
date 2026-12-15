import asyncio
import time

import pytest

from glyph.agent.research import deep_research, _trim_findings, _run_with_inactivity_watchdog
from glyph.agent.llm import AssistantTurn
from glyph.knowledge.store import KnowledgeStore


async def test_watchdog_returns_result_when_task_finishes():
    async def quick():
        return "done"
    out = await _run_with_inactivity_watchdog(lambda: quick(), lambda: time.monotonic(), 0.5, poll=0.01)
    assert out == "done"


async def test_watchdog_does_not_cancel_a_task_that_keeps_making_progress():
    # Runs far longer than the inactivity window, but reports progress throughout → never cancelled.
    act = {"t": time.monotonic()}
    async def working():
        for _ in range(6):
            await asyncio.sleep(0.05)
            act["t"] = time.monotonic()   # progress signal
        return "finished"
    out = await _run_with_inactivity_watchdog(lambda: working(), lambda: act["t"], 0.12, poll=0.02)
    assert out == "finished"


async def test_watchdog_cancels_a_stalled_task():
    act = {"t": time.monotonic()}
    async def stalled():
        await asyncio.sleep(5)            # never reports progress
        return "should not happen"
    with pytest.raises(asyncio.TimeoutError):
        await _run_with_inactivity_watchdog(lambda: stalled(), lambda: act["t"], 0.1, poll=0.02)


async def test_deep_research_skips_a_stalled_subquestion_but_completes(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    llm = ScriptLLM([
        "d1\nd2\nd3",                                 # _decompose
        "## Resumé\nx\n## Kilder\n- http://a",         # _synthesize
        "",                                            # _gaps -> none -> stop
    ])
    async def researcher(subq):
        await asyncio.sleep(5)                          # stalls with no activity
        return "never"
    out, emit = _events()
    report = await deep_research("emne", "hurtig", llm=llm, registry_factory=lambda: None,
                                 store=store, emit=emit, researcher=researcher, subq_inactivity=0.1)
    # the stalled sub-questions are skipped, but the run still finishes and reports
    assert "## Kilder" in report
    assert any(getattr(e, "type", None) == "notice" and "silent" in e.message for e in out)


class ScriptLLM:
    def __init__(self, contents):
        self.contents = list(contents)
        self.i = 0
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        c = self.contents[self.i]; self.i += 1
        return AssistantTurn(content=c, tool_calls=[])


def _events():
    out = []
    return out, out.append


async def test_deep_research_happy_path_grundig(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    llm = ScriptLLM([
        "q1\nq2\nq3\nq4\nq5",                          # _decompose
        "## Resumé\nalt godt\n## Kilder\n- http://a",   # _synthesize (round 1)
        "",                                             # _gaps -> none -> stop
    ])
    calls = []
    async def researcher(subq):
        calls.append(subq)
        return f"fund for {subq} (http://a)"
    out, emit = _events()
    report = await deep_research("emne", "grundig", llm=llm, registry_factory=lambda: None,
                                 store=store, emit=emit, asker=None, researcher=researcher)
    assert "## Kilder" in report
    assert len(calls) == 5
    saved = list((store.project_dir / "research").glob("*.md"))
    assert saved and "## Kilder" in saved[0].read_text(encoding="utf-8")
    assert any(getattr(e, "type", None) == "assistant_message_complete" for e in out)


async def test_scope_questions_are_asked_when_asker_present(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    # round 1 asks one question, round 2 returns empty (scope now clear) → stop asking
    llm = ScriptLLM(["scope q?", "", "d1\nd2\nd3", "## Resumé\nx\n## Kilder\n- http://a", ""])
    asked = []
    async def asker(q):
        asked.append(q); return "afgrænset svar"
    async def researcher(subq):
        return "fund (http://a)"
    out, emit = _events()
    await deep_research("emne", "hurtig", llm=llm, registry_factory=lambda: None,
                        store=store, emit=emit, asker=asker, researcher=researcher)
    assert asked == ["scope q?"]


async def test_scope_keeps_asking_across_rounds_until_clear(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    # round 1 → two questions, round 2 → a follow-up, round 3 → empty (done)
    llm = ScriptLLM([
        "hvem er målgruppen?\nhvilken vinkel?",   # scope round 1
        "hvilket budget?",                          # scope round 2 (adaptive follow-up)
        "",                                         # scope round 3 → clear → stop
        "d1\nd2\nd3",                               # decompose
        "## Resumé\nx\n## Kilder\n- http://a",      # synth
        "",                                         # gaps → none
    ])
    asked = []
    async def asker(q):
        asked.append(q); return "et svar"
    async def researcher(subq):
        return "fund (http://a)"
    out, emit = _events()
    await deep_research("emne", "hurtig", llm=llm, registry_factory=lambda: None,
                        store=store, emit=emit, asker=asker, researcher=researcher)
    assert asked == ["hvem er målgruppen?", "hvilken vinkel?", "hvilket budget?"]


async def test_gap_iteration_runs_a_second_round(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    llm = ScriptLLM([
        "q1\nq2",                                # decompose
        "## Resumé r1\n## Kilder\n- http://a",    # synth round 1
        "follow-up q",                           # gaps -> 1 new -> round 2
        "## Resumé r2\n## Kilder\n- http://a",    # synth round 2 (cap reached)
    ])
    seen = []
    async def researcher(subq):
        seen.append(subq); return "fund (http://a)"
    out, emit = _events()
    report = await deep_research("emne", "grundig", llm=llm, registry_factory=lambda: None,
                                 store=store, emit=emit, researcher=researcher)
    assert seen == ["q1", "q2", "follow-up q"]
    assert "r2" in report


async def test_synthesis_context_usage_is_phase_labeled(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    llm = ScriptLLM(["q1\nq2\nq3", "## Resumé\nok\n## Kilder\n- http://a", ""])
    async def researcher(subq):
        return "fund (http://a)"
    out, emit = _events()
    await deep_research("emne", "hurtig", llm=llm, registry_factory=lambda: None,
                        store=store, emit=emit, researcher=researcher, context_limit=4096)
    cu = [e for e in out if getattr(e, "type", None) == "context_usage"]
    assert any(getattr(e, "label", "") == "Syntese" for e in cu)  # the bar can name the phase


async def test_orchestration_calls_emit_token_usage(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))

    class UsageLLM:  # reports token usage like a real server
        def __init__(self, contents):
            self.contents = list(contents); self.i = 0
        async def complete(self, messages, tools, **kw):
            c = self.contents[self.i]; self.i += 1
            return AssistantTurn(content=c, tool_calls=[], usage={"prompt": 10, "completion": 5})

    llm = UsageLLM(["q1\nq2\nq3", "## Resumé\nok\n## Kilder\n- http://a", ""])
    async def researcher(subq):
        return "fund (http://a)"
    out, emit = _events()
    await deep_research("emne", "hurtig", llm=llm, registry_factory=lambda: None,
                        store=store, emit=emit, researcher=researcher)
    tu = [e for e in out if getattr(e, "type", None) == "token_usage"]
    # decompose + synthesis both count toward the always-growing meter (researcher is stubbed)
    assert len(tu) >= 2 and all(e.prompt == 10 and e.completion == 5 for e in tu)


def test_trim_findings_caps_to_context_budget():
    findings = ["x" * 5000, "y" * 5000, "z" * 5000]
    out = _trim_findings(findings, limit=1000)          # budget ≈ 1000*4*0.55 = 2200 chars
    joined = "".join(out)
    assert len(joined) <= 2300                           # capped well under the 15000 raw chars
    assert "…(truncated)" in joined                       # the boundary finding was truncated


async def test_synthesis_emits_context_usage_and_records_report(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    llm = ScriptLLM(["q1\nq2\nq3", "## Resumé\nok\n## Kilder\n- http://a", ""])
    async def researcher(subq):
        return "fund (http://a)"
    recorded = []
    out, emit = _events()
    report = await deep_research("emne", "hurtig", llm=llm, registry_factory=lambda: None,
                                 store=store, emit=emit, researcher=researcher,
                                 record=lambda t: recorded.append(t) or _noop(), context_limit=4096)
    # the heavy synthesis step is now measured → the status bar can actually move
    cu = [e for e in out if getattr(e, "type", None) == "context_usage"]
    assert cu and cu[-1].used > 0 and cu[-1].limit == 4096
    # the report was persisted incrementally (survives a later crash)
    assert recorded and recorded[-1] == report


async def _noop():
    return None


async def test_synthesis_timeout_falls_back_to_raw_findings(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))

    class HangSynthLLM:  # decompose returns; synthesis stalls (raises TimeoutError)
        def __init__(self):
            self.calls = 0
        async def complete(self, messages, tools, **kw):
            self.calls += 1
            if self.calls == 1:
                return AssistantTurn(content="q1\nq2\nq3", tool_calls=[])
            raise asyncio.TimeoutError()

    async def researcher(subq):
        return f"konkret fund for {subq}"
    recorded = []
    out, emit = _events()
    report = await deep_research("emne", "hurtig", llm=HangSynthLLM(), registry_factory=lambda: None,
                                 store=store, emit=emit, researcher=researcher,
                                 record=lambda t: recorded.append(t) or _noop())
    # instead of hanging forever, it falls back to the raw findings and still returns a report
    assert "Raw findings" in report and "konkret fund for q1" in report
    assert any(getattr(e, "type", None) == "notice" and "too long" in e.message for e in out)
    assert recorded and recorded[-1] == report   # the fallback was persisted too


async def test_context_block_reaches_the_researcher(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    llm = ScriptLLM(["d1\nd2\nd3", "## Resumé\nx\n## Kilder\n- http://a", ""])
    seen = {}
    async def researcher(subq):
        seen["subq"] = subq
        return "fund (http://a)"
    out, emit = _events()
    await deep_research("emne", "hurtig", llm=llm, registry_factory=lambda: None, store=store,
                        emit=emit, researcher=researcher,
                        context_block="PROJEKT-BRIEF\n\nMina Barbershop, Holte.")
    # the researcher's task carries the project context block
    assert "Mina Barbershop" in seen["subq"]


async def test_scope_timeout_proceeds_without_clarification(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))

    class HangScopeLLM:  # the scope-question generation stalls; the rest of the run proceeds
        def __init__(self):
            self.calls = 0
        async def complete(self, messages, tools, **kw):
            self.calls += 1
            if self.calls == 1:
                raise asyncio.TimeoutError()   # the first orchestration call (scope questions)
            seq = ["d1\nd2\nd3", "## Resumé\nx\n## Kilder\n- http://a", ""]  # decompose, synth, gaps
            idx = self.calls - 2
            return AssistantTurn(content=seq[idx] if idx < len(seq) else "", tool_calls=[])

    asked = []
    async def asker(q):
        asked.append(q); return "svar"
    async def researcher(subq):
        return "fund (http://a)"
    out, emit = _events()
    report = await deep_research("emne", "hurtig", llm=HangScopeLLM(), registry_factory=lambda: None,
                                 store=store, emit=emit, asker=asker, researcher=researcher)
    # the run does NOT crash on a stalled scope call: it skips clarification and still reports
    assert "## Kilder" in report
    assert asked == []   # no question reached the user — none could be generated
    assert any(getattr(e, "type", None) == "notice" and "too long" in e.message for e in out)


class _ProtocolLLM:
    """Answers a researcher's protocol prompt as a sub-agent would, and everything else as the
    planner/synthesiser — so the REAL `researcher` runs and really builds a registry."""

    def __init__(self):
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls += 1
        text = " ".join(m.get("content", "") for m in messages
                        if isinstance(m.get("content"), str))
        if "Follow this protocol EXACTLY" in text:
            return AssistantTurn(content="Finding: x — http://a", tool_calls=[])
        if self.calls == 1:
            return AssistantTurn(content="d1\nd2\nd3", tool_calls=[])
        return AssistantTurn(content="## Resumé\nx\n## Kilder\n- http://a", tool_calls=[])


async def test_deep_research_releases_each_sub_agents_registry(tmp_path):
    """A registry owns a browser, so a research sub-agent must release its own as it ends.

    `deep_research` builds one registry per sub-question (`registry_factory()` inside `researcher`)
    and never let go of any of them, so every sub-agent that browsed held a headful Chromium until
    the whole run ended. Same defect as the verifier's, one module over — see
    `test_a_verification_closes_its_own_browser_when_it_ends`.

    Every other test in this file passes its own `researcher=` stub, so the real one — the only
    code that builds these registries — was never exercised by any of them. That is what hid it."""
    from glyph.tools.base import ToolRegistry
    from glyph.tools.browser import BrowserTool

    built, released = [], []

    def factory():
        reg = ToolRegistry([BrowserTool()])
        built.append(reg)
        return reg

    async def release(reg):
        released.append(reg)

    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    out, emit = _events()
    await deep_research("emne", "hurtig", llm=_ProtocolLLM(), registry_factory=factory,
                        store=store, emit=emit, release=release)

    assert built, "the real researcher never ran — this test would prove nothing"
    assert released == built, (
        f"built {len(built)} registries, released {len(released)} — each unreleased one holds a browser"
    )
