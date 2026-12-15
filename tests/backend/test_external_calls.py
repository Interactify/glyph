import pytest

from glyph.improve.extract_http import extract
from glyph.knowledge.integrations import KINDS, host_of, is_plausible_host


@pytest.mark.parametrize("raw,expected", [
    ("https://valuebase.io/api/preroll/raw", "valuebase.io"),
    ("http://localhost:8000/api/jobs", "localhost:8000"),
    ("/api/jobs", ""),
    ("${API}/api/jobs", ""),
])
def test_host_of_reads_the_host_when_there_is_one(raw, expected):
    assert host_of(raw) == expected


def test_external_is_a_kind():
    assert "external" in KINDS


def _site_file(tmp_path, body):
    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "api.ts").write_text(body, encoding="utf-8")
    return tmp_path


def test_a_call_to_a_foreign_host_is_external_not_an_orphan(tmp_path):
    root = _site_file(tmp_path, "fetch('https://valuebase.io/api/preroll/raw')\n")
    sites = extract("worker", root, own_hosts=["api.acme.example"])
    assert [(s.kind, s.canonical) for s in sites] == [("external", "valuebase.io/api/preroll/raw")]


def test_a_call_to_our_own_host_stays_an_http_seam(tmp_path):
    root = _site_file(tmp_path, "fetch('https://api.acme.example/api/jobs')\n")
    sites = extract("worker", root, own_hosts=["api.acme.example"])
    assert [(s.kind, s.canonical) for s in sites] == [("http", "/api/jobs")]


def test_a_relative_call_is_ours_by_definition(tmp_path):
    root = _site_file(tmp_path, "fetch('/api/jobs')\n")
    sites = extract("worker", root, own_hosts=["api.acme.example"])
    assert [(s.kind, s.canonical) for s in sites] == [("http", "/api/jobs")]


def test_without_own_hosts_nothing_is_classified_external(tmp_path):
    # No orientation means today's behaviour exactly — the base commit (905c6dd) embeds the host in
    # the path rather than stripping it: '/valuebase.io/api/preroll/raw', never a match, but never
    # silently different either.
    root = _site_file(tmp_path, "fetch('https://valuebase.io/api/preroll/raw')\n")
    sites = extract("worker", root)
    assert [(s.kind, s.canonical) for s in sites] == [("http", "/valuebase.io/api/preroll/raw")]


def test_a_backtick_template_literal_host_is_detected(tmp_path):
    # The most common way JS builds a fetch URL — host_of used to strip only "'" and '"', never a
    # backtick, so this call was invisible as external and read as an own-host http seam instead.
    root = _site_file(tmp_path, "fetch(`https://valuebase.io/api/preroll/raw`)\n")
    sites = extract("worker", root, own_hosts=["api.acme.example"])
    assert [(s.kind, s.canonical) for s in sites] == [("external", "valuebase.io/api/preroll/raw")]


def _py_client_file(tmp_path, body):
    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "client.py").write_text(body, encoding="utf-8")
    return tmp_path


def test_a_python_consumer_of_a_foreign_host_is_external(tmp_path):
    # own_hosts used to reach only the TS extractor; a Python client hitting a third party read as an
    # ordinary http seam with the host folded into the path.
    root = _py_client_file(
        tmp_path, 'import httpx\nhttpx.get("https://valuebase.io/api/preroll/raw")\n')
    sites = extract("worker", root, own_hosts=["api.acme.example"])
    assert [(s.kind, s.canonical) for s in sites] == [("external", "valuebase.io/api/preroll/raw")]


def test_a_mixed_case_own_host_still_matches(tmp_path):
    # host_of used to preserve the written case, and matching was a plain `in`, so a call to our own
    # backend written in different case fell through to "external" and fragmented the map.
    root = _site_file(tmp_path, "fetch('https://API.Acme.example/api/jobs')\n")
    sites = extract("worker", root, own_hosts=["api.acme.example"])
    assert [(s.kind, s.canonical) for s in sites] == [("http", "/api/jobs")]


def test_a_concatenated_absolute_url_does_not_fabricate_the_canonical(tmp_path):
    # Both host-aware branches used to call canon_path on the raw argument, bypassing _template's
    # concatenation handling — quotes, the "+" operator and the identifier name all ended up baked
    # into the canonical instead of a {} placeholder.
    root = _site_file(
        tmp_path, 'fetch("https://api.acme.example/api/jobs/" + jobId + "/retire")\n')
    sites = extract("worker", root, own_hosts=["api.acme.example"])
    assert [(s.kind, s.canonical) for s in sites] == [("http", "/api/jobs/{}/retire")]


def test_localhost_with_a_port_matches_the_bare_own_host(tmp_path):
    # host_of keeps the port ("localhost:8000"), which a bare own_hosts entry of "localhost" would
    # never equal under plain membership — a dev config calling its own backend on a port must not
    # read as a third party.
    root = _site_file(tmp_path, "fetch('http://localhost:8000/api/jobs')\n")
    sites = extract("worker", root, own_hosts=["localhost"])
    assert [(s.kind, s.canonical) for s in sites] == [("http", "/api/jobs")]


# --- a host the file does not contain is unknown, not a third party ------------------------------
# host_of used to run on the RAW first argument, so an interpolated or concatenated URL was asserted
# to be external AND named after the source text: `https://${process.env.API_HOST}/api/jobs` was
# reported as ('external', '${process.env.api_host}/api/jobs'), and the "+ host +" form as
# ('external', '" + host + "/api/jobs'). Three claims in one: a third party that does not exist, a
# hostname made of quotes and operators, and a real seam removed from HTTP matching.

@pytest.mark.parametrize("body", [
    "fetch(`https://${process.env.API_HOST}/api/jobs`)\n",
    'fetch("https://" + host + "/api/jobs")\n',
])
def test_a_runtime_host_is_not_asserted_to_be_a_third_party(tmp_path, body):
    root = _site_file(tmp_path, body)
    oriented = extract("worker", root, own_hosts=["api.acme.example"])
    # Unknown, so it falls back to the reading a project with no orientation gets — no host claim.
    assert [(s.kind, s.canonical) for s in oriented] == [("http", "/{}/api/jobs")]
    assert [(s.kind, s.canonical) for s in oriented] == \
        [(s.kind, s.canonical) for s in extract("worker", root)]


def test_a_runtime_host_leaves_a_visible_gap_rather_than_a_silent_one(tmp_path):
    root = _site_file(tmp_path, "fetch(`https://${process.env.API_HOST}/api/jobs`)\n")
    skipped = []
    extract("worker", root, own_hosts=["api.acme.example"], skipped=skipped)
    assert [(s.file, s.reason, s.line) for s in skipped] == \
        [("src/api.ts", "no-extractor-for-construct", 1)]
    assert "built at runtime" in skipped[0].detail


def test_narrowing_did_not_swallow_a_real_third_party_or_a_real_own_host(tmp_path):
    root = _site_file(tmp_path, "fetch('https://valuebase.io/api/preroll/raw')\n"
                                "fetch('https://api.acme.example/api/jobs')\n")
    sites = extract("worker", root, own_hosts=["api.acme.example"])
    assert [(s.kind, s.canonical) for s in sites] == [
        ("external", "valuebase.io/api/preroll/raw"),
        ("http", "/api/jobs"),
    ]


def test_a_partly_interpolated_host_is_unknown_too(tmp_path):
    # `${env}.example.com` collapses to `{}.example.com` — a real suffix, but we still cannot say
    # WHICH host, so it must not be named as one.
    root = _site_file(tmp_path, "fetch(`https://${env}.example.com/api/jobs`)\n")
    sites = extract("worker", root, own_hosts=["api.acme.example"])
    assert [s.kind for s in sites] == ["http"]
    assert [(s.kind, s.canonical) for s in sites] == \
        [(s.kind, s.canonical) for s in extract("worker", root)]


def test_a_python_f_string_host_is_unknown_not_external(tmp_path):
    # _const_url resolves the f-string's dynamic parts to {} at the AST level, so the "host" the
    # Python branch read was the placeholder itself: ('external', '{}/api/jobs').
    root = _py_client_file(
        tmp_path, 'import httpx\nhttpx.get(f"https://{settings.API_HOST}/api/jobs")\n')
    skipped = []
    sites = extract("worker", root, own_hosts=["api.acme.example"], skipped=skipped)
    assert [(s.kind, s.canonical) for s in sites] == [("http", "/{}/api/jobs")]
    assert [(s.file, s.reason) for s in skipped] == [("src/client.py", "no-extractor-for-construct")]


@pytest.mark.parametrize("host,plausible", [
    ("api.acme.example", True),
    ("localhost:8000", True),
    ("api_gateway", True),          # a docker-compose service name is a real own host
    ("{}", False),
    ("{}.example.com", False),
    ('" + host + "', False),
    ("${process.env.api_host}", False),
    ("", False),
])
def test_is_plausible_host_admits_only_what_a_hostname_can_hold(host, plausible):
    assert is_plausible_host(host) is plausible
