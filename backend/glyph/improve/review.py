"""Phase 3: the LLM reviewer — the SUBJECTIVE finding-source. Given ONE area's code, it proposes
concrete improvements in the requested subjective categories. Injected llm, so it is testable without
a model."""
from __future__ import annotations

import hashlib
import json
import re

from glyph.knowledge.improve import Proposal

_SUBJECTIVE = {"ui", "ux", "design", "improvement"}

_SYSTEM = """You review ONE area of a codebase and propose concrete, high-value improvements in the
requested categories ONLY. Think like a senior engineer: propose changes actually worth making, not
nitpicks. Each item must be a DISTINCT change — never propose the same idea under two categories, and
avoid near-duplicates that differ only in wording. Return a JSON array (max 6 items) and NOTHING else:
[{"category":"<one of the requested>","title":"short imperative title","rationale":"why it helps","planned_change":"what to change, concretely"}]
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


def make_reviewer(llm):
    async def review_area(area: str, code: str, categories) -> list[Proposal]:
        cats = [c for c in categories if c in _SUBJECTIVE]
        if not cats:
            return []
        user = (f"# area: {area or 'the project'}\nRequested categories: {', '.join(cats)}\n\n"
                f"Code:\n{(code or '')[:12000]}")
        turn = await llm.complete([{"role": "system", "content": _SYSTEM},
                                   {"role": "user", "content": user}], [], None)
        out: list[Proposal] = []
        seen: set[str] = set()
        for it in _extract_array(turn.content):
            if not isinstance(it, dict):
                continue
            cat = it.get("category")
            if cat not in cats:                          # ignore categories not requested
                continue
            title = str(it.get("title") or "").strip()[:120]
            if not title:
                continue
            pid = hashlib.sha1(f"{area}|{cat}|{title}".encode("utf-8")).hexdigest()[:16]
            if pid in seen:
                continue
            seen.add(pid)
            out.append(Proposal(id=pid, category=cat, area=area, title=title,
                                rationale=str(it.get("rationale") or ""),
                                planned_change=str(it.get("planned_change") or ""),
                                tier="subjective", source={"area": area}, est_risk="med", status="proposed", found_by="model"))
        return out
    return review_area
