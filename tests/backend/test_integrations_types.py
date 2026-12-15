import pytest
from glyph.knowledge.integrations import Site, Edge, canon_path, edge_key


@pytest.mark.parametrize("raw,expected", [
    ("/api/jobs/{id}", "/api/jobs/{}"),
    ("/api/jobs/:id", "/api/jobs/{}"),
    ("/api/jobs/${jobId}", "/api/jobs/{}"),
    ("/api/jobs/<int:id>", "/api/jobs/{}"),
    ("/api/jobs/%s", "/api/jobs/{}"),
    ("https://api.example.com/api/jobs", "/api/jobs"),
    ("http://localhost:8000/api/Jobs/", "/api/jobs"),
    ("/api/jobs?status=done", "/api/jobs"),
    ("api/jobs", "/api/jobs"),
    ("/api//jobs", "/api/jobs"),
    ("/", "/"),
])
def test_canon_path(raw, expected):
    assert canon_path(raw) == expected


def test_edge_key_is_kind_method_canonical():
    s = Site(part="website", role="consumes", kind="http", canonical="/api/jobs", method="GET")
    assert edge_key(s) == ("http", "GET", "/api/jobs")


def test_edge_key_normalises_method_case():
    upper = Site(part="website", role="consumes", kind="http", canonical="/api/jobs", method="GET")
    lower = Site(part="backend", role="produces", kind="http", canonical="/api/jobs", method="get")
    assert edge_key(upper) == edge_key(lower)


def test_state_and_confidence():
    prod = Site(part="backend", role="produces", kind="http", canonical="/api/jobs", method="GET")
    cons = Site(part="website", role="consumes", kind="http", canonical="/api/jobs", method="GET")

    matched = Edge(kind="http", method="GET", canonical="/api/jobs",
                   producers=[prod], consumers=[cons])
    assert matched.state == "matched" and matched.confidence == "high"

    loose = Edge(kind="http", method="GET", canonical="/api/jobs",
                 producers=[prod], consumers=[Site(part="website", role="consumes", kind="http",
                                                   canonical="/api/jobs", method="GET",
                                                   parsed=False)])
    assert loose.confidence == "medium"

    orphan = Edge(kind="http", method="GET", canonical="/api/x", producers=[], consumers=[cons])
    assert orphan.state == "orphan-consumer" and orphan.confidence == "low"

    unused = Edge(kind="http", method="GET", canonical="/api/y", producers=[prod], consumers=[])
    assert unused.state == "unused-producer"


def test_literal_edges_are_always_low_confidence():
    a = Site(part="backend", role="produces", kind="literal", canonical="render_complete")
    b = Site(part="worker", role="consumes", kind="literal", canonical="render_complete")
    assert Edge(kind="literal", method="", canonical="render_complete",
                producers=[a], consumers=[b]).confidence == "low"
