from glyph.improve.gauntlet import (BELOW, MEETS, UNDECIDABLE, build_comparison, next_round,
                                    read_verdict, round_directive)

_OURS = [{"label": "desktop", "data_url": "data:image/png;base64,OURS"}]
_REF = [{"label": "ref", "data_url": "data:image/png;base64,REF"}]


# --- blind A/B: the critic must not be able to tell which candidate is ours ------------------------

def test_comparison_uses_neutral_labels_and_honours_the_order():
    content, ours_label = build_comparison(_OURS, _REF, ours_first=True)
    assert ours_label == "A"
    text = " ".join(c.get("text", "") for c in content if c["type"] == "text")
    assert "Candidate A" in text and "Candidate B" in text
    # nothing in the prompt reveals ownership
    for word in ("ours", "reference", "glyph", "yours", "built"):
        assert word not in text.lower()
    # A is ours, B is the reference, in that order
    urls = [c["image_url"]["url"] for c in content if c["type"] == "image_url"]
    assert urls == ["data:image/png;base64,OURS", "data:image/png;base64,REF"]


def test_comparison_can_put_ours_second():
    content, ours_label = build_comparison(_OURS, _REF, ours_first=False)
    assert ours_label == "B"
    urls = [c["image_url"]["url"] for c in content if c["type"] == "image_url"]
    assert urls == ["data:image/png;base64,REF", "data:image/png;base64,OURS"]


def test_comparison_drops_shots_with_no_image():
    content, _ = build_comparison([{"label": "x"}] + _OURS, _REF, ours_first=True)
    assert len([c for c in content if c["type"] == "image_url"]) == 2


# --- reading the blind verdict back onto our work --------------------------------------------------

def test_our_candidate_winning_meets_the_bar():
    v = read_verdict('{"better":"A","largest_gap":"","notes":"cleaner hierarchy"}', ours_label="A")
    assert v["verdict"] == MEETS


def test_a_tie_meets_the_bar():
    """Parity is the goal — demanding we BEAT our own benchmark would never terminate."""
    v = read_verdict('{"better":"tie","largest_gap":"x"}', ours_label="A")
    assert v["verdict"] == MEETS


def test_reference_winning_is_below_bar_and_carries_the_gap():
    v = read_verdict('{"better":"B","largest_gap":"the primary CTA is not visually dominant"}',
                     ours_label="A")
    assert v["verdict"] == BELOW
    assert v["gap"] == "the primary CTA is not visually dominant"


def test_unparseable_or_gapless_answers_are_undecidable_not_failures():
    assert read_verdict("the left one I think", "A")["verdict"] == UNDECIDABLE
    assert read_verdict('{"better":"maybe"}', "A")["verdict"] == UNDECIDABLE
    # preferred the reference but named no gap → nothing to act on
    assert read_verdict('{"better":"B","largest_gap":"  "}', "A")["verdict"] == UNDECIDABLE


# --- the BOUNDARY, in code -------------------------------------------------------------------------

def test_meeting_the_bar_accepts():
    d = next_round({"rounds": 0}, {"verdict": MEETS, "reason": "parity"}, max_rounds=3)
    assert d["action"] == "accept"


def test_undecidable_accepts_and_never_burns_rounds():
    d = next_round({"rounds": 0}, {"verdict": UNDECIDABLE, "reason": "no shots"}, max_rounds=3)
    assert d["action"] == "accept"


def test_below_bar_continues_while_rounds_remain():
    d = next_round({"rounds": 0}, {"verdict": BELOW, "gap": "bigger CTA"}, max_rounds=3,
                   artifact_id="sha1")
    assert d["action"] == "continue"
    assert d["state"]["rounds"] == 1 and d["state"]["last_gap"] == "bigger CTA"


def test_the_round_cap_stops_the_loop():
    d = next_round({"rounds": 2}, {"verdict": BELOW, "gap": "still off"}, max_rounds=3,
                   artifact_id="sha9")
    assert d["action"] == "stop" and "3-round limit" in d["reason"]


def test_an_unchanged_artifact_stops_the_loop():
    """If the builder produced an identical branch tip, another round would spin."""
    d = next_round({"rounds": 1, "last_artifact": "sha1"}, {"verdict": BELOW, "gap": "x"},
                   max_rounds=5, artifact_id="sha1")
    assert d["action"] == "stop" and "changed nothing" in d["reason"]


def test_the_same_gap_twice_stops_the_loop():
    """Repeating instead of adapting — the pattern's own named failure mode."""
    d = next_round({"rounds": 1, "last_gap": "The primary CTA is not dominant."},
                   {"verdict": BELOW, "gap": "the primary CTA is not dominant"},
                   max_rounds=5, artifact_id="sha2")
    assert d["action"] == "stop" and "same gap" in d["reason"]


def test_a_reworded_but_different_gap_still_continues():
    d = next_round({"rounds": 1, "last_gap": "the CTA is weak"},
                   {"verdict": BELOW, "gap": "the pricing table wraps on mobile"},
                   max_rounds=5, artifact_id="sha2")
    assert d["action"] == "continue"


# --- what the next builder is told ------------------------------------------------------------------

def test_round_directive_carries_the_gap_and_the_stakes():
    d = round_directive("make the CTA dominant", "B had a clearer hierarchy", 2, 3)
    assert "make the CTA dominant" in d
    assert "round 2 of 3" in d
    assert "same branch" in d
    assert "blind" in d


# --- regressions from the adversarial review -------------------------------------------------------

def test_a_schema_echo_before_the_answer_still_parses():
    """A greedy first-brace-to-last-brace scan broke on any reply containing two objects, silently
    turning every verdict into 'undecidable' — i.e. the gauntlet into a no-op."""
    raw = ('Here is the shape I will use: {"better": "A|B|tie", "largest_gap": "..."}\n'
           'My answer:\n{"better": "B", "largest_gap": "the CTA is not dominant"}')
    v = read_verdict(raw, ours_label="A")
    assert v["verdict"] == BELOW and v["gap"] == "the CTA is not dominant"


def test_prose_around_the_json_is_tolerated():
    v = read_verdict('Thinking...\n{"better":"A","notes":"cleaner"}\nDone.', ours_label="A")
    assert v["verdict"] == MEETS


def test_both_sides_are_trimmed_to_the_same_image_count():
    """A 6-shot reference next to our 2 would identify itself by count alone — the A/B must stay blind."""
    ours = [{"label": "a", "data_url": "d1"}, {"label": "b", "data_url": "d2"}]
    reference = [{"label": f"r{i}", "data_url": f"r{i}"} for i in range(6)]
    content, _ = build_comparison(ours, reference, ours_first=True)
    urls = [c["image_url"]["url"] for c in content if c["type"] == "image_url"]
    assert len(urls) == 4                      # 2 + 2, not 2 + 6


def test_the_critic_is_told_the_surfaces_may_differ():
    """Ours is the app's own page; the bar may be an unrelated product. Judge craft, not features."""
    from glyph.improve.gauntlet import _CRITIC_SYSTEM
    assert "may show different products or different pages" in _CRITIC_SYSTEM
    assert "NOT comparing features" in _CRITIC_SYSTEM
