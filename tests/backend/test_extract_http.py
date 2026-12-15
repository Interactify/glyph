from glyph.improve.extract_http import extract
from tests.backend.multirepo_fixture import build_multirepo


def test_ts_fetch_consumers_including_template_and_concatenation(tmp_path):
    parts = build_multirepo(tmp_path)
    sites = extract("website", parts["website"])
    got = {(s.method, s.canonical) for s in sites if s.role == "consumes"}
    assert ("GET", "/api/jobs") in got                 # template literal with a base-url expression
    assert ("GET", "/api/jobs/{}") in got              # ${id} collapses
    assert ("DELETE", "/api/jobs/{}/retire") in got    # "…" + id + "…" collapses
    assert all(s.parsed is False for s in sites)       # regex-derived, and it says so


def test_python_httpx_consumer(tmp_path):
    parts = build_multirepo(tmp_path)
    sites = extract("worker", parts["worker"])
    assert ("POST", "/api/jobs/{}/report") in {(s.method, s.canonical) for s in sites}
    site = next(s for s in sites if s.canonical == "/api/jobs/{}/report")
    assert site.file == "main.py" and site.line > 0 and site.parsed is True


def test_python_route_decorators_are_producers(tmp_path):
    api = tmp_path / "api"
    api.mkdir()
    (api / "app.py").write_text(
        "@app.get('/api/health')\n"
        "def health():\n"
        "    return {}\n", encoding="utf-8")
    sites = extract("api", api)
    assert [(s.role, s.method, s.canonical) for s in sites] == [("produces", "GET", "/api/health")]
    assert sites[0].parsed is False    # regex over raw text, not the AST


def test_ts_method_window_does_not_bleed_into_a_later_call(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "api.ts").write_text(
        "fetch('/api/a')\n"
        "doSomething()\n"
        "fetch('/api/b', { method: 'POST' })\n", encoding="utf-8")
    sites = extract("site", site)
    got = {(s.method, s.canonical) for s in sites if s.role == "consumes"}
    assert ("GET", "/api/a") in got     # must not borrow /api/b's options object
    assert ("POST", "/api/b") in got


def test_a_non_literal_url_argument_yields_no_site_rather_than_a_made_up_path(tmp_path):
    """Every line here used to produce a consumer whose canonical was invented from the variable
    name — and the multi-line fetch( invented `/`, which is Laravel's default welcome route, so the
    scan reported a MATCHED cross-repo integration between two unrelated things while silently
    discarding the real call. Evidence or silence: none of these may emit a site."""
    site = tmp_path / "site"
    site.mkdir()
    (site / "a.ts").write_text("fetch(url)\n", encoding="utf-8")
    (site / "b.ts").write_text(                       # what Prettier emits for a long URL
        "fetch(\n  `${API}/api/jobs`,\n  { method: 'POST' }\n)\n", encoding="utf-8")
    (site / "c.ts").write_text("fetch(endpoint, { method: 'PUT' })\n", encoding="utf-8")
    (site / "d.ts").write_text("axios.get(this.baseUrl)\n", encoding="utf-8")
    assert extract("site", site) == []


def test_a_comma_inside_the_url_literal_does_not_shorten_the_path(tmp_path):
    """Truncating `/a,b/c` to `/a` is not under-reporting — it turns one real path into a DIFFERENT
    real path, which can match a producer that serves something else entirely."""
    site = tmp_path / "site"
    site.mkdir()
    (site / "api.ts").write_text(
        "fetch('/a,b/c')\n"
        "fetch(`/api/jobs/${id}`, { headers: { 'x-a': 'b' } })\n", encoding="utf-8")
    got = {(s.method, s.canonical) for s in extract("site", site)}
    assert got == {("GET", "/a,b/c"), ("GET", "/api/jobs/{}")}


def test_express_route_registrations_are_producers(tmp_path):
    svc = tmp_path / "svc"
    svc.mkdir()
    (svc / "routes.js").write_text(
        "app.get('/api/health', (req, res) => res.json({}))\n"
        "router.post('/api/jobs', (req, res) => res.json({}))\n"
        "axios.get('/api/other')\n", encoding="utf-8")
    sites = extract("svc", svc)
    assert {(s.role, s.method, s.canonical) for s in sites} == {
        ("produces", "GET", "/api/health"),
        ("produces", "POST", "/api/jobs"),
        ("consumes", "GET", "/api/other"),
    }
    assert all(s.parsed is False for s in sites)


def test_build_dirs_list_shape_excludes_a_directory_the_shared_set_does_not_know(tmp_path):
    """extract() takes build_dirs as ONE PART'S own list, not the dict integration_scan.scan() and
    extract_literal.extract_all() use. Getting that shape swapped is silent — "a list passed where a
    dict is expected skips nothing and reports no error" — so this pins the list shape by threading
    it through the public entry point end to end, not just by unit-testing is_skipped()."""
    site = tmp_path / "site"
    (site / "public" / "js").mkdir(parents=True)
    (site / "public" / "js" / "legacy.js").write_text(
        "app.get('/api/legacy', (req, res) => res.json({}))\n", encoding="utf-8")

    without = extract("site", site)
    assert ("produces", "GET", "/api/legacy") in {(s.role, s.method, s.canonical) for s in without}

    with_build_dirs = extract("site", site, build_dirs=["public/js"])
    assert with_build_dirs == []
