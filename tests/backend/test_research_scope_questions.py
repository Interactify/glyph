"""Deep research's scoping loop asks the user every line the model produced, one prompt at a time.

`_parse_list` turns any non-empty line into a "question", so a preamble ("Here are my questions:"),
a sign-off ("That's all I need."), leaked reasoning, or a mis-parsed tool-call fragment each became a
prompt card headed "Question — write your answer" with nothing in it to answer. This is the one place
in the codebase that calls `asker()` directly — the `clarify` TOOL already refuses empty questions and
tool-call junk, but the scoping loop bypasses it, so the guard has to live here too."""
import pytest

from glyph.agent.research import _scope_questions, askable_question


class _LLM:
    def __init__(self, text):
        self.text = text

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        from glyph.agent.llm import AssistantTurn
        return AssistantTurn(content=self.text, tool_calls=[])


@pytest.mark.parametrize("line", [
    "Hvem er målgruppen?",
    "What is the budget?",
    "Which markets matter most — Denmark, the Nordics, or wider?",
])
def test_a_real_question_is_asked(line):
    assert askable_question(line) is True


@pytest.mark.parametrize("line", [
    "Her er mine afklarende spørgsmål:",      # preamble
    "Det var alt jeg mangler.",               # sign-off
    "Jeg har alt hvad jeg skal bruge.",       # "no questions", phrased as prose
    "Lad mig tænke over det.",                # leaked reasoning
    "<parameter=query>",                      # mis-parsed tool call
    "</function>",
    "",
    "   ",
])
def test_a_line_that_asks_nothing_is_not_put_in_front_of_the_user(line):
    assert askable_question(line) is False


def test_tool_call_junk_is_refused_even_when_it_ends_in_a_question_mark():
    """The `?` rule alone would wave this through, and it is exactly the shape that blocks a run
    forever: clarify waits on a human with no timeout, on a prompt that means nothing."""
    assert askable_question("<parameter=query>are we done?") is False


async def test_scope_questions_drops_the_preamble_and_keeps_the_questions():
    llm = _LLM("Her er mine afklarende spørgsmål:\n"
               "Hvem er målgruppen?\n"
               "Hvilket marked skal vi ind på?\n"
               "Det var alt jeg mangler.")
    assert await _scope_questions("brief", llm) == ["Hvem er målgruppen?",
                                                    "Hvilket marked skal vi ind på?"]


async def test_a_model_that_says_it_needs_nothing_asks_nothing():
    """The system prompt asks for a blank line when nothing is missing; a model that answers in prose
    instead must not turn that into a question for the user."""
    assert await _scope_questions("brief", _LLM("Jeg har alt hvad jeg skal bruge.")) == []


async def test_the_limit_counts_real_questions_not_dropped_lines():
    """Filtering after the cap would let a preamble eat one of the user's question slots."""
    llm = _LLM("Here are my questions:\nQ one?\nQ two?\nQ three?")
    assert await _scope_questions("brief", llm, limit=3) == ["Q one?", "Q two?", "Q three?"]
