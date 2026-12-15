from glyph.improve.uxwalk import discover_routes, to_health_proposal, make_ux_walk
from glyph.knowledge.improve import Proposal, ProposalStore


# --- discover_routes: deterministic, same-origin, normalised, capped -------------------------------

def test_discover_routes_same_origin_normalised_and_root_first():
    hrefs = [
        "/pricing", "about", "/pricing/",          # relative + trailing slash (dedups to /pricing)
        "https://example.com/contact?ref=nav#form", # absolute same-origin, query+fragment stripped
        "https://twitter.com/acme",                 # other host → dropped
        "mailto:hi@example.com", "tel:+45", "#top", "javascript:void(0)",  # non-navigational → dropped
        "/brochure.pdf", "/app.js",                 # file assets → dropped
    ]
    routes = discover_routes("https://example.com/", hrefs)
    assert routes[0] == "/"                          # homepage always first
    assert routes == ["/", "/pricing", "/about", "/contact"]


def test_discover_routes_dedups_and_caps():
    hrefs = [f"/p{i}" for i in range(20)] + ["/p3", "/p3"]   # 20 unique + duplicates
    routes = discover_routes("https://example.com", hrefs, cap=5)
    assert len(routes) == 5 and routes[0] == "/"
    assert len(set(routes)) == 5                     # no duplicates


def test_discover_routes_handles_no_links_and_junk():
    assert discover_routes("https://example.com", []) == ["/"]
    assert discover_routes("https://example.com", [None, 123, "", "   "]) == ["/"]


def test_discover_routes_bad_base_url_degrades_not_crashes():
    # a malformed preview URL (unterminated IPv6) makes urlparse raise — must degrade to the homepage,
    # never propagate a ValueError up to the endpoint (best-effort / never-500 invariant)
    assert discover_routes("http://[::1", ["/pricing"]) == ["/"]


# --- to_health_proposal: re-keys a design finding as a route-scoped health/ux sense ----------------

def test_to_health_proposal_rekeys_to_health_ux():
    design = Proposal(id="orig", category="design", area="/pricing", title="Weak CTA contrast",
                      rationale="hard to see", planned_change="darken it", tier="subjective",
                      source={"visual": True}, est_risk="med", status="proposed")
    h = to_health_proposal(design, "/pricing", "https://example.com/pricing")
    assert h.category == "health" and h.area == "/pricing"
    assert h.source["audit_kind"] == "ux" and h.source["lens"] == "design"
    assert h.title == "Weak CTA contrast" and h.status == "proposed"
    # id is stable + route-scoped: same route+title → same id; different route → different id
    assert to_health_proposal(design, "/pricing", "").id == h.id
    assert to_health_proposal(design, "/about", "").id != h.id


# --- make_ux_walk: visits routes, tags per route, skips routes that won't load ---------------------

async def test_walk_reviews_each_loaded_route_and_skips_broken():
    captured, narration = [], []

    async def fake_capture(url):
        captured.append(url)
        return [] if url.endswith("/broken") else [{"label": "desktop", "data_url": "data:image/png;base64,x"}]

    async def fake_reviewer(area, url, shots, cats):
        return [Proposal(id=f"d{area}", category="ux", area=area, title=f"issue on {area}",
                         rationale="", planned_change="", tier="subjective", source={}, est_risk="med")]

    walk = make_ux_walk(fake_capture, fake_reviewer)
    results = await walk("https://example.com", ["/", "/pricing", "/broken"], ["ui", "ux", "design"],
                         on_route=lambda route, ok, i, n: narration.append((route, ok, i, n)))

    walked = [route for route, _ in results]
    assert walked == ["/", "/pricing"]               # /broken produced no shots → skipped
    assert all(p.category == "health" and p.source["audit_kind"] == "ux"
               for _, props in results for p in props)
    assert results[0][1][0].area == "/"              # findings tagged with their route
    assert results[1][1][0].area == "/pricing"
    assert narration[-1] == ("/broken", False, 3, 3)  # every route narrated, broken flagged not-ok


async def test_walk_one_routes_reviewer_error_does_not_abort_the_walk():
    async def fake_capture(url):
        return [{"label": "desktop", "data_url": "data:image/png;base64,x"}]

    async def flaky_reviewer(area, url, shots, cats):
        if area == "/pricing":
            raise RuntimeError("vision model crashed on this route")
        return [Proposal(id=f"d{area}", category="ux", area=area, title=f"issue on {area}",
                         rationale="", planned_change="", tier="subjective", source={}, est_risk="med")]

    walk = make_ux_walk(fake_capture, flaky_reviewer)
    results = await walk("https://example.com", ["/", "/pricing", "/about"], ["ux"])
    walked = [route for route, _ in results]
    assert walked == ["/", "/about"]                  # /pricing's reviewer raise is swallowed, walk continues


async def test_walk_all_routes_broken_returns_empty():
    # the signal _uxwalk_core relies on to NOT wipe prior findings on a transient outage
    async def dead_capture(url):
        return []

    async def unused_reviewer(area, url, shots, cats):
        raise AssertionError("reviewer must not run when nothing loaded")

    walk = make_ux_walk(dead_capture, unused_reviewer)
    assert await walk("https://example.com", ["/", "/pricing"], ["ux"]) == []


# --- replace_audit_kind: refreshes ux findings without clobbering static audit / flow / in-flight --

def test_replace_audit_kind_refreshes_ux_only(tmp_path):
    store = ProposalStore(str(tmp_path))
    def hp(pid, kind, status="proposed"):
        return Proposal(id=pid, category="health", area="/", title=pid, rationale="", planned_change="",
                        tier="subjective", source={"audit_kind": kind}, est_risk="med", status=status)
    # seed: a static link finding, a user-test flow finding, an in-flight ux finding, a stale proposed ux
    store.save([hp("link1", "links"), hp("flow1", "flow"),
                hp("ux_inflight", "ux", status="in_progress"), hp("ux_stale", "ux")])

    fresh = [hp("ux_new", "ux"), hp("ux_inflight", "ux")]   # a new one + a dup of the in-flight id
    result = store.replace_audit_kind("ux", fresh)
    ids = {p.id: p for p in result}

    assert "link1" in ids and "flow1" in ids          # static audit + flow senses untouched
    assert ids["ux_inflight"].status == "in_progress" # in-flight ux kept, NOT replaced by the fresh dup
    assert "ux_stale" not in ids                       # the stale proposed ux finding was replaced away
    assert "ux_new" in ids                             # the fresh ux finding was added
