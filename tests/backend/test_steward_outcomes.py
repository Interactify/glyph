from glyph.steward.outcomes import OutcomeStore, outcome_bias
from glyph.improve.prioritize import value_score


def test_store_records_and_persists(tmp_path):
    s = OutcomeStore(str(tmp_path))
    s.record("design", accepted=False)
    s.record("design", accepted=False)
    s.record("security", accepted=True)
    data = OutcomeStore(str(tmp_path)).load()          # reloaded from disk
    assert data["design"] == {"accepted": 0, "rejected": 2}
    assert data["security"] == {"accepted": 1, "rejected": 0}


def test_bias_needs_a_minimum_sample():
    assert outcome_bias({"ui": {"accepted": 1, "rejected": 1}}) == {}        # only 2 decisions → no learning
    b = outcome_bias({"ui": {"accepted": 0, "rejected": 3}})
    assert b["ui"] < 0                                                       # 3 rejects → negative nudge


def test_bias_sign_and_bound():
    b = outcome_bias({"a": {"accepted": 5, "rejected": 0}, "b": {"accepted": 0, "rejected": 5}})
    assert b["a"] == 10 and b["b"] == -10               # weight 20 → ±10 at the extremes


def test_value_score_uses_the_learned_bias_but_what_it_serves_still_dominates():
    p_rejecty = {"area": "src", "category": "design", "tier": "subjective", "source": {"severity": "med"}}
    bias = {"design": -10}
    base = value_score(p_rejecty, 0, None)
    biased = value_score(p_rejecty, 0, bias)
    assert biased == base - 10                          # the learned penalty is applied
    # …but what an item serves (×100 per rank; phase 6 replaced the capability term) still outranks
    # any learned bias
    important = {"area": "src", "category": "design", "tier": "subjective", "source": {"severity": "low"}}
    assert value_score(important, 3, bias) > value_score(p_rejecty, 0, {"design": 10})
