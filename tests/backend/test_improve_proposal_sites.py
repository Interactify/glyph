"""A review that opened twenty files and quoted each one arrives on the board as one line.

`source` holds a single {tool, rule_id, file, line, evidence}. Everything else stays in a session
transcript nobody opens again — and when a proposal is promoted to a plan, that one line is all the
plan inherits. Measured on a real board: a true finding ("no repository has CI") carried
`composer.json:37 "phpunit/phpunit": "^9.0"`, a citation that proves nothing, because the finding was
about an ABSENCE and a fact of that shape cannot be cited to a line."""
from glyph.knowledge.improve import Proposal, ProposalStore


def _p(**kw):
    base = {"id": "a", "category": "bugfix", "area": "", "title": "t", "rationale": "r",
            "planned_change": "c", "tier": "verifiable", "est_risk": "low", "source": {}}
    return Proposal(**{**base, **kw})


def test_sites_survive_a_save_and_load(tmp_path):
    s = ProposalStore(str(tmp_path))
    s.save([_p(sites=[{"part": "api", "file": "routes/api.php", "line": 44, "text": "Route::get(...)"}])])
    assert s.load()[0].sites[0]["line"] == 44


def test_a_proposal_written_before_sites_existed_loads_with_none(tmp_path):
    s = ProposalStore(str(tmp_path))
    (tmp_path / "improve").mkdir(parents=True)
    (tmp_path / "improve" / "proposals.json").write_text(
        '{"proposals": [{"id": "a", "category": "bugfix", "area": "", "title": "t",'
        ' "rationale": "r", "planned_change": "c", "tier": "verifiable", "est_risk": "low",'
        ' "source": {}}]}')
    assert s.load()[0].sites == []
