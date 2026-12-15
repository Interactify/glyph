"""The goal-gap finding-source. Given the site's overall GOAL plus what it currently SHOWS (screenshots
+ page text), it proposes concrete product INITIATIVES — features to add or content to refresh that
would better serve the goal (a missing contact form, a stale blog, no clear CTA). These are subjective
feature-level moves, not code fixes: the human is the gate.

Injected `llm`, so it is testable without a model. Mirrors improve/review.py + improve/design_review.py
(the two existing subjective finding-sources)."""
from __future__ import annotations

import hashlib
import json
import re

from glyph.knowledge.improve import Proposal

_SYSTEM = """You are a product & growth strategist reviewing a website against its stated GOAL. You are
given the goal and how the site actually looks and reads (screenshots + page text). Propose concrete,
high-value INITIATIVES that would better serve the goal —
things to ADD or meaningfully improve at the product level (e.g. a missing contact form, a stale/empty
blog, a weak or absent call-to-action, a missing landing page, missing social proof). These are
features, not code nitpicks. For each, tie it explicitly to the goal and estimate effort.

NEVER SPEAK FOR A REAL CLIENT. Do not propose anything that attributes words, names, logos, ratings or
results to an identifiable real customer — testimonials, quotes, client logo walls, reviews, awards,
press mentions, or figures presented as results achieved for a named client. The owner's clients did
not agree to be published by you, and an invented one is a false claim about real people.

Case studies and example work ARE welcome — as ARCHETYPES. Propose them as "how we typically approach a
KIND of customer": for an online shop, for a car dealer, for a hairdresser, for a software company.
Say so in the proposal. That respects real clients' privacy and is honest, useful content in its own
right, because it shows how the team actually works rather than who it once worked for.

Return a JSON array (max 6 items) and NOTHING else:
[{"title":"short imperative title","rationale":"how this serves the GOAL","planned_change":"what to build/change, concretely","effort":"small|medium|large"}]
If the site already serves its goal well and nothing is genuinely worth adding, return []."""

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


def make_initiative_finder(llm):
    async def find_initiatives(goal: str, shots: list[dict] | None,
                               page_text: str) -> list[Proposal]:
        goal = (goal or "").strip()
        if not goal:                                       # no anchor → no gap analysis
            return []
        shots = [s for s in (shots or []) if s.get("data_url")]
        content: list[dict] = [{"type": "text", "text": (
            f"# GOAL of the site\n{goal}\n\n"
            f"# What the site SHOWS (visible page text)\n{(page_text or '(none captured)')[:6000]}")}]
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
            title = str(it.get("title") or "").strip()[:120]
            if not title:
                continue
            pid = hashlib.sha1(f"initiative|{title}".encode("utf-8")).hexdigest()[:16]
            if pid in seen:
                continue
            seen.add(pid)
            effort = str(it.get("effort") or "medium").strip().lower()
            risk = {"small": "low", "large": "high"}.get(effort, "med")
            out.append(Proposal(id=pid, category="initiative", area="", title=title,
                                rationale=str(it.get("rationale") or ""),
                                planned_change=str(it.get("planned_change") or ""),
                                tier="subjective", source={"effort": effort}, est_risk=risk,
                                status="proposed", found_by="model"))
        return out
    return find_initiatives
