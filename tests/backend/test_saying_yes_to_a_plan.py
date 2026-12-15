"""Answering "yes" has to mean yes — and declining must not strand the session.

Measured on a real session: the plan was written, the question was asked, the user answered, and
the run reported "Plan written. Say when you want me to start". Two defects behind that.

1. The answer was matched with `startswith(("y","j","ok","go","start","kør"))`. A Danish user
   saying "Gerne", "Det lyder godt" or "Sure" is told they said no — and the ONE thing a person
   does at that moment is answer in their own words.

2. Declining did `return` from inside `_run`, and `_finish_run` — the tail that sets the session
   status back — sits AFTER the try/finally. So the session was left `running` for ever: the Run
   plan button stayed disabled and there was no way back from inside the app. Same shape as the
   `_plan_sessions` leak: a tail that an early return can skip.
"""
import pytest

from glyph.agent.engine import wants_to_start


def test_the_obvious_yeses():
    for a in ("yes", "Yes please", "ja", "Ja tak", "JA!", "ok", "okay", "go", "go ahead",
              "start", "Start nu", "kør", "Kør i gang", "sure", "yep", "gerne", "Gerne!",
              "ja det må du gerne", "do it", "værsgo", "fyr løs"):
        assert wants_to_start(a) is True, f"{a!r} is a yes"


def test_the_obvious_noes():
    for a in ("no", "nej", "ikke endnu", "not yet", "vent", "wait", "hold on", "stop",
              "nej tak", "lad os vente", ""):
        assert wants_to_start(a) is False, f"{a!r} is not a yes"


def test_a_change_request_is_not_a_yes():
    """"Yes, but change task 3 first" is a conversation, not a go — and starting on it would run
    the plan they just asked to change."""
    for a in ("ja, men ret opgave 3 først", "yes but drop the last task",
              "ja - dog skal vi lige ændre rækkefølgen"):
        assert wants_to_start(a) is False, f"{a!r} asks for a change"


def test_nobody_there_means_go():
    """A gate that cannot reach anybody is a stall, not a gate."""
    assert wants_to_start(None) is True


def test_the_run_tail_is_not_skipped_when_the_answer_is_no():
    """`_finish_run` sets the session status back, and it sits after the try/finally — so a `return`
    in the offer branch left the session `running` with the Run plan button dead."""
    import inspect
    import re
    from glyph.agent.engine import Engine

    src = inspect.getsource(Engine._run)
    offer = src[src.index("Shall I start on it?"):]
    offer = offer[:offer.index("finally:")]
    assert not re.search(r"^\s+return\s*$", offer, re.M), \
        "the offer branch must fall through to the run tail, never return past it"


# ── Every way a person answers "Shall I start on it?" ─────────────────────────────────────────
#
# The rule: when unclear, do not start. Not starting costs one more word from the person ("start");
# starting a multi-day build on a plan they said not to start costs the plan. So an answer is a go
# only when it says go and says nothing that holds it back — a refusal, a deferral, a restriction,
# a hedge or a question anywhere in it overrides every acceptance path.
#
# The defect this table exists for: Danish negates AFTER the verb. "Start ikke noget endnu" ("don't
# start anything yet") opens with "start", which is itself a yes, and the prefix shortcut returned
# True before any refusal word was looked at.

START_ANSWERS = [
    # ── yes ──
    ("Yes, start now", True, "yes (the offer's own button)"),
    ("yes", True, "yes"),
    ("Yes please, go", True, "yes"),
    ("Sure, start it", True, "yes"),
    ("Start the plan", True, "yes"),
    ("go ahead", True, "yes"),
    ("ja", True, "yes"),
    ("Ja tak, kør bare", True, "yes"),
    ("Start nu", True, "yes"),
    ("Sæt i gang", True, "yes"),
    ("Gerne!", True, "yes"),
    ("ja det må du gerne", True, "yes"),
    ("Ja tak, det ser rigtig godt ud, kør bare på", True, "yes (long, yes first)"),
    ("Ja, ingen ændringer, kør", True, "yes"),
    ("No problem, go ahead", True, "yes (an affirming idiom)"),
    ("Hvorfor ikke, kør", True, "yes (an affirming idiom)"),
    # ── no ──
    ("Not yet", False, "no (the offer's own button)"),
    ("no", False, "no"),
    ("nej", False, "no"),
    ("Nej tak", False, "no"),
    ("Nope", False, "no"),
    ("Ikke nu", False, "no"),
    ("stop", False, "no"),
    # ── postpositive negation ──
    ("Start ikke noget endnu", False, "postpositive negation"),
    ("Start ikke", False, "postpositive negation"),
    ("Start ikke endnu", False, "postpositive negation"),
    ("Kør ikke", False, "postpositive negation"),
    ("Kør ikke planen endnu", False, "postpositive negation"),
    ("Start den ikke før i morgen", False, "postpositive negation"),
    ("Nej — start ikke noget", False, "postpositive negation"),
    ("Don't start yet", False, "negation"),
    ("Don’t start anything", False, "negation (typographic apostrophe)"),
    ("Do not start", False, "negation"),
    ("dont start", False, "negation"),
    # ── not yet / later ──
    ("ikke endnu", False, "not yet"),
    ("vent", False, "not yet"),
    ("wait", False, "not yet"),
    ("hold on", False, "not yet"),
    ("Start later", False, "not yet"),
    ("Start senere", False, "not yet"),
    ("Start i morgen", False, "not yet"),
    ("Start tomorrow", False, "not yet"),
    ("Vent lidt med at starte", False, "not yet"),
    # ── only plan ──
    ("Kun planlæg", False, "only plan"),
    ("Bare planlæg det, start ikke", False, "only plan"),
    ("Nej — start ikke noget, kun planlæg", False, "only plan"),
    ("Ja, bare planlæg", False, "only plan"),
    ("only plan", False, "only plan"),
    ("Yes, just plan it for now", False, "only plan"),
    ("Just the plan for now", False, "only plan"),
    ("Yes, only the first two tasks", False, "a restriction is a change"),
    # ── yes, but don't start ──
    ("yes, but don't start", False, "mixed"),
    ("Ja, men start ikke endnu", False, "mixed"),
    ("Ja, start ikke endnu", False, "mixed (no conjunction)"),
    ("Yes — don't start yet though", False, "mixed"),
    ("Ok, not now", False, "mixed"),
    ("Ja tak — vent lidt", False, "mixed"),
    ("Sounds good, but wait", False, "mixed"),
    # ── unclear → do not start ──
    ("Hmm", False, "unclear"),
    ("måske", False, "unclear"),
    ("ok måske", False, "unclear (a hedge after a yes)"),
    ("Maybe, go", False, "unclear"),
    ("Start?", False, "unclear (a question)"),
    ("Can you start with task 2?", False, "unclear (a question)"),
    ("Hvad tror du?", False, "unclear (a question)"),
    # ── final review I2: still started on c33f9bde and 17364780 ──
    ("Start ik", False, "negation (colloquial 'ik')"),
    ("Kør ik", False, "negation (colloquial 'ik')"),
    ("Start i næste uge", False, "not yet (a time)"),
    ("Start on Monday", False, "not yet (a time)"),
    ("Start after lunch", False, "not yet (a time)"),
    ("Start tonight", False, "not yet (a time)"),
    ("Start efter frokost", False, "not yet (a time)"),
    ("Start når jeg er tilbage", False, "not yet (a time)"),
    ("Start it in an hour", False, "not yet (a time)"),
    ("Start kl. 14", False, "not yet (a time)"),
    ("Kør på fredag", False, "not yet (a time)"),
    ("Start this weekend", False, "not yet (a time)"),
    ("Scrap it and start over", False, "discard"),
    ("Cancel it, start over", False, "discard"),
    ("Annuller, start forfra", False, "discard"),
    ("Start again with a different plan", False, "discard"),
    ("Ingen start", False, "refusal"),
    ("Start ingenting", False, "refusal"),
    # ── final review M1: clear yeses the first fix read as a no ──
    ("Ja, kør. Jeg har ikke flere ændringer", True, "yes (M1)"),
    ("Yes, no need to change anything", True, "yes (M1)"),
    ("Sure, start it now. Not a problem.", True, "yes (M1)"),
    ("Start it, I can't wait", True, "yes (M1)"),
    ("Flot planlægning, kør!", True, "yes (M1)"),
    ("Just do it", True, "yes (M1)"),
    ("Ja, ingen ændringer, kør", True, "yes ('ingen' in an affirming idiom)"),
    ("Go on", True, "yes"),
]


@pytest.mark.parametrize("answer, go, kind", START_ANSWERS,
                         ids=[f"{k}: {a}" for a, _, k in START_ANSWERS])
def test_every_way_of_answering_the_offer(answer, go, kind):
    assert wants_to_start(answer) is go, f"{answer!r} ({kind}) must read as {'go' if go else 'not go'}"


def test_a_postpositive_no_is_still_a_no():
    """The exact sentences from the finding, pinned on their own so the table can't lose them."""
    for a in ("Start ikke noget endnu", "Start ikke", "Nej — start ikke noget",
              "Nej — start ikke noget, kun planlæg", "Bare planlæg det, start ikke"):
        assert wants_to_start(a) is False, f"{a!r} says do not start"
    # …without making "start" itself suspicious.
    assert wants_to_start("start") is True
    assert wants_to_start("Start nu") is True
