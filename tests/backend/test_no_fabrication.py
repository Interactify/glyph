"""Glyph builds features on a REAL business's live site. One line runs through everything it writes:

  * ARCHETYPES are fine — "for a hairdresser we usually…", "for an online shop…". They describe how the
    team works, name nobody, and are honest content in their own right.
  * SPEAKING FOR A REAL CLIENT is never fine — testimonials, quotes, client names or logos, ratings,
    awards, press mentions, or figures presented as results achieved for a named customer. An invented
    one is a false claim about real people; a real one Glyph wasn't given is the client's to publish.

From the user, reviewing their own charter: "case studies … skal ikke tage udgangspunkt i rigtige
kunder - for vi respekterer deres privathed, men i en overordnet beskrivelse af en type af kunde."
"""
from glyph.improve.dispatch import _initiative_directive
from glyph.improve.initiatives import _SYSTEM as FINDER_SYSTEM

_REAL_CLIENT_CLAIMS = ["testimonial", "logo", "review", "award", "press", "quote"]


def _build_directive(**source):
    return _initiative_directive({"title": "Add example work", "rationale": "r",
                                  "planned_change": "p", "source": source}, "initiative/abc")


# --- what may never be written ---------------------------------------------------------------------

def test_the_finder_will_not_propose_speaking_for_a_real_client():
    s = FINDER_SYSTEM.lower()
    assert "never speak for a real client" in s
    for word in _REAL_CLIENT_CLAIMS:
        assert word in s, word
    assert "false claim about real people" in s


def test_the_builder_will_not_speak_for_a_real_client():
    d = _build_directive().lower()
    assert "never speak for a real client" in d
    for word in _REAL_CLIENT_CLAIMS:
        assert word in d, word


# --- what IS welcome, in archetype form ------------------------------------------------------------

def test_the_finder_may_propose_case_studies_as_archetypes():
    """It should NOT be scared off example work — only off naming real customers."""
    s = FINDER_SYSTEM
    assert "Case studies and example work ARE welcome" in s
    assert "ARCHETYPES" in s
    assert "for a hairdresser" in s                     # a customer KIND, not a customer


def test_the_builder_writes_case_studies_as_archetypes():
    d = _build_directive()
    assert "ARE allowed" in d and "ARCHETYPES" in d
    assert "for a car dealer" in d
    assert "no named or identifiable client" in d
    assert "no figure presented as an achieved result" in d
    assert "not specific engagements" in d              # the page must say so itself


def test_a_gauntlet_round_directive_is_unaffected():
    """The round directive is a different branch — it must stay focused on the critic's one gap."""
    d = _initiative_directive({"title": "x", "source": {"gauntlet_gap": "Make the CTA dominant."}},
                              "initiative/abc")
    assert "Make the CTA dominant." in d
    assert "EXISTING git branch" in d


# --- the CHARTER generator: the root of the chain --------------------------------------------------
# The charter is executed autonomously, so whatever it ASKS FOR may be built and shipped without a
# human writing a word. Guarding only the finder and the builder wasn't enough: the charter that
# started all this was itself written by Glyph, and it asked for "deepen portfolio case studies with
# measurable outcomes" — which pushes every later step toward inventing clients however well-guarded.

def test_the_charter_generator_carries_the_content_rule():
    from glyph.steward.charter import charter_instructions
    s = charter_instructions()
    assert "CONTENT RULE" in s
    assert "executed autonomously" in s
    for word in ("testimonial", "logo", "quote", "review", "rating", "award", "press"):
        assert word in s.lower(), word


def test_the_charter_generator_still_invites_archetypes():
    from glyph.steward.charter import charter_instructions
    s = charter_instructions()
    assert "ARCHETYPES" in s
    assert "hairdresser" in s
    assert "archetype-based" in s          # and must say so in the charter it writes


def test_the_charter_generator_may_not_invent_facts_about_the_business():
    """Not just client claims — founding year, headcount, revenue are equally unverifiable."""
    from glyph.steward.charter import charter_instructions
    s = charter_instructions().lower()
    assert "do not invent facts about the business itself" in s
    for word in ("founding year", "headcount", "revenue"):
        assert word in s, word


def test_the_charter_emit_contract_is_intact():
    """The content rule must not have displaced the delimiters the save hook matches on."""
    from glyph.steward.charter import CHARTER_START, CHARTER_END, charter_instructions, extract_charter
    s = charter_instructions()
    assert CHARTER_START in s and CHARTER_END in s
    assert "ONE question at a time" in s
    assert extract_charter(f"{CHARTER_START}\n# A charter\n{CHARTER_END}") == "# A charter"


def test_the_visual_reviewer_will_not_propose_speaking_for_a_client():
    from glyph.improve.design_review import _SYSTEM
    s = _SYSTEM.lower()
    assert "speaks for an identifiable real customer" in s
    assert "propose the layout, not the claim" in s


def test_every_copy_writing_generator_in_the_chain_is_guarded():
    """A new generator that writes user-facing COPY must carry the rule too — a gate can verify that
    code builds, never that a claim is true or that a client consented."""
    from glyph.steward.charter import charter_instructions
    from glyph.improve.initiatives import _SYSTEM as FINDER
    from glyph.improve.design_review import _SYSTEM as DESIGN
    from glyph.improve.dispatch import _initiative_directive
    from glyph.business.extract import INSTRUCTION as PICTURE_READER
    from glyph.business.ideas import IDEAS_INSTRUCTION
    from glyph.tools.file_ideas import FileIdeasTool
    builder = _initiative_directive({"title": "t", "rationale": "", "planned_change": "", "source": {}}, "b")
    for name, text in (("charter", charter_instructions()), ("finder", FINDER),
                       ("design_review", DESIGN), ("builder", builder),
                       ("business_picture_reader", PICTURE_READER),
                       ("ideas_run", IDEAS_INSTRUCTION), ("file_ideas", FileIdeasTool.description)):
        assert "testimonial" in text.lower(), f"{name} is missing the real-client guard"


def test_the_business_picture_reader_says_only_what_its_source_says():
    """The reading pass writes claims about a real business: nothing about customers, competitors,
    prices or results unless quoted, and people as archetypes only."""
    from glyph.business.extract import INSTRUCTION
    s = INSTRUCTION.lower()
    assert "only what the source says" in s
    for word in ("customers", "competitors", "prices", "results", "archetypes"):
        assert word in s, word
    assert "never name or speak for an identifiable real customer" in s


def test_ideas_are_archetypes_and_never_speak_for_a_real_customer():
    from glyph.business.ideas import IDEAS_INSTRUCTION
    from glyph.tools.file_ideas import FileIdeasTool
    s = IDEAS_INSTRUCTION.lower()
    assert "never name or speak for an identifiable real customer" in s
    assert "archetypes only" in s and "for a hairdresser" in s
    assert "never state a fact about customers, competitors, prices or results without a source" in s
    d = FileIdeasTool.description.lower()
    assert "archetype" in d and "never a named or identifiable real customer" in d


# --- the SECOND CHECK of a finding: part of the chain ----------------------------------------------
# A finding reaches the person's list only after a second model has checked it (phase 6). That judge
# decides what is listed, so it carries the rule too: a finding that asks to speak for a real client
# is refuted there, whoever proposed it.

def test_the_second_check_of_a_finding_carries_the_content_rule():
    from glyph.agent.second_opinion import FINDING_CHECK_INSTRUCTION
    s = FINDING_CHECK_INSTRUCTION.lower()
    assert "never speak for a real client" in s
    for word in _REAL_CLIENT_CLAIMS:
        assert word in s, word
    assert "false claim about real people" in s
    assert "archetypes" in s                              # example work stays available
