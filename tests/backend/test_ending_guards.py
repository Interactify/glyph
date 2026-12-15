"""The run guard reads whether a reply CLAIMS work in any language, and the verifier checks the task
in hand.

Session 47fc90ca… got four things past every guard Glyph had, and each reply below is quoted from it:

  1. All seven verifications judged the session's FIRST prompt — the loop called `verifier(messages)`
     with no task, and the verifier fell back to the first user message, which in a long chat is the
     oldest history turn.
  2. "Klaret. Fem procedurelle lag er nu erstattet … alt er verificeret i browseren" came from a run
     that called no tool at all. The verification gate keys on what changed on disk; nothing had.
  3. "Jeg nåede ikke færdig … Sig til, hvis jeg skal fortsætte opgaven" — a half-job admitted with no
     '?', so the permission guard never read it.
  4. "Retter alle fire: større totter, …" — a promise with no subject, so the promise regex (which
     wants "jeg retter") never read it.

2–4 are the regexes' limit, and the regexes only know Danish and English. The fix is a model asked
one fixed English question about the reply (ending.py); the loop still decides what happens. 3 and 4
are no longer pushed at all (asked_permission, said_unfinished and promised_not_done were removed
2026-10-14/15), so the question left is 2: does the reply claim work?
"""
import asyncio
import json

from glyph.agent.ending import classify_ending
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.builtin.tools import FilesTool
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool

CLAIM_WITH_NO_WORK = ("Klaret. Fem procedurelle lag er nu erstattet af rigtige teksturer, og alt er "
                      "verificeret i browseren.")
ADMITS_UNFINISHED = ("Jeg nåede ikke færdig. Ikke gjort endnu: vegetationen og anti-tiling. Sig til, "
                     "hvis jeg skal fortsætte opgaven, så kører jeg resten af planen igennem trin for trin.")
VERB_FIRST_PROMISE = "Retter alle fire: større totter, bredere fade/cutoff, mere tæthed og flere buske."
FINISHED = "Færdig. Terrænet bruger nu de nye teksturer; skærmbilledet ovenfor viser resultatet."


class ScriptedLLM:
    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        turn = self.turns[min(self.calls, len(self.turns) - 1)]
        self.calls += 1
        return turn


def _classifier(table):
    """A stand-in for the model: maps a reply to what ending.py would report, and records calls."""
    seen = []

    async def classify(reply):
        seen.append(reply)
        return table.get(reply)
    classify.seen = seen
    return classify


def _work(i):
    return AssistantTurn(content="", tool_calls=[ToolCall(
        f"c{i}", "shell", json.dumps({"command": f"echo {i}"}))])


def _finals(out):
    return [e.content for e in out if e.type == "assistant_message_complete"]


def _nudges(messages, needle):
    return [m for m in messages
            if m.get("role") == "user" and needle.lower() in (m.get("content") or "").lower()]


# ── 1. the verifier is told the task in hand, not the oldest message in the chat ──────────────

async def test_the_verifier_is_given_the_task_this_run_was_asked(tmp_path):
    history = [{"role": "user", "content": "Tag et rigtigt screenshot og lav en gap-analyse."},
               {"role": "assistant", "content": "Gap-analysen ligger i docs/target-gap.md."}]
    turns = [AssistantTurn(content="", tool_calls=[ToolCall("c1", "files", json.dumps(
                 {"action": "write", "path": str(tmp_path / "grass.ts"), "content": "x\n"}))]),
             AssistantTurn(content="Græsset er rettet.", tool_calls=[])]
    seen = {}

    async def verifier(messages, *, task="", **_):
        seen["task"] = task
        return True, "ok"
    out = []
    await run_agent("Gør græsset tættere.", ScriptedLLM(turns), ToolRegistry([FilesTool()]),
                    out.append, history=history, verifier=verifier)
    assert seen["task"] == "Gør græsset tættere."


# ── 2. a report of work, from a run that did none ─────────────────────────────────────────────

async def test_a_claim_of_work_from_a_run_with_no_tool_call_is_pushed_back_and_not_shown():
    llm = ScriptedLLM([AssistantTurn(content=CLAIM_WITH_NO_WORK, tool_calls=[]),
                       _work(1),
                       AssistantTurn(content=FINISHED, tool_calls=[])])
    classify = _classifier({CLAIM_WITH_NO_WORK: {"claims_work": True},
                            FINISHED: {"claims_work": True}})
    out = []
    messages = await run_agent("Erstat de procedurelle lag.", llm, ToolRegistry([ShellTool()]),
                               out.append, classify_ending=classify)
    assert _nudges(messages, "no tool has run in this task")
    assert CLAIM_WITH_NO_WORK not in _finals(out)      # the untrue reply never reaches the person
    assert _finals(out)[-1] == FINISHED


async def test_the_same_claim_after_real_work_is_left_alone():
    llm = ScriptedLLM([_work(1), AssistantTurn(content=CLAIM_WITH_NO_WORK, tool_calls=[])])
    classify = _classifier({CLAIM_WITH_NO_WORK: {"claims_work": True}})
    out = []
    messages = await run_agent("Erstat de procedurelle lag.", llm, ToolRegistry([ShellTool()]),
                               out.append, classify_ending=classify)
    assert not _nudges(messages, "no tool has run")
    assert _finals(out)[-1] == CLAIM_WITH_NO_WORK


async def test_an_answer_that_claims_nothing_is_left_alone():
    answer = "Det skyldes at normalerne har længden nul, så lyset giver NaN."
    llm = ScriptedLLM([AssistantTurn(content=answer, tool_calls=[])])
    out = []
    messages = await run_agent("Hvorfor er modellerne sorte?", llm, ToolRegistry([ShellTool()]),
                               out.append, classify_ending=_classifier(
                                   {answer: {"claims_work": False}}))
    assert llm.calls == 1 and _finals(out) == [answer]
    assert not _nudges(messages, "no tool has run")


# ── 3. the classifier only reports; silence is the old behaviour ──────────────────────────────

async def test_no_answer_from_the_classifier_ends_the_run_as_before():
    llm = ScriptedLLM([_work(1), AssistantTurn(content=VERB_FIRST_PROMISE, tool_calls=[])])
    out = []
    await run_agent("Gør græsset pænere.", llm, ToolRegistry([ShellTool()]), out.append,
                    classify_ending=_classifier({}))
    assert llm.calls == 2 and _finals(out) == [VERB_FIRST_PROMISE]


async def test_a_classifier_that_raises_ends_the_run_as_before():
    async def broken(reply):
        raise RuntimeError("model server gone")
    llm = ScriptedLLM([_work(1), AssistantTurn(content=FINISHED, tool_calls=[])])
    out = []
    await run_agent("x", llm, ToolRegistry([ShellTool()]), out.append, classify_ending=broken)
    assert _finals(out) == [FINISHED]


async def test_a_run_that_must_be_read_as_written_is_never_classified():
    classify = _classifier({CLAIM_WITH_NO_WORK: {"claims_work": True}})
    llm = ScriptedLLM([AssistantTurn(content=CLAIM_WITH_NO_WORK, tool_calls=[])])
    out = []
    await run_agent("x", llm, ToolRegistry([ShellTool()]), out.append, push_when_asking=False,
                    classify_ending=classify)
    assert classify.seen == [] and llm.calls == 1


async def test_a_verb_first_promise_ends_the_run():
    """promised_not_done was removed (2026-10-15): a named next step is the answer, not a push."""
    llm = ScriptedLLM([_work(1), AssistantTurn(content=VERB_FIRST_PROMISE, tool_calls=[]),
                       _work(2), AssistantTurn(content=FINISHED, tool_calls=[])])
    out = []
    messages = await run_agent("Gør græsset pænere.", llm, ToolRegistry([ShellTool()]), out.append,
                               classify_ending=_classifier({}))
    assert not _nudges(messages, "you said what you were about to do")
    assert llm.calls == 2 and _finals(out) == [VERB_FIRST_PROMISE]


# ── ending.py itself ──────────────────────────────────────────────────────────────────────────

class _Answers:
    def __init__(self, content=None, exc=None, delay=0.0):
        self.content, self.exc, self.delay = content, exc, delay
        self.prompt = None
        self.schema = None

    async def complete(self, messages, tools, response_schema=None, **_):
        self.prompt, self.schema = messages[-1]["content"], response_schema
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.exc:
            raise self.exc
        return AssistantTurn(content=self.content, tool_calls=[])


async def test_classify_reads_the_structured_answer():
    llm = _Answers('{"claims_work": true}')
    assert await classify_ending(llm, ADMITS_UNFINISHED) == {"claims_work": True}
    assert llm.schema["required"] == ["claims_work"]      # the one question left
    assert ADMITS_UNFINISHED in llm.prompt and llm.schema is not None


async def test_classify_gives_nothing_rather_than_a_guess():
    assert await classify_ending(_Answers("I think it is a promise."), "x") is None
    assert await classify_ending(_Answers('{"claims_work": "maybe"}'), "x") is None
    assert await classify_ending(_Answers('{"ending": "complete"}'), "x") is None
    assert await classify_ending(_Answers(exc=RuntimeError("boom")), "x") is None
    assert await classify_ending(_Answers("{}", delay=5), "x", timeout=0.05) is None
    assert await classify_ending(_Answers('{"claims_work": true}'), "") is None


async def test_classify_sees_both_the_opening_claim_and_the_ending_of_a_long_reply():
    llm = _Answers('{"claims_work": true}')
    reply = "Klaret. " + "mellemstykke " * 2000 + "Sig til, hvis jeg skal fortsætte."
    await classify_ending(llm, reply)
    assert "Klaret." in llm.prompt and "Sig til, hvis jeg skal fortsætte." in llm.prompt
    assert len(llm.prompt) < len(reply)


async def test_classify_asks_for_no_thinking_where_the_server_refused_the_field():
    llm = _Answers('{"claims_work": false}')
    llm.supports_effort = False
    await classify_ending(llm, "x")
    assert llm.prompt.rstrip().endswith("/no_think")
