"""It did not ask. It invented, and then stamped the inventions authoritative.

Measured against the live model with the real system prompt and the real 33 tool schemas, given a
realistic six-line project spec: SEVEN `scope_set` calls and ZERO `clarify`. It invented the stack
("Node.js + Express, SQLite, vanilla JS SPA"), the design, the success criteria and the scope
boundaries ("No real payment processing", "No email/SMS in v1"). Those answers then feed `brief`,
which every later task receives under "PROJECT BRIEF — authoritative facts ... Build from THESE" —
so a guess made in the first minute governs a multi-day run.

History says the same: of 42 ordinary chat sessions, exactly one ever asked a question off its own
bat. The tool was there the whole time; nothing told it to reach for it.

The user's rule, in their words: scoping is a conversation, and once they have approved it, it
decides for itself. So this is about what happens BEFORE the work starts, and nothing else."""
import pytest

from glyph.agent.persona import SYSTEM_PERSONA
from glyph.agent.plan_phases import SCOPE_INSTRUCTION

# The detailed scoping rules used to sit in the persona and reach every run, a fix as much as a new
# project. They are the scope phase's own instruction now (phase 1, "the persona on a budget"); the
# persona keeps the one sentence that says scoping is where to be slow.


def test_the_persona_tells_it_to_ask_before_it_scopes():
    low = SYSTEM_PERSONA.lower()
    # The persona is shared by runs with different tools, so it names no asking tool; the scope
    # phase, which always has `clarify`, names it.
    assert "`clarify`" in SCOPE_INSTRUCTION
    # the instruction has to be about asking FIRST, not only about being blocked
    assert "scoping something new is the one place to be slow" in low and "ask until" in low
    assert "never assume" in SCOPE_INSTRUCTION.lower()


def test_it_is_told_not_to_record_an_answer_it_was_not_given():
    """The specific failure: seven scope_set calls carrying answers the user never gave. Recording a
    guess is worse than leaving the dimension empty, because the brief presents it as fact."""
    low = SCOPE_INSTRUCTION.lower()
    assert "scope_set" in low
    assert any(p in low for p in ("did not give", "have not given", "has not given",
                                 "never gave", "not been given")), SCOPE_INSTRUCTION


def test_it_is_told_to_ask_one_at_a_time_with_options():
    """A wall of eight questions is a form. One at a time with clickable choices is a conversation —
    and the live model already does this well when it asks at all: three clarify calls with options
    and multi:true on a vague request."""
    assert "ONE question at a time" in SCOPE_INSTRUCTION
    assert "options" in SCOPE_INSTRUCTION and "multi" in SCOPE_INSTRUCTION


def test_it_is_told_to_ask_before_writing_the_plan():
    """The user's second gate: nothing is planned or built on a guess. The scope phase checks its
    understanding back (unless the person already confirmed it) and STOPs. Whether to plan and when
    to run is not a question the model decides to ask: the person asks (`plan_project`), confirms the
    requirements (`scope_confirm`) and starts the run (`plan_run`) — each gated in code."""
    low = SCOPE_INSTRUCTION.lower()
    assert "check with `clarify`" in low
    assert "do not write components or a task tree" in low and "stop" in low
