"""Phase 4: the RESEARCH finding-source — web-research-backed improvements. Given one area's code, it
searches the web for relevant best practices/approaches and asks the LLM to turn the findings + code
into concrete `research`-category proposals (subjective tier — the human decides). Both llm and search
are injected, so it is testable without a model or network."""
from __future__ import annotations

import hashlib

from glyph.knowledge.improve import Proposal
from glyph.improve.review import _extract_array

_SYSTEM = """You propose RESEARCH-BACKED improvements to ONE area of a codebase, grounded in the web
findings provided. Each proposal must be concrete and justified by the findings (name the specific
idea/approach, not just "modernize"). Return a JSON array (max 5 items) and NOTHING else:
[{"category":"research","title":"short imperative title","rationale":"what the research suggests + why","planned_change":"what to change, concretely","url":"the most relevant source url"}]
If the findings don't support a concrete, worthwhile improvement, return []."""


def _fmt_results(results) -> str:
    return "\n".join(f"- {r.get('title', '')} ({r.get('url', '')}): {r.get('content', '')}"
                     for r in (results or [])[:8])


def make_researcher(llm, search):
    async def research_area(area: str, code: str) -> list[Proposal]:
        topic = (area or "").strip()
        if not topic:
            return []
        query = f"best practices and improvements for: {topic[:200]}"   # a paragraph makes a poor search query
        try:
            results = await search(query)
        except Exception:
            results = []
        if not results:                      # no research without web grounding
            return []
        user = (f"# area: {area or 'the project'}\n\nWeb findings:\n{_fmt_results(results)}\n\n"
                f"Code:\n{(code or '')[:8000]}")
        turn = await llm.complete([{"role": "system", "content": _SYSTEM},
                                   {"role": "user", "content": user}], [], None)
        urls = [r.get("url") for r in results if r.get("url")]
        out: list[Proposal] = []
        seen: set[str] = set()
        for it in _extract_array(turn.content):
            if not isinstance(it, dict):
                continue
            title = str(it.get("title") or "").strip()[:120]
            if not title:
                continue
            pid = hashlib.sha1(f"research|{area}|{title}".encode("utf-8")).hexdigest()[:16]
            if pid in seen:
                continue
            seen.add(pid)
            src_url = str(it.get("url") or (urls[0] if urls else ""))
            out.append(Proposal(id=pid, category="research", area=area, title=title,
                                rationale=str(it.get("rationale") or ""),
                                planned_change=str(it.get("planned_change") or ""),
                                tier="subjective",
                                source={"area": area, "url": src_url, "research_urls": urls[:5]},
                                est_risk="med", status="proposed", found_by="model"))
        return out
    return research_area
