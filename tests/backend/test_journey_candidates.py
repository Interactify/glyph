"""§4.1 — names that already cross a part boundary are worth LOOKING for in output. They are hints
for the run-side test in carrier.py, never a substitute for it."""
from glyph.journeys.candidates import candidate_names


def _edge(kind, canonical, state, parts):
    sites = [{"part": p, "role": "producer", "kind": kind, "canonical": canonical,
              "method": "", "file": "", "line": 0, "fields": [], "parsed": True} for p in parts]
    return {"kind": kind, "method": "", "canonical": canonical, "state": state,
            "confidence": "high", "producers": sites[:1], "consumers": sites[1:]}


def test_a_matched_cross_part_name_is_a_candidate():
    r = candidate_names({"edges": [_edge("table", "renderqueue.id", "matched", ["api", "render"])]})
    assert "renderqueue.id" in r


def test_an_unused_producer_is_not_a_candidate():
    """`integration-scan-honesty`: an unused producer is not a defect, and it is not a carrier
    either — nothing on the other side ever reads it, so it cannot thread a journey."""
    r = candidate_names({"edges": [_edge("table", "orphan.col", "unused-producer", ["api"])]})
    assert r == []


def test_an_http_route_is_not_offered_as_a_carrier_token():
    """HTTP canonicals are lowercased paths with params replaced by `{}` (integrations.py:55-67).
    They are route shapes, not values, and looking for one in output matches every request line."""
    r = candidate_names({"edges": [_edge("http", "/api/render/{}", "matched", ["api", "web"])]})
    assert r == []


def test_a_missing_or_malformed_scan_yields_no_candidates_and_does_not_raise():
    assert candidate_names({}) == []
    assert candidate_names({"edges": "not-a-list"}) == []
