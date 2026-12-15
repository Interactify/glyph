"""`report_hunt` — how a hunt ends: what the part is for, in one sentence, and what is broken, each
finding with evidence. Only findings whose evidence code can check become GitHub issues
(github/desk_hunt.py); a screenshot alone never does."""
from __future__ import annotations

from pydantic import BaseModel, Field

from glyph.tools.base import Tool
from glyph.tools.report_investigation import Finding, MAX_REJECTIONS, environment_talk


class HuntFinding(Finding):
    steps: str = Field(
        default="",
        description="Concrete reproduction steps (what you clicked, visited, or called) when applicable.",
    )
    expected: str = Field(
        default="",
        description="What should happen instead, in one sentence.",
    )


class ReportHuntArgs(BaseModel):
    purpose: str = Field(..., description="One sentence, in English: what this part is for.")
    summary: str = Field(..., description="Two or three sentences: what you tried and what you found.")
    findings: list[HuntFinding] = Field(default_factory=list, description="What is broken, each with evidence.")


class ReportHuntTool(Tool):
    name = "report_hunt"
    description = ("Finish the hunt: what the part is for, a short summary, and each concrete bug you found "
                   "with evidence (text the browser read, a check's output, a file and lines) plus reproduction "
                   "steps and expected behaviour. No evidence, no issue.")
    args_model = ReportHuntArgs
    ends_turn_on_ok = False

    def __init__(self):
        super().__init__()
        self._rejected = 0

    async def run(self, args: ReportHuntArgs) -> dict:
        texts = [args.purpose, args.summary] + [
            t for f in args.findings for t in (f.claim, f.steps, f.expected) if t
        ]
        talk = [x for t in texts for x in environment_talk(t)]
        if talk and self._rejected < MAX_REJECTIONS:
            self._rejected += 1
            return {"ok": False, "error": (
                "Each finding becomes a GitHub issue for the team, so write only about the product in "
                "ordinary user terms (say 'a signed-in user', never 'Glyph' or 'glyph-user', and leave out "
                "this environment or working copy). Rewrite these sentences, then call report_hunt again:\n"
                + "\n".join(f"- {x}" for x in talk))}
        return {"ok": True, "report": args.model_dump()}
