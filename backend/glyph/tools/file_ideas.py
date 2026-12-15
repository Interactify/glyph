"""`file_ideas` — two or three ideas onto the Improve board, each standing on a source that checks out.

An idea is a claim about a real business, so it is filed only on evidence code can verify:

- a picture claim id (`c-…`) of the CURRENT business picture, with the quote inside one of that
  claim's sources;
- an `http(s)` URL a search in THIS run returned, with the quote inside its title or snippet
  (the run's `seen_sources`, filled by the search tool);
- a `part/rel:line` that resolves in the project's repositories (agent/citations.py), with the quote
  inside that file.

Every quote must be at least 20 characters (knowledge/excerpt.py): a letter or a word is in every
file. Anything else is stripped and counted; an idea left with no source is refused, with the
reason. The idea's own words may be the model's — but every number and every proper name in them
must appear in one of its verified quotes, or the idea is dropped and counted (HARD RULE: never
invent real-world claims — "Maersk and 400 enterprises asked for it" needs a source that says so).
A survivor then meets the same two gates as every model proposal: a rejection the person already made
is refused by its meaning (improve/rejections.py `match_dismissed`), and the list waiting for the
person is capped (improve/attention.py `admit`). What is written is an `initiative` whose source
says it is an idea — the autopilot never builds one (improve/dispatch.py `loop_can_take`): an idea
waits for the person's Build.
"""
from __future__ import annotations

import hashlib
import os
import re
from typing import Optional

from pydantic import BaseModel, Field

from glyph import config
from glyph.agent.citations import Citation, check_citations
from glyph.improve.attention import AWAITING_CAP, admit, full_message
from glyph.improve.rejections import match_dismissed, proposal_text, refusal
from glyph.knowledge.excerpt import MIN_QUOTE, holds, long_enough, unsourced_facts
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.tools.base import Tool

MAX_IDEAS = 3
EMBED_TIMEOUT_S = 10.0
_FILE_REF = re.compile(r"^(?P<path>[^:\s]+/[^:\s]+):(?P<line>\d+)$")


def _proposals_dir(project_id: str) -> str:
    """Where the project's proposal ledger lives (as propose_improvements._project_dir)."""
    return os.path.join(config.GLYPH_HOME, "projects", project_id)


def _id(title: str) -> str:
    return "idea-" + hashlib.sha1(f"initiative|{title.strip().casefold()}".encode("utf-8")).hexdigest()[:16]


class IdeaSource(BaseModel):
    ref: str = Field(..., description="A picture claim id (c-…), a URL one of your searches in this "
                                      "run returned, or part/rel:line.")
    quote: str = Field(..., description="The exact words at that source this idea stands on.")


class Idea(BaseModel):
    title: str = Field(..., description="Short and specific.")
    for_whom: str = Field(default="", description="Who it is for — an archetype, never a named customer.")
    parts: list[str] = Field(default_factory=list, description="Which of the project's repositories it touches.")
    how_we_know: str = Field(default="", description="How we would know it worked.")
    why: str = Field(default="", description="Why, arguing from the sources.")
    sources: list[IdeaSource] = Field(default_factory=list, description="At least one; prefer one from outside the project.")


class FileIdeasArgs(BaseModel):
    ideas: list[Idea] = Field(..., description=f"Two or three ideas; at most {MAX_IDEAS} per call.")


class FileIdeasTool(Tool):
    name = "file_ideas"
    description = (
        f"File two or three ideas (at most {MAX_IDEAS} per call) on the Improve board, each with who "
        "it is for (an archetype — never a named or identifiable real customer, no testimonials, "
        "quotes, logos or figures presented as results for a client), which repositories it touches, "
        "how we would know it worked, and why. Every idea needs at least one source with its exact "
        "quote: a business_picture claim id, a URL one of your searches returned in this run, or "
        "part/rel:line. Each source is checked; one that does not check out is stripped, and an idea "
        "with none left is refused. Ideas wait for the person's Build.")
    args_model = FileIdeasArgs

    def __init__(self):
        self.db = None
        self.project_id = ""
        self.project_dir = ""            # the project's Glyph dir (the picture); ledger: _proposals_dir
        self.session_id = ""
        self.embedder = None
        self.seen_sources: Optional[dict] = None   # url -> "title\nsnippet", this run's searches
        self.rhythm = ""                 # the rhythm words this run came from, when it did

    async def _roots(self) -> list[tuple[str, str]]:
        from glyph.business.picture import picture_parts
        return [(p["name"], p["root_dir"]) for p in await picture_parts(self.db, self.project_id)]

    def _picture(self):
        from glyph.knowledge.business_picture import PictureStore
        return PictureStore(self.project_dir).load() if self.project_dir else None

    def _check(self, src: IdeaSource, pic, roots) -> tuple[dict | None, str]:
        """(verified source, "") or (None, why it was stripped)."""
        ref, quote = (src.ref or "").strip(), " ".join((src.quote or "").split())
        if not quote:
            return None, "no quote"
        if not long_enough(quote):
            return None, (f"a quote must be at least {MIN_QUOTE} characters — a whole phrase from the "
                          "source, not a word or a letter")
        if ref.startswith("c-"):
            claim = pic.claim(ref) if pic is not None else None
            if claim is None:
                return None, "no such claim in the current picture"
            if not any(holds(quote, s.quote) for s in claim.sources):
                return None, "the quote is not in that claim's source"
            return {"ref": ref, "quote": quote, "kind": "claim", "cites": claim.sources[0].ref}, ""
        if ref.startswith(("http://", "https://")):
            seen = self.seen_sources or {}
            if ref not in seen:
                return None, "this run's searches did not return that URL"
            if not holds(quote, seen[ref]):
                return None, "the quote is not in that search result"
            return {"ref": ref, "quote": quote, "kind": "web"}, ""
        m = _FILE_REF.match(ref)
        if not m:
            return None, "not a claim id, a URL from this run, or part/rel:line"
        line = int(m.group("line"))
        [checked] = check_citations([Citation(raw=ref, path=m.group("path"), start=line, end=line)], roots)
        if checked.status == "line_out_of_range":
            return None, "that line does not exist"
        if checked.status != "ok":
            return None, "no such file" if checked.status == "no_such_file" else f"the file is {checked.status}"
        from glyph.business.picture import quote_at_line
        folder, name = os.path.split(checked.resolved)
        if not quote_at_line(folder, name, line, quote):
            return None, "the quote is not at that line of the file"
        return {"ref": ref, "quote": quote, "kind": "file"}, ""

    async def run(self, args: FileIdeasArgs) -> dict:
        if self.db is None or not self.project_id:
            return {"ok": False, "error": "file_ideas is not available in this context"}
        roots = await self._roots()
        names = {n for n, _r in roots}
        pic = self._picture()
        proj = await self.db.get_project(self.project_id) or {}
        known_names = set(names) | {str(proj.get("name") or "")}
        context = [c.sources[0].quote for c in (pic.claims if pic is not None else [])]
        dropped = 0
        written: list[dict] = []
        refused: list[dict] = []
        stripped: list[dict] = []
        candidates: list[Proposal] = []
        for n, idea in enumerate(args.ideas or []):
            title = (idea.title or "").strip() or "(untitled)"
            if n >= MAX_IDEAS:
                refused.append({"title": title, "reason": "too_many",
                                "error": f"at most {MAX_IDEAS} ideas per call — file the best ones"})
                continue
            for_whom, how = (idea.for_whom or "").strip(), (idea.how_we_know or "").strip()
            parts = [p.strip() for p in idea.parts if (p or "").strip()]
            unknown = [p for p in parts if p not in names]
            error = ("a title is required" if title == "(untitled)"
                     else "say who it is for (for_whom) — an archetype" if not for_whom
                     else "say how we would know it worked (how_we_know)" if not how
                     else f"not this project's repositories: {', '.join(unknown)} (the project has: "
                          f"{', '.join(sorted(names)) or 'none'})" if unknown else "")
            if error:
                refused.append({"title": title, "reason": "invalid", "error": error})
                continue
            verified: list[dict] = []
            reasons: list[str] = []
            for src in idea.sources:
                ok, why = self._check(src, pic, roots)
                if ok is None:
                    stripped.append({"idea": title, "ref": (src.ref or "").strip(), "why": why})
                    reasons.append(why)
                else:
                    verified.append(ok)
            if not verified:
                detail = "; ".join(reasons) if reasons else "none was given"
                refused.append({"title": title, "reason": "unsourced",
                                "error": f"no source checked out ({detail}) — an idea needs at least one"})
                continue
            loose = unsourced_facts([title, idea.why or "", for_whom, how],
                                    [v["quote"] for v in verified], context=context,
                                    known_names=known_names)
            if loose:
                dropped += 1
                refused.append({"title": title, "reason": "unsourced_fact", "error": (
                    "names or numbers that none of its quoted sources contains: "
                    f"{', '.join(loose)} — quote a source that says them, or leave them out")})
                continue
            candidates.append(Proposal(
                id=_id(title), category="initiative", area="", title=title,
                rationale=(idea.why or "").strip(),
                planned_change=f"{title} — for {for_whom}; we would know it worked when: {how}",
                tier="subjective", est_risk="med", status="proposed", found_by="model",
                part=parts[0] if len(parts) == 1 else "",
                source={"kind": "idea", "for_whom": for_whom, "parts": parts, "how_we_know": how,
                        "sources": verified,
                        "outside_view": [s["ref"] for s in verified if s["kind"] == "web"],
                        "rhythm": self.rhythm, "session_id": self.session_id}))

        ledger_dir = _proposals_dir(self.project_id)
        matches = await match_dismissed(
            ledger_dir, [proposal_text(c.title, c.planned_change, c.area) for c in candidates],
            [c.id for c in candidates], self.embedder, EMBED_TIMEOUT_S)
        fresh: list[Proposal] = []
        for c, match in zip(candidates, matches):
            if match is not None:
                refused.append({"title": c.title, "reason": "dismissed", "error": refusal(match[0]),
                                "similar_to": match[0].id, "matched_by": match[2]})
            else:
                fresh.append(c)
        if fresh:
            store = ProposalStore(ledger_dir)
            outcome = admit(store.load(), fresh, cap=AWAITING_CAP)
            if outcome.changed:
                store.save(outcome.proposals)
            refused_ids = {p.id for p in outcome.refused}
            already = {p.id for p in outcome.already}
            for c in fresh:
                if c.id in refused_ids:
                    refused.append({"title": c.title, "reason": "full", "error": full_message()})
                elif c.id in already:
                    refused.append({"title": c.title, "reason": "already",
                                    "error": "an idea with this title is already on the board"})
                else:
                    written.append({"id": c.id, "title": c.title,
                                    "sources": [s["ref"] for s in c.source["sources"]]})
        summary = (f"{len(written)} written, {len(refused)} refused, "
                   f"{len(stripped)} source{'s' if len(stripped) != 1 else ''} stripped, "
                   f"{dropped} dropped for a name or number no quoted source holds")
        return {"ok": True, "written": written, "refused": refused, "stripped": stripped,
                "summary": summary}
