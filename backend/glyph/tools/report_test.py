"""`report_test` — how the Tester ends: passed or not, a summary, and findings with evidence.

The tool only checks the SHAPE. Code checks the evidence (github/desk_report.tester_verdict) and code
decides the merge: a `passed` without surviving evidence is not a pass."""
from __future__ import annotations

from pydantic import BaseModel, Field

from glyph.tools.base import Tool
from glyph.tools.report_investigation import Finding


class ReportTestArgs(BaseModel):
    passed: bool = Field(..., description="Is the problem gone, with nothing near it broken?")
    summary: str = Field(..., description="Two or three sentences, in English: what you tried and what you saw.")
    findings: list[Finding] = Field(default_factory=list,
                                    description="What you saw, each with evidence — needed for a pass too.")


class ReportTestTool(Tool):
    name = "report_test"
    description = ("Finish the test: passed or not, a short summary, and what you saw — each finding with "
                   "evidence (a command's output, text the browser read, a file and lines). A verdict "
                   "without evidence counts for nothing.")
    args_model = ReportTestArgs
    ends_turn_on_ok = False

    async def run(self, args: ReportTestArgs) -> dict:
        return {"ok": True, "report": args.model_dump()}
