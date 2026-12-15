import pytest
from glyph.improve.audit import audit_seo, audit_a11y, audit_performance, audit_links, run_audit


def _kinds(props):
    return sorted({p.source["audit_kind"] for p in props})


def test_seo_flags_missing_title_description_viewport_h1():
    dom = {"title": "", "meta": {}, "lang": "", "h1_count": 0, "og": {}}
    props = audit_seo(dom, "/")
    titles = " ".join(p.title for p in props)
    assert "<title>" in titles and "meta description" in titles and "viewport" in titles
    assert "<h1>" in titles and "language" in titles and "Open Graph" in titles
    assert all(p.category == "health" and p.tier == "subjective" for p in props)


def test_seo_clean_page_has_no_findings():
    dom = {"title": "Great product — do X faster", "meta": {"description": "A concise, useful description of the product that reads well.", "viewport": "width=device-width"},
           "lang": "en", "h1_count": 1, "og": {"og:title": "x"}}
    assert audit_seo(dom, "/") == []


def test_a11y_flags_missing_alt_labels_names():
    dom = {"images_missing_alt": 3, "inputs_missing_label": 2, "buttons_missing_name": 1}
    props = audit_a11y(dom, "/contact")
    assert _kinds(props) == ["a11y"] and len(props) == 3
    assert all(p.area == "/contact" for p in props)


def test_performance_flags_heavy_page_only_when_over_threshold():
    assert audit_performance({"transfer_bytes": 500 * 1024, "request_count": 20}, "/") == []
    props = audit_performance({"transfer_bytes": 5000 * 1024, "request_count": 150}, "/")
    assert _kinds(props) == ["performance"] and len(props) == 2


@pytest.mark.asyncio
async def test_links_reports_only_broken_and_skips_non_http():
    dom = {"links": ["/ok", "/dead", "mailto:x@y.z", "#anchor", "https://ext.example/500"]}
    async def check(url):
        return {"http://site/ok": 200, "http://site/dead": 404, "https://ext.example/500": 503}.get(url)
    props = await audit_links(dom, "http://site/page", check)
    titles = " ".join(p.title for p in props)
    assert "404" in titles and "503" in titles and "200" not in titles
    assert all(p.source["audit_kind"] == "links" for p in props)
    assert not any("mailto" in p.planned_change for p in props)   # non-http skipped


@pytest.mark.asyncio
async def test_run_audit_combines_and_dedups():
    async def fetch(url):
        return {"title": "", "meta": {}, "lang": "en", "h1_count": 1, "og": {"x": 1},
                "images_missing_alt": 1, "links": ["/dead"], "transfer_bytes": 0}
    async def check(url):
        return 404
    props, any_loaded = await run_audit("http://site/", fetch_dom=fetch, check_link=check)
    assert any_loaded is True
    kinds = _kinds(props)
    assert "seo" in kinds and "a11y" in kinds and "links" in kinds
    assert len({p.id for p in props}) == len(props)          # unique ids (deduped)


@pytest.mark.asyncio
async def test_run_audit_reports_unreachable_rather_than_an_empty_clean_audit():
    """A fetch that returns nothing (site down / unreachable) is NOT the same thing as a clean audit
    with nothing to flag — the two used to be indistinguishable ([]), which let a mere outage read as
    "clean" and wipe real findings downstream. `any_loaded=False` is how the caller tells them apart
    and knows not to persist the (meaningless) empty proposal list."""
    async def fetch(url):
        return {}
    async def check(url):
        return None
    props, any_loaded = await run_audit("http://down/", fetch_dom=fetch, check_link=check)
    assert props == []
    assert any_loaded is False


@pytest.mark.asyncio
async def test_run_audit_skips_the_links_when_no_checker_is_given():
    """`check_link=None` is how a caller says "I cannot probe these links honestly". The link
    checker holds no session, so behind a login it would file every internal link as broken and
    crowd out the findings that are real — every OTHER check still runs."""
    async def fetch(url):
        return {"title": "", "meta": {}, "lang": "en", "h1_count": 1, "og": {"x": 1},
                "images_missing_alt": 1, "links": ["/dead"], "transfer_bytes": 0}
    props, any_loaded = await run_audit("http://site/", fetch_dom=fetch, check_link=None)
    assert any_loaded is True
    kinds = _kinds(props)
    assert "links" not in kinds
    assert "seo" in kinds and "a11y" in kinds            # the rest of the audit is untouched
