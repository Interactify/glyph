"""`found_by` records WHO found a proposal — a tool, an audit rule, a model, or a person."""
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.improve.audit import audit_seo
from glyph.improve.scan import _proposal_id  # noqa: F401  (module import proves the tagging compiles)


def test_round_trips_through_the_store(tmp_path):
    p = Proposal(id="a", category="design", area="db", title="t", rationale="r", planned_change="c",
                 tier="subjective", source={}, est_risk="low", status="proposed", found_by="model")
    store = ProposalStore(str(tmp_path))
    store.save([p])
    assert store.load()[0].found_by == "model"


def test_a_proposal_written_before_the_field_existed_reads_as_unknown():
    assert Proposal.from_dict({"id": "a", "category": "design", "area": "", "title": "t",
                               "rationale": "", "planned_change": "", "tier": "subjective",
                               "source": {}, "est_risk": "low", "status": "proposed"}).found_by == ""


def test_the_live_site_audit_marks_itself_as_an_audit():
    props = audit_seo({"title": "", "meta": {}, "lang": "", "h1_count": 0, "og": {}}, "/")
    assert props and all(p.found_by == "audit" for p in props)


def test_the_two_axes_are_independent():
    # a health audit finding and a design opinion are BOTH the subjective tier — which is exactly why
    # tier could not tell them apart and found_by has to
    audit = audit_seo({"title": "", "meta": {}, "lang": "x", "h1_count": 1, "og": {"a": 1}}, "/")[0]
    assert audit.tier == "subjective" and audit.found_by == "audit"
