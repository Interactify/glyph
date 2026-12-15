"""Deeper UX sensing — walk the WHOLE site, not just the homepage. Given the anchor hrefs found on the
landing page, discover the key same-origin routes (deterministic), then run the visual design reviewer
on EACH route so findings cover the real surface (pricing, contact, product pages…), each tagged by the
route it was found on.

Route-scoped visual findings can't use the strict ui/ux/design auto-fix scope (a route is not a code
folder), so — like the interactive user-test's 'flow' findings — they land as `health` proposals
(audit_kind='ux', advisory scope). That reuses the health "product senses" family and never touches the
safety-critical fix gate.

`discover_routes` + `to_health_proposal` are pure; `make_ux_walk` takes injected capture + reviewer so
the walk is testable without a real browser or model."""
from __future__ import annotations

import hashlib
from urllib.parse import urljoin, urlparse

from glyph.knowledge.improve import Proposal

#: Non-navigational schemes / file assets we never treat as a page to walk.
_SKIP_PREFIX = ("mailto:", "tel:", "javascript:", "data:", "blob:", "sms:", "#")
_ASSET_EXT = {".pdf", ".zip", ".gz", ".tar", ".rar", ".dmg", ".exe", ".pkg",
              ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".avif", ".ico", ".bmp",
              ".css", ".js", ".mjs", ".map", ".xml", ".json", ".txt", ".rss", ".atom",
              ".mp4", ".webm", ".mp3", ".wav", ".ogg", ".woff", ".woff2", ".ttf", ".otf", ".eot",
              ".csv", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"}


def _looks_like_file(path: str) -> bool:
    """A path whose last segment has a known download/asset extension — not a page to review."""
    seg = path.rsplit("/", 1)[-1]
    dot = seg.rfind(".")
    return dot > 0 and seg[dot:].lower() in _ASSET_EXT


def discover_routes(base_url: str, hrefs, *, cap: int = 8) -> list[str]:
    """The same-origin route paths to walk, given the base URL and the anchor hrefs found on its
    homepage. Deterministic + pure: resolve relative hrefs against the base, keep only same-origin
    http(s) pages (drop mailto/tel/js/anchors/other hosts/file downloads), normalise to a path (no
    query/fragment, no trailing slash except root), dedup, always put "/" first, and cap the count so a
    huge nav can't explode the walk. A base URL that won't parse degrades to walking just the homepage."""
    try:
        base = urlparse(base_url or "")
    except ValueError:
        return ["/"]
    routes: list[str] = ["/"]
    seen = {"/"}
    for h in hrefs or []:
        if len(routes) >= cap:
            break
        if not isinstance(h, str):
            continue
        h = h.strip()
        if not h or h.lower().startswith(_SKIP_PREFIX):
            continue
        try:
            u = urlparse(urljoin(base_url or "", h))
        except ValueError:
            continue
        if u.scheme not in ("http", "https") or u.netloc != base.netloc:   # same-origin pages only
            continue
        path = u.path or "/"
        if _looks_like_file(path):
            continue
        if len(path) > 1:
            path = path.rstrip("/") or "/"
        if path in seen:
            continue
        seen.add(path)
        routes.append(path)
    return routes


def to_health_proposal(p: Proposal, route: str, url: str = "") -> Proposal:
    """Re-key a design-review Proposal (category ui/ux/design) as a route-scoped `health` sense finding
    (audit_kind='ux'), so multi-route visual findings accumulate per route and go through the advisory
    (human-reviewed) health path instead of the strict folder-scoped auto-fix path. The reviewer's
    original category is preserved in source.lens."""
    pid = hashlib.sha1(f"health|ux|{route}|{p.title}".encode("utf-8")).hexdigest()[:16]
    return Proposal(id=pid, category="health", area=route, title=p.title, rationale=p.rationale,
                    planned_change=p.planned_change, tier="subjective",
                    source={"audit_kind": "ux", "severity": "med", "url": url or route,
                            "lens": p.category, "visual": True},
                    est_risk="med", status="proposed", found_by="model")


def make_ux_walk(capture, reviewer):
    """`capture(url) -> list[shot]` and `reviewer(area, url, shots, cats) -> list[Proposal]` are injected
    (so this is testable without a browser or model). Returns `walk`, which visits each route, captures
    it, runs the visual reviewer, and yields per-route `health` findings — skipping any route that won't
    load. `on_route(route, ok, i, n)` is called per route for live feed narration."""
    async def walk(base_url: str, routes: list[str], cats, *, on_route=None) -> list[tuple[str, list[Proposal]]]:
        results: list[tuple[str, list[Proposal]]] = []
        n = len(routes)
        for i, route in enumerate(routes, 1):
            props: list[Proposal] = []
            ok = False
            try:
                full = urljoin(base_url or "", route)
                shots = await capture(full)
                if shots:                                   # a route that won't load is skipped, not fatal
                    reviewed = await reviewer(route, full, shots, list(cats))
                    props = [to_health_proposal(p, route, full) for p in reviewed]
                    ok = True                                # loaded + reviewed (0 findings is still a clean pass)
            except Exception:                                # one bad route (capture/vision error) never aborts the walk
                ok = False
            if on_route:
                on_route(route, ok, i, n)
            if ok:
                results.append((route, props))
        return results
    return walk
