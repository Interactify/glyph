"""Delegation returns exactly one string, and both ends have to know it."""
import inspect


def test_the_sub_agent_is_told_its_last_message_is_the_return_value():
    """One that signs off with 'I've looked into it, everything seems fine' hands the orchestrator
    that sentence and loses the substance from an earlier message — delegation appears to work and
    returns nothing."""
    from glyph.agent.engine import DELEGATION_RESULT_NOTE, Engine
    assert "final message" in DELEGATION_RESULT_NOTE.lower()
    src = inspect.getsource(Engine._run)
    # Both sub-agent runners (`delegate` and the plan-executor leaf) build their prompt through the
    # one `_sub_manifest`, which carries the note as its `delegation_result` contributor.
    assert src.count("DELEGATION_RESULT_NOTE") == 1
    assert 'm.add("delegation_result", DELEGATION_RESULT_NOTE' in src
    assert src.count("_sub_manifest(sub_role, cur_brief, pb, _prior)") == 2


def test_the_orchestrator_is_told_a_result_is_a_report_not_a_fact():
    from glyph.builtin.tools import DelegateTool
    d = DelegateTool.description.lower()
    assert "report" in d and "check" in d


import pytest

from glyph.persistence.db import Database


async def test_a_long_result_comes_back_capped_with_the_id_that_reaches_the_rest(tmp_path):
    """The whole result is already persisted by set_delegation_result, so the cap costs nothing —
    it only decides how much rides in the orchestrator's context by default."""
    from glyph import config
    from glyph.builtin.tools import DelegationReadArgs, DelegationReadTool
    from glyph.agent.engine import _cap_delegation_result

    long = "x" * (config.DELEGATION_RESULT_CAP + 5000)
    capped = _cap_delegation_result(long, "d00d")
    assert len(capped) < len(long)
    assert long[:200] in capped
    assert "d00d" in capped and "delegation_read" in capped

    short = "the provider wraps routes/api.php in ->prefix('api')"
    assert _cap_delegation_result(short, "d00d") == short


async def test_delegation_read_returns_the_full_text_a_chunk_at_a_time(tmp_path):
    from glyph.builtin.tools import DelegationReadArgs, DelegationReadTool
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    try:
        await db.create_project("p1", "Media", root_dir="")
        await db.create_session("s1", "p1", "Session")
        await db.add_delegation("d1", "s1", None, "look at the provider")
        n = DelegationReadTool.CHUNK + 3000
        await db.set_delegation_result("d1", "done", "A" * n)

        t = DelegationReadTool()
        t.db, t.session_id = db, "s1"
        first = await t.run(DelegationReadArgs(id="d1"))
        assert first["ok"] and first["total_chars"] == n
        assert len(first["content"]) == DelegationReadTool.CHUNK
        second = await t.run(DelegationReadArgs(id="d1", offset=first["next_offset"]))
        assert first["content"] + second["content"] == "A" * n
        assert "next_offset" not in second
    finally:
        await db.close()


async def test_delegation_read_is_scoped_to_its_own_session(tmp_path):
    from glyph.builtin.tools import DelegationReadArgs, DelegationReadTool
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    try:
        await db.create_project("p1", "Media", root_dir="")
        await db.create_session("s1", "p1", "Mine")
        await db.create_session("s2", "p1", "Someone else's")
        await db.add_delegation("d2", "s2", None, "not yours")
        await db.set_delegation_result("d2", "done", "secret")

        t = DelegationReadTool()
        t.db, t.session_id = db, "s1"
        res = await t.run(DelegationReadArgs(id="d2"))
        assert res["ok"] is False and "secret" not in str(res)

        unwired = await DelegationReadTool().run(DelegationReadArgs(id="d2"))
        assert unwired["ok"] is False
    finally:
        await db.close()


def test_a_sub_agent_cannot_read_delegations():
    """Sub-registries already exclude `delegate` so a sub-agent cannot recurse; reading somebody
    else's delegation result is the same boundary."""
    import inspect

    from glyph.agent.engine import Engine
    src = inspect.getsource(Engine._run)
    assert src.count('"delegation_read"') >= 2


async def test_deep_research_sub_agent_cannot_read_delegations(db, tmp_path):
    """A deep-research sub-agent has live web/browser access and processes untrusted external
    content. `_wire_recall` now wires `delegation_read` wherever it wires `recall` — so a
    deep-research sub-registry that forgets to deny `delegation_read` alongside `delegate` hands an
    untrusted-content-processing sub-agent a live read over every delegation result in the parent
    session (a prompt-injection amplifier). This drives a REAL deep_research run through the engine
    and inspects the disabled set actually handed to the sub-registry factory — not a source-string
    proxy — so it fails if the wiring regresses even if the literal set still LOOKS right."""
    from glyph.agent.engine import Engine
    from glyph.agent.llm import AssistantTurn
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry
    from glyph.tools.checklist import ChecklistTool

    class _ScriptedLLM:
        def __init__(self, turns):
            self.turns = list(turns)
            self.calls = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            turn = self.turns[self.calls]
            self.calls += 1
            return turn

    await db.create_project("p1", "P", root_dir="")
    await db.create_session("s1", "p1", "S")

    llm = _ScriptedLLM([
        AssistantTurn("only-one-question", []),                  # _decompose
        AssistantTurn("finding (http://a)", []),                 # nested sub-agent answer
        AssistantTurn("## Resume\nx\n## Kilder\n- http://a", []),# _synthesize
        AssistantTurn("", []),                                    # _gaps -> none
    ])

    disabled_sets: list[set] = []

    def registry_factory(store=None, disabled=None):
        disabled = set(disabled or set())
        disabled_sets.append(disabled)
        return ToolRegistry([t for t in [ChecklistTool()] if t.name not in disabled])

    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )
    engine.start()
    await engine.enqueue("s1", "p1", "research emne", deep_research=True, depth="hurtig")
    await engine.resume()
    await engine.queue_idle()

    # The deep-research sub-registry's deny set is fingerprinted by "skills" — the only disabled-set
    # literal in engine.py that disables it; every other call site (main registry, review/github/plan
    # blocks, the other two delegation sub-registries) leaves "skills" reachable.
    sub_calls = [d for d in disabled_sets if "skills" in d]
    assert sub_calls, "deep_research never reached its own sub-registry — test isn't exercising the path"
    for d in sub_calls:
        assert "delegate" in d
        assert "delegation_read" in d, (
            "a deep-research sub-agent — with live web/browser access, processing untrusted "
            "external content — can read any delegation's result in the parent session")


async def test_deep_research_closes_each_sub_agents_browser_as_it_ends(db, tmp_path):
    """Drives a REAL deep_research run through the engine and asserts the browsers are let go
    BEFORE the run's end-of-run sweep — the property that matters, not merely that they end up
    closed.

    A registry owns a `BrowserTool`, and a research sub-agent's entire protocol is to open pages.
    Leaving them to `_close_run_browsers` held one headful Chromium per sub-question at once for
    the length of the run. `deep_research` takes a `release` callback because only it knows when a
    sub-agent has finished; this asserts the ENGINE passes it — the previous fix in this family
    tested the closing mechanism and not its caller, which is exactly how the verifier path
    regressed unnoticed."""
    from glyph.agent.engine import Engine
    from glyph.agent.llm import AssistantTurn
    from glyph.knowledge.store import KnowledgeStore
    from glyph.tools.base import ToolRegistry
    from glyph.tools.browser import BrowserTool
    from glyph.tools.checklist import ChecklistTool

    class _ScriptedLLM:
        def __init__(self, turns):
            self.turns = list(turns)
            self.calls = 0

        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            turn = self.turns[self.calls]
            self.calls += 1
            return turn

    await db.create_project("p1", "P", root_dir="")
    await db.create_session("s1", "p1", "S")

    llm = _ScriptedLLM([
        AssistantTurn("only-one-question", []),                   # _decompose
        AssistantTurn("finding (http://a)", []),                  # nested sub-agent answer
        AssistantTurn("## Resume\nx\n## Kilder\n- http://a", []),  # _synthesize
        AssistantTurn("", []),                                     # _gaps -> none
    ])

    closed: list[str] = []
    built: list[tuple[set, str]] = []

    class _CountingBrowser(BrowserTool):
        tag = ""

        async def close(self):
            closed.append(self.tag)
            await super().close()

    def registry_factory(store=None, disabled=None):
        disabled = set(disabled or set())
        browser = _CountingBrowser()
        browser.tag = f"reg{len(built)}"
        built.append((disabled, browser.tag))
        return ToolRegistry([t for t in [ChecklistTool(), browser] if t.name not in disabled])

    engine = Engine(
        db=db, llm_factory=lambda model=None: llm,
        registry_factory=registry_factory,
        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
        broadcast=lambda d: None, reflect_enabled=lambda: False,
    )

    # Snapshot what had been closed by the time the run's backstop sweep began. A research
    # sub-agent's browser must already be in there; "closed eventually" is the bug, not the fix.
    before_sweep: dict[str, list[str]] = {}
    _sweep = engine._close_run_browsers

    async def _spy():
        before_sweep.setdefault("closed", list(closed))
        return await _sweep()

    engine._close_run_browsers = _spy

    engine.start()
    await engine.enqueue("s1", "p1", "research emne", deep_research=True, depth="hurtig")
    await engine.resume()
    await engine.queue_idle()

    # Same fingerprint as the test above: "skills" is disabled only for the deep-research sub-registry.
    sub_tags = [tag for d, tag in built if "skills" in d]
    assert sub_tags, "deep_research never reached its own sub-registry — test isn't exercising the path"
    assert before_sweep.get("closed") is not None, "the run never reached its end-of-run teardown"
    for tag in sub_tags:
        assert tag in before_sweep["closed"], (
            f"research sub-agent {tag} still held its browser when the run ended — a long run "
            f"holds one Chromium per sub-question (closed before sweep: {before_sweep['closed']})"
        )
    for tag in sub_tags:
        assert closed.count(tag) == 1, f"{tag}'s browser was closed {closed.count(tag)} times"


def test_a_large_window_gets_the_whole_report():
    """A sub-agent's report was cut at 4,000 characters whatever the window: on one week-long
    session 14 of 24 reports were longer, and the orchestrator called delegation_read 24 times to
    read them back. The cap now follows the rule every tool result follows (8% of the window)."""
    from glyph.agent.engine import _cap_delegation_result
    report = "finding " * 3_300                                   # ≈ 26k characters
    assert _cap_delegation_result(report, "d1", limit=1_048_576) == report
    assert len(_cap_delegation_result(report, "d1", limit=8_192)) < len(report)
