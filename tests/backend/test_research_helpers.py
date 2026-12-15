from glyph.agent.research import DEPTH, _parse_list, _decompose, _scope_questions, _synthesize, _gaps
from glyph.agent.llm import AssistantTurn


class OneShotLLM:
    def __init__(self, content):
        self.content = content
        self.seen = None
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.seen = messages
        return AssistantTurn(content=self.content, tool_calls=[])


def test_depth_levels():
    assert DEPTH["hurtig"] == (3, 3, 1)
    assert DEPTH["grundig"] == (5, 5, 2)
    assert DEPTH["udtømmende"] == (8, 6, 3)


def test_parse_list_strips_bullets_and_numbers_and_caps():
    text = "1. first\n- second\n* third\n\n4) fourth"
    assert _parse_list(text, 3) == ["first", "second", "third"]


async def test_decompose_returns_n_subquestions():
    llm = OneShotLLM("a?\nb?\nc?\nd?\ne?")
    out = await _decompose("topic", 3, llm)
    assert out == ["a?", "b?", "c?"]


async def test_scope_questions_not_capped_to_three_and_empty_ok():
    # adaptive scoping: a single round may surface more than three questions, and an
    # empty answer means "scope is clear" (no questions). The placeholders carry a "?" because only
    # lines that actually ask something are put to the user (see test_research_scope_questions.py).
    assert await _scope_questions("x", OneShotLLM("q1?\nq2?\nq3?\nq4?\nq5?")) == \
        ["q1?", "q2?", "q3?", "q4?", "q5?"]
    assert await _scope_questions("x", OneShotLLM("")) == []
    # an explicit limit still caps a single round (used to honour the total-question budget)
    assert await _scope_questions("x", OneShotLLM("q1?\nq2?\nq3?\nq4?"), limit=2) == ["q1?", "q2?"]


async def test_synthesize_includes_findings_and_returns_report():
    llm = OneShotLLM("## Resumé\nok\n## Kilder\n- http://x")
    report = await _synthesize("brief", ["### q1\nfinding (http://x)"], "", llm)
    assert "## Kilder" in report
    assert "finding" in "".join(m["content"] for m in llm.seen)


async def test_gaps_returns_followups_or_empty():
    assert await _gaps("b", "report", 5, OneShotLLM("missing 1\nmissing 2")) == ["missing 1", "missing 2"]
    assert await _gaps("b", "report", 5, OneShotLLM("")) == []


# --- the search budget is its own number, not the source count --------------------------------

def test_the_search_budget_is_not_the_number_of_sources():
    """It used to be `max(3, sources_per_subquestion)` — 5 on the default depth. Sources are what
    a researcher must END with; searches are the attempts it takes to find them, and needing two
    or three phrasings for one source is ordinary. Tying them together left zero slack, and the
    protocol that says "search once, twice at most" meant a run hitting the cap had already been
    getting nothing back."""
    from glyph.agent.research import DEPTH, SEARCH_CALLS
    assert set(SEARCH_CALLS) == set(DEPTH), "every depth needs a budget"
    for depth, (_n_sub, n_src, _n_iter) in DEPTH.items():
        assert SEARCH_CALLS[depth] > n_src, f"{depth}: no room to reformulate"


def test_a_deeper_run_may_search_more():
    from glyph.agent.research import SEARCH_CALLS
    assert SEARCH_CALLS["hurtig"] < SEARCH_CALLS["grundig"] < SEARCH_CALLS["udtømmende"]
