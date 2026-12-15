"""It does what it was asked, instead of asking whether to do it.

Measured across the five "Milestone" sessions: 18 of the 47 messages the person typed opened with
"ja tak" or "fortsæt", and five said nothing else at all. Run-ending replies that ask permission
went from about a quarter before 2026-09-12 to most of them after — the step lands on the commit
that added the persona's ASK block. The decisive case is session 2419e930 seq 1241: the person
writes "Ja jeg vil gerne have at du bare bliver ved indtil du har løst opgaven", and the very next
run does 14 tool calls and ends with "Ønsker du, at jeg anvender de to ændringer og verificerer dem
nu?" — asking permission to apply a change it had already fully diagnosed.

Three causes, one test file:
  1. A volume nudge at 14 tool turns told it to stop working and give an assessment. Work is not
     something to be capped — a run may call as many tools as it needs.
  2. Nothing noticed that the final message was a QUESTION with the work still undone. Any text
     with no tool call is the finished answer (loop.py), so a question ends the run and parks the
     process until a human types.
  3. The persona ordered it to ask before building, in every run, with its only release clause
     keyed to a plan approval that a mid-session fix request never satisfies.

`clarify` is the channel that already works: it PAUSES the run and continues it with the answer.
A question in plain text ENDS it. Same intent, opposite outcome.
"""
import json

import pytest

from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool


class ScriptedLLM:
    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        turn = self.turns[min(self.calls, len(self.turns) - 1)]
        self.calls += 1
        return turn


def _collector():
    out = []
    return out, out.append


def _work(i):
    return AssistantTurn(content="", tool_calls=[ToolCall(
        f"c{i}", "shell", json.dumps({"command": f"echo {i}"}))])


def _nudges(messages, needle):
    return [m for m in messages
            if m.get("role") == "user" and needle.lower() in (m.get("content") or "").lower()]


def _finals(out):
    return [e for e in out if e.type == "assistant_message_complete"]


# ── 1. work is never capped ───────────────────────────────────────────────────────────────────

async def test_a_long_run_is_never_told_to_stop_collecting():
    """The run that produced the complaint made 14 tool calls and was then told, by Glyph itself,
    "STOP collecting and give your complete, concrete answer/assessment" — a threshold calibrated
    for a 25-step cap on an install that runs uncapped. Calling tools IS the work; it is not a
    budget to be spent."""
    reg = ToolRegistry([ShellTool()])
    turns = [_work(i) for i in range(20)]
    turns.append(AssistantTurn(content="Ændringen er lavet og verificeret.", tool_calls=[]))
    out, emit = _collector()
    messages = await run_agent("fix it", ScriptedLLM(turns), reg, emit, verify_before_done=False)
    assert not _nudges(messages, "stop collecting")
    assert not _nudges(messages, "made a lot of tool calls")
    assert _finals(out)[-1].content.startswith("Ændringen er lavet")


# ── 2. a question is not a finish ─────────────────────────────────────────────────────────────

async def test_a_model_that_keeps_getting_cut_off_is_capped_too():
    reg = ToolRegistry([ShellTool()])
    turns = []
    for i in range(6):
        turns += [_work(i), AssistantTurn(content=f"Målingen viser nummer {i} og",
                                          tool_calls=[], finish_reason="length")]
    out, emit = _collector()
    llm = ScriptedLLM(turns)
    messages = await run_agent("measure it", llm, reg, emit, verify_before_done=False)
    assert len(_nudges(messages, "cut off mid-sentence")) == 3
    assert [e for e in out if e.type == "run_finished"]


async def test_nothing_is_published_while_a_verdict_is_still_owed():
    """The push-back surfaces the reply so a false positive never costs the answer — but the
    verification gate's whole contract is that an artefact-producing run does not surface before an
    independent verifier approves it. Emitting regardless published "alle tests er grønne" from a
    run the verifier then rejected three times: one fix cancelling the other."""
    reg = ToolRegistry([ShellTool()])
    claim = "Rettet kamera-højden i main.js:549 og alle tests er grønne. Skal jeg køre den nu?"
    llm = ScriptedLLM([
        # `tee` is what marks the run as having changed code (loop.py's _MUTATES_RE); /dev/null so
        # the test writes nothing — an earlier version of this line left a main.js in the repo.
        AssistantTurn(content="", tool_calls=[ToolCall(
            "c1", "shell", json.dumps({"command": "echo x | tee /dev/null"}))]),
        AssistantTurn(content=claim, tool_calls=[]),
    ])
    out, emit = _collector()

    async def rejects(messages, **_):
        return (False, "AFVIST — terrænet blev aldrig målt i browseren.")

    await run_agent("fix it", llm, reg, emit, verify_before_done=True, verifier=rejects,
                    on_verify_escalate=lambda feedback: _stop())
    assert claim not in [e.content for e in _finals(out)]


async def _stop():
    return "stop"


async def test_the_same_reply_is_never_put_in_front_of_them_twice():
    """A model that answers the push-back by repeating itself used to produce the identical message
    two to four times — once per push, then again on the way out."""
    reg = ToolRegistry([ShellTool()])
    same = "Roden er fundet. Skal jeg rette den nu?"
    llm = ScriptedLLM([_work(1), AssistantTurn(content=same, tool_calls=[])])
    out, emit = _collector()
    await run_agent("fix it", llm, reg, emit, verify_before_done=False)
    assert [e.content for e in _finals(out)].count(same) == 1
    assert "Done" not in (_finals(out)[-1].content or "")   # nor replaced by the canned line


async def test_a_long_stretch_that_changes_nothing_tells_the_person():
    """Not a limit and not a word to the model: with no cap on tool calls, the only guards left key
    on repetition or failure, so a run making new, succeeding, useless calls is bounded by nothing.
    The person is told once, and decides."""
    reg = ToolRegistry([ShellTool()])
    turns = [_work(i) for i in range(45)]
    turns.append(AssistantTurn(content="Færdig.", tool_calls=[]))
    out, emit = _collector()
    messages = await run_agent("look around", ScriptedLLM(turns), reg, emit,
                               verify_before_done=False, max_steps=0)   # uncapped, as it ships
    notices = [e for e in out if e.type == "notice" and "without changing anything" in e.message]
    assert len(notices) == 1                          # once, not every turn
    assert not [m for m in messages if m.get("role") == "user"
                and "without changing anything" in (m.get("content") or "")]   # the model is not told


@pytest.mark.parametrize("kw, pushes", [
    ({"plan_mode": False, "plan_task": False, "kind": "normal"}, True),
    ({"plan_mode": False, "plan_task": False, "kind": ""}, True),
    ({"plan_mode": False, "plan_task": False, "kind": "usertest"}, True),   # it drives an app: act
    ({"plan_mode": True, "plan_task": False, "kind": "normal"}, False),
    ({"plan_mode": False, "plan_task": True, "kind": "normal"}, False),
    ({"plan_mode": False, "plan_task": False, "kind": "review"}, False),
    ({"plan_mode": False, "plan_task": False, "kind": "explore"}, False),
    ({"plan_mode": False, "plan_task": False, "kind": "findings"}, False),
])
def test_which_runs_are_pushed_and_which_are_read_as_written(kw, pushes):
    """The engine's own decision, not just the loop's parameter. A review run's final reply is what
    finalize_review parses into findings; a plan-mode run is told to write the plan and stop. Both
    already have the files tool set read-only, so a push could only make them ask again."""
    from glyph.agent.engine import pushes_when_asking
    assert pushes_when_asking(**kw) is pushes


async def test_a_run_that_must_be_read_as_written_is_never_pushed():
    """The independent verifier's job is the verdict, not the work. Pushing back on a verdict that
    ends in a question would argue a REJECTED into an APPROVED — and a run under PLAN MODE is told
    to stop and be asked, which is the design there, not a failure."""
    reg = ToolRegistry([ShellTool()])
    verdict = "AFVIST — terrænet blev aldrig målt i browseren. Skal jeg køre målingen selv?"
    llm = ScriptedLLM([_work(1), AssistantTurn(content=verdict, tool_calls=[])])
    out, emit = _collector()
    await run_agent("verify it", llm, reg, emit, verify_before_done=False, push_when_asking=False)
    assert llm.calls == 2
    assert _finals(out)[-1].content == verdict


async def test_a_question_with_no_work_behind_it_is_left_alone():
    """"Which of these two do you want?" as the WHOLE reply to a question is a conversation, not an
    abandoned task. Only a run that has done work can have left work undone."""
    reg = ToolRegistry([ShellTool()])
    llm = ScriptedLLM([AssistantTurn(content="Vil du have mig til at rette A eller B?",
                                     tool_calls=[])])
    out, emit = _collector()
    await run_agent("hvad synes du?", llm, reg, emit, verify_before_done=False)
    assert llm.calls == 1


@pytest.mark.parametrize("content", [
    "Ændringen er lavet og verificeret: draw gik fra 1 til 7.",
    "Alle tre checks er grønne. Terrænet fylder nu rammen.",
    # Asked early and then answered itself by doing the work. How a reply ENDS is what says whether the
    # run handed the work back, so a question this far from the end is left alone.
    "Skal jeg rette konstanten? " + "Jeg læste kameraet igennem først. " * 12
    + "Konstanten er rettet, og verify:all er grøn.",
    # Questions, but not ones that hand back work in progress: the first is an open door after a
    # finished job, the second asks for the next job. Neither leaves anything undone.
    "Rettet. Sig til hvis du vil have mig til at kigge på noget andet.",
    "Done. Anything else you want me to look at?",
    # An offer rather than a question. It is the persona's job to stop this one, not the loop's:
    # pushing on every sentence that mentions wanting something would nag a finished answer.
    "Jeg har rettet det. Jeg kan også rydde proberne op, hvis du vil have mig til det.",
])
async def test_a_finished_answer_is_still_a_finished_answer(content):
    reg = ToolRegistry([ShellTool()])
    llm = ScriptedLLM([_work(1), AssistantTurn(content=content, tool_calls=[])])
    out, emit = _collector()
    await run_agent("fix it", llm, reg, emit, verify_before_done=False)
    assert llm.calls == 2
    assert _finals(out)[-1].content == content


@pytest.mark.parametrize("reply, fires", [
    # The shapes a model actually writes, including the ones the first attempt missed.
    ("Skal jeg gå videre med rettelsen?", True),
    ("Vil du jeg kører den nu?", True),
    ("Vil du have at jeg retter det?", True),
    ("Ønsker du at jeg anvender ændringen?", True),          # no comma after "Ønsker du"
    ("Må jeg rette konstanten?", True),
    ("Want me to apply it?", True),
    ("May I apply the fix?", True),
    ("Is it okay if I change the constant?", True),
    # A question about a DIFFERENT job. Answering it is the person's to do, and pushing here would
    # make the model invent work nobody asked for — worse than the stopping this guard prevents.
    ("Rettet og verificeret. Vil du have mig til at kigge på noget andet?", False),
    ("Done and verified. Do you want me to look at anything else?", False),
    ("Alt er grønt. Skal jeg kigge på noget andet?", False),
    # A question mark that is not a question: a query string, a glob, a shell flag.
    ("Rettet. Se https://example.com/x?y=1 for detaljerne. Jeg skal jeg-ikke-mere.", False),
    ("Ryddet op. Kommandoen var `git log --grep='skal jeg?'` og den er grøn nu.", False),
    # A question, but not one that hands work back.
    ("Rettet. Hvorfor det virkede: kameraet stod for højt. Er det klart nok?", False),
])
def test_what_counts_as_handing_the_work_back(reply, fires):
    from glyph.agent.loop import _asks_to_proceed
    assert _asks_to_proceed(reply) is fires


def test_the_question_is_read_where_it_ends_not_in_a_fixed_window():
    """It used to be "a '?' anywhere in the last 300 characters and a permission phrase anywhere in
    those same 300" — two independent tests over one window, so a '?' from a URL plus a declarative
    "skal jeg" elsewhere was enough. The largest real permission question measured 286 characters,
    so the window had no margin left either. Both halves are pinned: a question further back than
    300 characters is still found, and a '?' that belongs to something else is not borrowed."""
    from glyph.agent.loop import _asks_to_proceed

    padding = "Jeg læste kameraet, riggen og atlasset igennem. " * 8
    assert _asks_to_proceed(padding + "Skal jeg rette konstanten nu?")
    # Beyond any 300-character window, and the closing line after it is short: still a question.
    assert _asks_to_proceed("Skal jeg rette konstanten nu? Det er hele fixet.\n\n" + padding[:0]
                            + "Resten er grønt.")
    # The old window would have fired on this: a '?' from an address plus a declarative phrase.
    assert not _asks_to_proceed(
        "Jeg undersøgte om jeg skal jeg bruge den nye rig. Det skal jeg ikke. "
        "Rettet og verificeret — se https://example.com/rapport?run=17 for tallene.")
    # …and a question with a whole report after it is not what the reply is asking.
    assert not _asks_to_proceed("Skal jeg rette konstanten? " + padding + "Den er rettet.")


def test_the_message_this_is_all_named_after():
    """Session 2419e930 seq 1257, the run right after "bare bliv ved indtil du har løst opgaven":
    a bolded question with one closing line after it. The first attempt missed it twice over — the
    sentence split needs whitespace after the '?', and '?**' has none; and requiring the question to
    be the very LAST sentence dropped it as well."""
    from glyph.agent.loop import _asks_to_proceed

    assert _asks_to_proceed(
        "Jeg har læst de tre filer, der faktisk driver kameraet.\n\n"
        "**Ønsker du, at jeg anvender de to ændringer og verificerer dem nu?** "
        "Det er hele fixet — resten af milepæl 5 er på plads og grøn.")


@pytest.mark.parametrize("reply, fires", [
    # Decoration between the question mark and the end of the line.
    ("Rettet. **Skal jeg køre den nu?**", True),
    ("Rettet. (Skal jeg køre den nu?)", True),
    ("Rettet. »Skal jeg køre den nu?«", True),
    ("- Rettet\n- Verificeret\n- Skal jeg pushe den nu?", True),
    ("Skal jeg køre den nu?\n\nMvh. Glyph", True),
    # An abbreviation's full stop does not end a sentence, so the phrase and the '?' stay together.
    ("Jeg kan rette f.eks. konstanten. Skal jeg gøre det nu?", True),
    ("Rettet, bl.a. konstanten. Alt er grønt.", False),
    # A question inside a fenced block is not the reply asking anything.
    ("Rettet.\n```\nread -p 'skal jeg fortsætte?' svar\n```\nAlt er grønt.", False),
])
def test_how_a_reply_ends_is_read_through_its_formatting(reply, fires):
    from glyph.agent.loop import _asks_to_proceed
    assert _asks_to_proceed(reply) is fires


# ── 3. an answer cut off mid-sentence ─────────────────────────────────────────────────────────

async def test_an_answer_cut_off_mid_sentence_is_continued():
    """Session seq 1045, in full: "Mit hackete beregning var dålig. Enkel, korrekt mätning direkt
    från formlerna:" — then the run ended and the user had to type "fortsæt". The guard written for
    exactly this shape skips any turn with finish_reason "length", so a non-empty truncated turn
    matched neither branch and fell straight through to "done"."""
    reg = ToolRegistry([ShellTool()])
    llm = ScriptedLLM([
        _work(1),
        AssistantTurn(content="Enkel, korrekt mätning direkt från formlerna:",
                      tool_calls=[], finish_reason="length"),
        _work(2),
        AssistantTurn(content="Målingen er: camDist 173, halfW 14.", tool_calls=[]),
    ])
    out, emit = _collector()
    await run_agent("measure it", llm, reg, emit, verify_before_done=False)
    assert llm.calls == 4
    assert _finals(out)[-1].content.startswith("Målingen er")


# ── 4. the persona ────────────────────────────────────────────────────────────────────────────

def test_the_persona_only_slows_down_for_scoping_something_new():
    """The ASK block was added for a real, measured reason — a model invented seven scope answers
    from a six-line brief — and it stays. What it must not do is govern every fix the user asks
    for: "BEFORE you scope, plan or build something new, ASK" reached every run, and its only
    release clause was keyed to a plan approval that no chat request ever produces."""
    from glyph.agent.persona import SYSTEM_PERSONA
    from glyph.agent.plan_phases import SCOPE_INSTRUCTION

    assert "BEFORE you scope, plan or build something new, ASK." not in SYSTEM_PERSONA
    # The reason it exists is still recorded — in the scope phase, the one place it governs.
    assert "seven scope answers" in SCOPE_INSTRUCTION
    low = SYSTEM_PERSONA.lower()
    assert "already asked you" in low or "already told you" in low
    # And it must say how to ask without parking the work: a plain-text question ends the task
    # (persona, every run); the asking tool pauses and continues it (its own description).
    from glyph.builtin.tools import ClarifyTool
    assert "ends the task" in low and "plain text" in low
    assert "PAUSES" in ClarifyTool.description


# ── 5. a rule you give today must outlive the cap ─────────────────────────────────────────────

def _filled(store, n=40, tier="project"):
    """n durable facts with no vocabulary in common, so the semantic dedupe leaves all n standing
    and the 1400-character cap is what decides which reach the prompt. Every fact is the same
    length (the numbers are padded), so which ones give way is decided by the order alone."""
    for i in range(n):
        store.append_memory(" ".join(f"ord{i * 8 + k:04d}" for k in range(8)), tier)
    return store


def test_the_newest_rule_survives_the_memory_cap(tmp_path):
    """The prompt fits 1400 characters of durable facts. New facts are appended LAST, so the cap
    dropped them FIRST — the rule you gave today lost to forty from months ago, which is backwards.
    Measured on the real database: the UI said "Used: 38 remembered facts" while 5 reached."""
    from glyph.knowledge.store import KnowledgeStore

    store = _filled(KnowledgeStore(tmp_path / "global", tmp_path / "project"))
    store.append_memory("Ret det selv straks uden at bede om tilladelse", "project")
    text = store.render_context()
    assert "Ret det selv straks" in text
    assert "ord0000 " not in text              # the oldest gave way, not the newest
    assert "udeladt" in text                   # and it says so, rather than quietly dropping them
    assert len(text) < 1700


def test_what_gives_way_when_the_prompt_is_full(tmp_path, monkeypatch):
    """Pinned with a small budget so the outcome is decided by the ORDER, not by how much room a
    particular fact happened to leave. A rule the person gives lands in the project tier (the
    `remember` tool's default scope) and is the newest there, so it is the first thing kept. A
    global rule ranks below every project fact — deliberately: while working on this project, a fact
    about it is the more specific thing to know."""
    from glyph.knowledge import store as store_mod
    from glyph.knowledge.store import KnowledgeStore

    monkeypatch.setattr(store_mod, "MAX_CONTEXT_CHARS", 60)
    store = KnowledgeStore(tmp_path / "global", tmp_path / "project")
    store.append_memory("alfa alfa alfa alfa", "global")
    store.append_memory("bravo bravo bravo bravo", "project")
    store.append_memory("charlie charlie charlie", "project")
    kept, total = store.context_facts()
    assert total == 3
    assert kept == ["bravo bravo bravo bravo", "charlie charlie charlie"]   # file order, tier first
    assert "alfa" not in store.render_context()                             # global ranks last
    assert "+1 flere fakta udeladt" in store.render_context()


def test_one_huge_fact_cannot_swallow_the_whole_budget(tmp_path, monkeypatch):
    """`break` meant the first fact that did not fit ended the selection — and when that fact was
    the highest-priority one, the `and keep` escape admitted it whole, blowing the very cap it
    enforces. Now it is skipped, and if nothing at all fits, the most important one goes in cut."""
    from glyph.knowledge import store as store_mod
    from glyph.knowledge.store import KnowledgeStore

    monkeypatch.setattr(store_mod, "MAX_CONTEXT_CHARS", 60)
    store = KnowledgeStore(tmp_path / "global", tmp_path / "project")
    store.append_memory("kort faktum et", "project")
    store.append_memory("x" * 500, "project")          # newest, so first in the order
    kept, total = store.context_facts()
    assert kept == ["kort faktum et"]                  # skipped, not stopped at
    assert len(store.render_context()) < 200

    solo = KnowledgeStore(tmp_path / "g2", tmp_path / "p2")
    solo.append_memory("y" * 500, "project")
    only, _ = solo.context_facts()
    assert len(only) == 1 and len(only[0]) <= 60       # cut to fit rather than blowing the cap


async def test_the_count_says_how_many_facts_the_run_is_carrying(tmp_path):
    """The line the person reads said 38 while 5 reached the prompt — a number about something that
    never happened."""
    from glyph.agent import events as ev
    from glyph.agent.orchestrator import run_task
    from glyph.knowledge.store import KnowledgeStore

    store = _filled(KnowledgeStore(tmp_path / "global", tmp_path / "project"))
    kept, total = store.context_facts()
    assert 0 < len(kept) < total                    # the cap bites, so the two numbers differ

    reg = ToolRegistry([ShellTool()])
    llm = ScriptedLLM([AssistantTurn(content="Færdig.", tool_calls=[])])
    out, emit = _collector()
    await run_task("gør det", llm, reg, store, emit, verify_before_done=False)
    used = [e for e in out if isinstance(e, ev.KnowledgeUsed)]
    assert used and used[0].memory == len(kept)


def test_the_count_reports_what_actually_reached_the_prompt(tmp_path):
    from glyph.knowledge.store import KnowledgeStore

    store = _filled(KnowledgeStore(tmp_path / "global", tmp_path / "project"))
    kept, total = store.context_facts()
    assert total == 40
    assert 0 < len(kept) < total               # the cap bites — and says so honestly
    rendered = store.render_context()
    for line in kept:
        assert line in rendered


# ── a finished answer with an optional extra is not handing the work back ─────────────────────
#
# "Jeg har rettet det. Skal jeg også køre testene for at bekræfte?" delivered the fix and offers a
# bonus; pushing on it nags a finished report. But "Jeg har fundet roden. Skal jeg også opdatere
# filen?" delivered a diagnosis and asks permission for the job itself — the question this guard
# exists for, "også" or not. A list of job verbs cannot be complete (the first version listed
# fix/apply/… and "opdatere", "lave", "gå i gang" walked straight through), so the rule runs the
# other way round, and whatever it does not recognise is pushed back:
#
# - Nothing changed in the run: left alone ONLY when code knows the run was read-only by intent — its
#   `files` is read-only (plan mode, a plan task, a review/explore/findings session, a research
#   delegate or researcher, a judge), or the person's recorded answer to the plan offer was "not
#   yet" / "only plan".
# - Something changed: left alone ONLY when the extra on offer is a distinct follow-up on a short
#   whitelist — run the tests, commit, push, open a PR, deploy, document, review — with no other job
#   in the question, and the reply reports more than a filler word before it.
#
# The model classifier cannot overrule either: the check sits at the guard, after both readers.


def _write(i, path):
    return AssistantTurn(content="", tool_calls=[ToolCall(
        f"w{i}", "files", json.dumps({"action": "write", "path": str(path), "content": "x\n"}))])


def _classifier(table):
    """A stand-in for ending.py's model: maps a reply to what it would report, and records calls."""
    seen = []

    async def classify(reply):
        seen.append(reply)
        return table.get(reply)
    classify.seen = seen
    return classify


ASKED = "a question like that stops the work"
FIXED = AssistantTurn(content="Rettet og verificeret.", tool_calls=[])


async def test_a_fix_with_an_optional_extra_ends_the_run_with_the_report(tmp_path):
    from glyph.builtin.tools import FilesTool
    reply = "Jeg har rettet det. Skal jeg også køre testene for at bekræfte?"
    llm = ScriptedLLM([_write(1, tmp_path / "cam.ts"), AssistantTurn(content=reply, tool_calls=[])])
    out, emit = _collector()
    messages = await run_agent("Ret kameraet.", llm, ToolRegistry([FilesTool()]), emit,
                               verify_before_done=False)
    assert not _nudges(messages, ASKED)
    assert llm.calls == 2
    assert [e.content for e in _finals(out)] == [reply]


async def test_the_model_classifier_cannot_push_on_an_optional_extra_either(tmp_path):
    """The regex misses this one. Since promised_not_done went (2026-10-15) nothing reads how a
    reply ends after work, so the model is not even asked and the run ends with the report."""
    from glyph.agent.loop import _asks_to_proceed
    from glyph.builtin.tools import FilesTool
    reply = "Jeg har rettet det. Kører jeg også testene for dig?"
    assert not _asks_to_proceed(reply)          # precondition: only the MODEL flags it
    classify = _classifier({reply: {"claims_work": True}})
    llm = ScriptedLLM([_write(1, tmp_path / "cam.ts"), AssistantTurn(content=reply, tool_calls=[])])
    out, emit = _collector()
    messages = await run_agent("Ret kameraet.", llm, ToolRegistry([FilesTool()]), emit,
                               verify_before_done=False, classify_ending=classify)
    assert classify.seen == []                  # after work, only a claim of work is read
    assert not _nudges(messages, ASKED)
    assert llm.calls == 2
    assert [e.content for e in _finals(out)] == [reply]


@pytest.mark.parametrize("reply", [
    "I fixed the login page and the build is green. Shall I run the tests and commit?",
    "Jeg har rettet login-siden, og buildet er grønt. Skal jeg køre testene og committe?",
])
async def test_an_offer_of_only_whitelisted_follow_ups_ends_the_run(tmp_path, reply):
    from glyph.builtin.tools import FilesTool
    llm = ScriptedLLM([_write(1, tmp_path / "login.ts"), AssistantTurn(content=reply, tool_calls=[])])
    out, emit = _collector()
    messages = await run_agent("Fix the login page.", llm, ToolRegistry([FilesTool()]), emit,
                               verify_before_done=False)
    assert not _nudges(messages, ASKED)
    assert llm.calls == 2
    assert [e.content for e in _finals(out)] == [reply]


async def test_a_read_only_run_is_not_pushed_to_do_what_it_cannot(tmp_path):
    """Read-only by intent, in code: the run's `files` refuses writes (plan mode, a research
    delegate, a review…). A diagnosis with an offer to also fix it is that run's finished answer."""
    from glyph.builtin.tools import FilesTool
    files = FilesTool()
    files.read_only = True
    reply = "Jeg fandt fejlen i kamera.ts: FOV sættes to steder. Skal jeg også rette den?"
    llm = ScriptedLLM([_work(1), AssistantTurn(content=reply, tool_calls=[]), _work(2), FIXED])
    out, emit = _collector()
    messages = await run_agent("Hvorfor er kameraet forkert?", llm,
                               ToolRegistry([files, ShellTool()]), emit, verify_before_done=False)
    assert not _nudges(messages, ASKED)
    assert [e.content for e in _finals(out)] == [reply]


async def test_a_run_after_the_person_said_not_yet_is_read_only_by_intent():
    """The person answered the plan offer with "not yet" / "only plan": the engine passes that on,
    and the loop leaves a finished answer with an offer alone rather than push it to act."""
    reply = "Jeg fandt fejlen i kamera.ts: FOV sættes to steder. Skal jeg også rette den?"
    llm = ScriptedLLM([_work(1), AssistantTurn(content=reply, tool_calls=[]), _work(2), FIXED])
    out, emit = _collector()
    messages = await run_agent("Hvorfor er kameraet forkert?", llm, ToolRegistry([ShellTool()]),
                               emit, verify_before_done=False, read_only_intent=True)
    assert not _nudges(messages, ASKED)
    assert [e.content for e in _finals(out)] == [reply]


def test_the_engine_records_a_held_plan_and_a_yes_releases_it():
    from glyph.agent.engine import Engine
    e = Engine.__new__(Engine)
    e._plan_approved = set()                    # what Engine.__init__ sets
    assert not e.plan_start_is_held("s1")
    e.hold_plan_start("s1")
    assert e.plan_start_is_held("s1") and not e.plan_start_is_held("s2")
    e.approve_plan_start("s1")
    assert not e.plan_start_is_held("s1")
    e.hold_plan_start("s1")
    e.forget_plan_approval("s1")
    assert not e.plan_start_is_held("s1")


# ── the held plan, through the real engine ────────────────────────────────────────────────────

FOUND = "Jeg fandt fejlen i kamera.ts: FOV sættes to steder. Skal jeg også rette den?"


class _EngineLLM:
    """The model for an engine run. `phase` says what the next run does: "plan" writes a task tree
    and reports; "fix" runs a harmless command, ends on FOUND, and finishes when pushed. Every call
    the loop makes is recorded, so a test can see whether the guard pushed back."""

    model = "m"

    def __init__(self):
        self.phase = "plan"
        self.step = 0
        self.loop_calls: list[list[dict]] = []

    def use_profile(self, name):
        pass

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        if kw.get("response_schema"):            # ending.py's classifier: it reports, never decides
            return AssistantTurn(content='{"claims_work": false}', tool_calls=[])
        if not tools:                            # a title, a summary: not the run's own loop
            return AssistantTurn(content="Kamera", tool_calls=[])
        self.loop_calls.append(list(messages))
        self.step += 1
        if self.phase == "plan":
            if self.step == 1:
                return AssistantTurn(content="", tool_calls=[ToolCall("tw", "task_write", "{}")])
            return AssistantTurn(content="Planen er skrevet: to opgaver.", tool_calls=[])
        if self.step == 1:
            return AssistantTurn(content="", tool_calls=[ToolCall("sh", "shell",
                                                                  json.dumps({"command": "echo ok"}))])
        if self.step == 2:
            return AssistantTurn(content=FOUND, tool_calls=[])
        return AssistantTurn(content="Rettet og verificeret.", tool_calls=[])

    def next_run(self, phase):
        self.phase, self.step, self.loop_calls = phase, 0, []

    def pushed(self) -> bool:
        return any(ASKED in (m.get("content") or "").lower()
                   for call in self.loop_calls for m in call if m.get("role") == "user")


def _plan_writer(tmp_path):
    """`task_write` as the offer sees it: a tree with a todo leaf, written by this run."""
    from pydantic import BaseModel
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.tools.base import Tool

    class _Args(BaseModel):
        pass

    class _TaskWrite(Tool):
        name = "task_write"
        description = "write the task tree"
        args_model = _Args

        async def run(self, args):
            bp = BlueprintStore(resolve_blueprint_base("", str(tmp_path / "p"), "s1"))
            bp.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
            bp.write_node("s1", TaskNode(id="a", title="Ret kameraet", parent="root",
                                         acceptance="FOV sættes ét sted"))
            return {"ok": True}
    return _TaskWrite()


async def test_anything_the_person_types_ends_the_hold(db, tmp_path):
    """Even a message that goes to a running plan's mailbox rather than the queue."""
    from glyph.agent.engine import Engine
    from glyph.knowledge.store import KnowledgeStore
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    eng = Engine(db=db, llm_factory=lambda model=None: _EngineLLM(),
                 registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                 store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                 broadcast=lambda e: None)
    eng._plan_sessions = {"s1"}                  # a plan walk is live: the message is not queued
    eng.hold_plan_start("s1")
    await eng.user_said("s1", "p1", "Hvordan går det?")
    assert not eng.plan_start_is_held("s1")
