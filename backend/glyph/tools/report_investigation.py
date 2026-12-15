"""`report_investigation` — how an investigation ends: what it found, each finding with its evidence.

The tool only checks the report's SHAPE. What it says reaches GitHub only after code has checked every
piece of evidence against the commit and this run's own recorded tool results
(github/desk_report.py); the model never writes to GitHub itself."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from glyph.tools.base import Tool


class Evidence(BaseModel):
    kind: Literal["permalink", "command", "browser_text", "screenshot"]
    path: str = Field(default="", description="permalink: the file, relative to the repository root.")
    start: int = Field(default=0, description="permalink: first line.")
    end: int = Field(default=0, description="permalink: last line.")
    quote: str = Field(default="", description="command / browser_text: the exact text, copied.")
    file: str = Field(default="", description="screenshot: the path the browser returned.")


class Finding(BaseModel):
    claim: str
    evidence: list[Evidence] = Field(..., min_length=1)


class ReportArgs(BaseModel):
    summary: str = Field(..., description="Two or three sentences: what the issue is about and what you found.")
    reproduced: bool = Field(..., description="Did you see the problem happen yourself?")
    findings: list[Finding] = Field(default_factory=list)
    question: str = Field(default="", description="At most one question for the issue, if you need an answer.")


#: Sentences about the run's own situation, not the issue (30/11: an answer said "I could not get past
#: the login screen (no credentials available to me)" and asked the reporter for a test login after
#: the prompt told it not to). First person, Glyph by name, or the environment the run sits in — an
#: issue ABOUT a login or a container still reads as itself.
_ENVIRONMENT = re.compile(
    r"\bGlyph\b"
    r"|\bI (?:could not|couldn't|cannot|can't|can not|was unable to|was not able to|did not manage to) "
    r"(?!reproduce)"                                   # "I could not reproduce it" is about the issue
    r"|\b(?:available|given|provided) to me\b"
    r"|\b(?:this|my|the) (?:environment|sandbox|working copy|copy of the repository)\b"
    r"|\bcontainers? (?:is|are|was|were) (?:not running|down|stopped)\b"
    r"|\btest (?:login|account|user|credentials?)\b"
    r"|\b(?:npm ci|composer install|command not found)\b"
    r"|\bnode_modules (?:is|are) (?:not installed|missing)\b", re.IGNORECASE)
MAX_REJECTIONS = 2


def _sentences(text: str) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?])\s+", (text or "").strip()) if x]


def environment_talk(text: str) -> list[str]:
    """The sentences of `text` that talk about the run or its environment instead of the issue."""
    return [x for x in _sentences(text) if _ENVIRONMENT.search(x)]


def without_environment_talk(text: str) -> str:
    return " ".join(x for x in _sentences(text) if not _ENVIRONMENT.search(x))


class ReportInvestigationTool(Tool):
    name = "report_investigation"
    description = ("Finish the investigation: a short summary, whether you reproduced it, each finding "
                   "with its evidence (a file and lines, a command's output, text the browser read, or "
                   "a screenshot), and at most one question. A finding without evidence is dropped.")
    args_model = ReportArgs
    ends_turn_on_ok = False

    def __init__(self):
        super().__init__()
        self._rejected = 0

    async def run(self, args: ReportArgs) -> dict:
        # The report is posted on the issue, which holds only the issue (30/11). Asked to rewrite
        # twice; then the sentences are taken out by code, so a run is never lost to a false match.
        texts = [args.summary, args.question] + [f.claim for f in args.findings]
        talk = [x for t in texts for x in environment_talk(t)]
        if talk and self._rejected < MAX_REJECTIONS:
            self._rejected += 1
            return {"ok": False, "error": (
                "The report is posted on the issue for the people working on it, so it holds only what "
                "concerns the problem — not you, Glyph, this environment, or what you could not run. Rewrite "
                "these sentences without that (leave out a question that asks for access or setup), then "
                "call report_investigation again:\n" + "\n".join(f"- {x}" for x in talk))}
        if talk:
            args.summary = without_environment_talk(args.summary)
            if environment_talk(args.question):
                args.question = ""
            args.findings = [f for f in args.findings if not environment_talk(f.claim)]
        # The report as the tool ACCEPTED it — after the loop repaired the model's arguments (a
        # ```json fence, a trailing </tool_call>) and pydantic coerced the types. The desk reads this,
        # never the raw arguments, so what was accepted is what is judged.
        return {"ok": True, "report": args.model_dump()}
