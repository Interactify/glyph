"""Self-run product audits — Glyph's first 'senses' for the running product. It audits the live site at
the project's preview URL like an auditor/user would (deterministically, no LLM, no external accounts)
and turns findings into proposals, so the improvement loop finally works from evidence about how the
product actually behaves — broken links, SEO/discovery gaps, accessibility barriers, page weight.

Pure over its inputs: `fetch_dom(url)->dict` returns {html, links:[...], title, ...} (the server wires an
off-screen browser), `check_link(url)->int|None` returns an HTTP status (or None). All findings become
`category="health"` subjective proposals so the human reviews the fix (a re-audit oracle is a future
upgrade). Each carries `source.audit_kind` + severity + evidence."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urljoin, urlparse

from glyph.knowledge.improve import Proposal


def _mk(kind: str, title: str, rationale: str, change: str, severity: str, route: str) -> Proposal:
    pid = hashlib.sha1(f"health|{kind}|{title}|{route}".encode("utf-8")).hexdigest()[:16]
    return Proposal(id=pid, category="health", area=route or "/", title=title[:120], rationale=rationale,
                    planned_change=change, tier="subjective",
                    source={"audit_kind": kind, "severity": severity, "url": route}, est_risk="low",
                    status="proposed", found_by="audit")


def audit_seo(dom: dict, route: str) -> list[Proposal]:
    """Discovery/SEO basics from the page's <head> + structure — the things a marketing site must get
    right to be found and to convert."""
    out: list[Proposal] = []
    title = (dom.get("title") or "").strip()
    if not title:
        out.append(_mk("seo", "Add a page <title>", "The page has no title — it hurts search ranking and "
                       "the browser tab is blank.", "Add a concise, keyword-relevant <title>.", "high", route))
    elif len(title) > 65:
        out.append(_mk("seo", "Shorten the <title>", f"The title is {len(title)} chars — search engines "
                       "truncate past ~60.", "Tighten the <title> to ≤60 chars.", "low", route))
    meta = dom.get("meta") or {}
    if not (meta.get("description") or "").strip():
        out.append(_mk("seo", "Add a meta description", "No meta description — search engines then invent "
                       "the snippet, hurting click-through.", "Add a compelling <meta name=\"description\"> "
                       "(~150 chars).", "med", route))
    if not (meta.get("viewport") or "").strip():
        out.append(_mk("seo", "Add a responsive viewport meta", "No <meta name=\"viewport\"> — the site "
                       "won't scale on mobile.", "Add <meta name=\"viewport\" content=\"width=device-width, "
                       "initial-scale=1\">.", "high", route))
    if not (dom.get("lang") or "").strip():
        out.append(_mk("a11y", "Set the page language", "The <html> has no lang attribute — screen readers "
                       "and search engines can't tell the language.", "Add lang=\"…\" to <html>.", "med", route))
    h1 = int(dom.get("h1_count") or 0)
    if h1 == 0:
        out.append(_mk("seo", "Add a single <h1>", "No <h1> — the page has no clear primary heading for "
                       "users or search engines.", "Add exactly one descriptive <h1>.", "med", route))
    elif h1 > 1:
        out.append(_mk("seo", "Use exactly one <h1>", f"The page has {h1} <h1>s — dilutes the primary "
                       "heading signal.", "Keep one <h1>; demote the rest to <h2>.", "low", route))
    if not (dom.get("og") or {}):
        out.append(_mk("seo", "Add Open Graph tags", "No Open Graph tags — links shared on social/Slack "
                       "render without a title, image, or description.", "Add og:title, og:description, "
                       "og:image.", "low", route))
    return out


def audit_a11y(dom: dict, route: str) -> list[Proposal]:
    """Accessibility barriers real users hit — from the rendered DOM."""
    out: list[Proposal] = []
    imgs = int(dom.get("images_missing_alt") or 0)
    if imgs:
        out.append(_mk("a11y", f"Add alt text to {imgs} image(s)", "Images without alt are invisible to "
                       "screen-reader users and hurt SEO.", "Add descriptive alt=\"…\" (or alt=\"\" for "
                       "decorative images).", "med", route))
    inputs = int(dom.get("inputs_missing_label") or 0)
    if inputs:
        out.append(_mk("a11y", f"Label {inputs} form field(s)", "Form inputs without a label can't be used "
                       "with a screen reader and hurt usability.", "Associate each input with a <label> (or "
                       "aria-label).", "med", route))
    btns = int(dom.get("buttons_missing_name") or 0)
    if btns:
        out.append(_mk("a11y", f"Name {btns} button/link(s)", "Buttons/links with no accessible name "
                       "(icon-only, no aria-label) are unusable with assistive tech.", "Add visible text or "
                       "aria-label.", "med", route))
    return out


def audit_performance(dom: dict, route: str) -> list[Proposal]:
    """A coarse page-weight signal — enough to flag an obviously heavy page."""
    out: list[Proposal] = []
    kb = int((dom.get("transfer_bytes") or 0) / 1024)
    reqs = int(dom.get("request_count") or 0)
    if kb and kb > 3000:
        out.append(_mk("performance", f"Trim the page weight (~{kb} KB)", f"The page transfers ~{kb} KB — "
                       "slow on mobile/3G and hurts conversion.", "Compress/resize images, code-split, defer "
                       "non-critical JS.", "med", route))
    if reqs and reqs > 100:
        out.append(_mk("performance", f"Reduce requests ({reqs})", f"The page makes {reqs} requests — each "
                       "adds latency.", "Bundle, lazy-load, and drop unused third-party scripts.", "low", route))
    return out


async def audit_links(dom: dict, base_url: str, check_link, cap: int = 40) -> list[Proposal]:
    """Broken links — the most objectively bad, most user-visible defect. `check_link(url)->status|None`
    is injected (httpx in prod). Deduped, capped so a huge nav doesn't fan out unboundedly."""
    route = urlparse(base_url).path or "/"
    seen: set[str] = set()
    broken: list[tuple[str, int | None]] = []
    for href in (dom.get("links") or []):
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        full = urljoin(base_url, href)
        if urlparse(full).scheme not in ("http", "https") or full in seen:
            continue
        seen.add(full)
        if len(seen) > cap:
            break
        status = await check_link(full)
        if status is not None and status >= 400:
            broken.append((full, status))
    out: list[Proposal] = []
    for full, status in broken:
        out.append(_mk("links", f"Fix a broken link ({status})", f"{full} returns HTTP {status} — a dead "
                       "link frustrates users and search crawlers.", f"Fix or remove the link to {full}.",
                       "high" if (status or 0) >= 500 else "med", route))
    return out


async def run_audit(base_url: str, *, fetch_dom, check_link) -> tuple[list[Proposal], bool]:
    """The full audit for one URL. `fetch_dom(url)->dict` renders the page (an off-screen browser) and returns
    the deterministic signals; `check_link` probes link targets.

    Returns `(proposals, any_loaded)`. `any_loaded=False` means `fetch_dom` came back empty — the site
    could not be reached — and `proposals` is `[]` for that reason, NOT because the audit ran clean.
    The two used to be indistinguishable ([] either way), which let a mere outage read as "nothing to
    flag" and, downstream, replace real findings with nothing. A caller must check `any_loaded` before
    persisting `proposals` anywhere.

    `check_link=None` runs every check EXCEPT the links. That is not an optimisation: the link
    checker is a plain HTTP client with no session, so on a page reached by signing in it would file
    every internal link as broken (401/403) and crowd out the findings that are real. A caller that
    cannot give the checker the same session as the page passes None rather than lying."""
    dom = await fetch_dom(base_url)
    if not dom:
        return [], False
    route = urlparse(base_url).path or "/"
    props: list[Proposal] = []
    props += audit_seo(dom, route)
    props += audit_a11y(dom, route)
    props += audit_performance(dom, route)
    if check_link is not None:
        props += await audit_links(dom, base_url, check_link)
    # de-dup by id (a signal can surface twice) preserving order
    uniq: dict[str, Proposal] = {}
    for p in props:
        uniq.setdefault(p.id, p)
    return list(uniq.values()), True
