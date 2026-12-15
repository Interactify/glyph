"""A reply that offers the next step and waits for a yes is the answer — no push to act.

Session 2cbe… on the IPTV project, 2026-10-13: the person wrote "Før du går i gang, så lad mig høre
dine tanker". The model ended its turn with the analysis, which was the right place to stop, but its
last sentence said "…ellers kører jeg igennem og viser dig resultatet". The loop read that as an
unkept promise and pushed "Do it now", and the model built for 25 minutes. A HOLD escape on the
push did not stop it happening again: session 6bacac55…, 2026-10-15, ended "Næste skridt er fase
0 … Sig til, så går jeg i gang.", the classifier read `announces_next_step`, and `promised_not_done`
pushed the run into Phase 0 unasked.

asked_permission and said_unfinished were removed on 2026-10-14 and promised_not_done on
2026-10-15 (docs/experiments/2026-10-lean-harness.md: without them no turn ended on an unkept
announcement). Each of these replies now ends the run, whatever the classifier makes of it."""
import json

import pytest

from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool

THOUGHTS = ("Analysen er komplet. Det jeg bygger nu: en klassifikator og en facetrail. "
            "Siger til hvis noget skal justeres — ellers kører jeg igennem og viser dig resultatet.")
#: Session 6bacac55…, the reply's closing paragraph verbatim.
OFFERS = ("Næste skridt er **fase 0** — test-sikkerhedsnettet: node:test-opsætning i socket-redis og "
          "render-v2, karakteriserende tests af kø/rendernode-logik og feed-parsing, og "
          "PromoMats/Oticon-vagtposten. Sig til, så går jeg i gang.")
ASKS = "Jeg har fundet de to fejl i filteret. Skal jeg rette dem?"
UNFINISHED = "Jeg nåede ikke færdig — guiden mangler stadig. Sig til, hvis jeg skal fortsætte."
PROMISE = "Søgningen er nede, så jeg researchede ikke online. Lad mig tage et screenshot."


class ScriptedLLM:
    def __init__(self, turns):
        self.turns, self.calls = list(turns), 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        turn = self.turns[min(self.calls, len(self.turns) - 1)]
        self.calls += 1
        return turn


def _work(i):
    return AssistantTurn(content="", tool_calls=[ToolCall(
        f"c{i}", "shell", json.dumps({"command": f"echo {i}"}))])


def _say(text):
    return AssistantTurn(content=text, tool_calls=[])


def _finals(out):
    return [e.content for e in out if e.type == "assistant_message_complete"]


def _pushes(messages):
    return [m for m in messages if m.get("role") == "user"
            and str(m.get("content") or "").startswith("[Glyph · ")]


async def _run(turns):
    llm = ScriptedLLM(turns)
    out = []

    async def classify(reply):
        return {"claims_work": False}
    messages = await run_agent("Lav en plan for test-sikkerhedsnettet.", llm,
                               ToolRegistry([ShellTool()]), out.append, verify_before_done=False,
                               classify_ending=classify)
    return llm, out, messages


async def test_an_offer_that_waits_for_a_yes_ends_the_run():
    llm, out, messages = await _run([_work(1), _say(OFFERS), _work(2), _say("Fase 0 er bygget.")])
    assert llm.calls == 2, "the run went on into work nobody had said yes to"
    assert _finals(out) == [OFFERS]
    assert not _pushes(messages)


@pytest.mark.parametrize("reply", [THOUGHTS, PROMISE, ASKS, UNFINISHED])
async def test_a_reply_that_names_what_is_next_ends_the_run_without_a_push(reply):
    llm, out, messages = await _run([_work(1), _say(reply), _work(2), _say("built")])
    assert llm.calls == 2
    assert _finals(out) == [reply]
    assert not _pushes(messages)


async def test_a_promise_on_the_very_first_turn_ends_the_run_too():
    llm, out, messages = await _run([_say("Lad mig kigge på spillet, før jeg udtaler mig."),
                                     _work(1), _say("built")])
    assert llm.calls == 1
    assert not _pushes(messages)


async def test_hold_is_an_ordinary_answer():
    llm, out, _ = await _run([_say("HOLD")])
    assert llm.calls == 1 and _finals(out) == ["HOLD"]
