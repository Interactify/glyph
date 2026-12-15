"""The VISUAL design reviewer — the subjective finding-source that looks at the rendered app, not its
code. Given screenshots of a running page it proposes concrete design improvements (visual hierarchy,
spacing, colour/contrast, typography, layout, responsiveness, a11y). Injected llm + capture, so it is
testable without a real browser or model. (Distinct from review.py, which critiques source code.)"""
from __future__ import annotations

import hashlib
import json
import re

from glyph.knowledge.improve import Proposal

_VISUAL = {"ui", "ux", "design"}

_SYSTEM = """You are a senior product designer reviewing the RENDERED screens of an app (you are shown
screenshots, sometimes at more than one viewport). Propose concrete, high-value DESIGN improvements in
the requested categories ONLY — judge what you can SEE: visual hierarchy, spacing/alignment, colour and
contrast, typography, layout, consistency, responsiveness across the viewports shown, and obvious
accessibility issues. Be specific about WHERE on the screen. No code-level nitpicks.

Never propose adding content that speaks for an identifiable real customer (testimonials, quotes,
client names or logos, ratings) — that isn't yours to write. Propose the layout, not the claim.

Return a JSON array (max 6 items) and NOTHING else:
[{"category":"<one of the requested>","title":"short imperative title","rationale":"what's wrong / why it helps","planned_change":"the concrete design change"}]
If nothing is genuinely worth changing, return []."""

_ARR_RE = re.compile(r"\[.*\]", re.DOTALL)


def _extract_array(text: str):
    m = _ARR_RE.search(text or "")
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except (json.JSONDecodeError, TypeError):
        return []
    return data if isinstance(data, list) else []


def make_design_reviewer(llm):
    """The caller supplies already-captured screenshots — a list of
    {"label": str, "data_url": "data:image/png;base64,..."} — so this stays pure over the model and the
    endpoint owns capture + its own "could not load the page" error path."""
    async def design_review(area: str, url: str, shots: list[dict], categories) -> list[Proposal]:
        cats = [c for c in categories if c in _VISUAL]
        shots = [s for s in (shots or []) if s.get("data_url")]
        if not cats or not shots:                         # nothing rendered → no visual review possible
            return []
        content: list[dict] = [{"type": "text", "text": (
            f"# area: {area or 'the whole app'}\nRequested categories: {', '.join(cats)}\n"
            f"URL: {url}\nViewports shown: {', '.join(s.get('label', 'view') for s in shots)}")}]
        for s in shots:
            content.append({"type": "text", "text": f"[{s.get('label', 'view')}]"})
            content.append({"type": "image_url", "image_url": {"url": s["data_url"]}})
        turn = await llm.complete([{"role": "system", "content": _SYSTEM},
                                   {"role": "user", "content": content}], [], None)
        out: list[Proposal] = []
        seen: set[str] = set()
        for it in _extract_array(turn.content):
            if not isinstance(it, dict):
                continue
            cat = it.get("category")
            if cat not in cats:                           # ignore categories not requested
                continue
            title = str(it.get("title") or "").strip()[:120]
            if not title:
                continue
            pid = hashlib.sha1(f"design|{area}|{cat}|{title}".encode("utf-8")).hexdigest()[:16]
            if pid in seen:
                continue
            seen.add(pid)
            out.append(Proposal(id=pid, category=cat, area=area, title=title,
                                rationale=str(it.get("rationale") or ""),
                                planned_change=str(it.get("planned_change") or ""),
                                tier="subjective", source={"area": area, "url": url, "visual": True},
                                est_risk="med", status="proposed", found_by="model"))
        return out
    return design_review
