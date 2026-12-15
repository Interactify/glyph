"""`report_fix` — how a fix run ends: what it changed and which of the repository's checks proves it,
or that no change is needed and why.

The tool only checks the SHAPE. The Worker never commits: code commits exactly the files it names,
measures the change, runs the proof itself and sends it to the Tester (github/desk_fix.py)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from glyph.tools.base import Tool


class ReportFixArgs(BaseModel):
    summary: str = Field(..., description="One paragraph, in English: what you changed and why it fixes the issue.")
    outcome: Literal["fixed", "no_change"] = Field(
        ..., description="'fixed' when you changed files; 'no_change' when nothing should change.")
    reason: str = Field(default="", description="no_change: why nothing should change.")
    proof_check: str = Field(default="", description="Which repo_check name proves the fix (fails before, passes after).")
    files: list[str] = Field(default_factory=list, description=(
        "fixed: every file your change consists of — the fix and its test — relative to the repository "
        "root. Only these are committed; build output and anything else a command wrote stays out."))


class ReportFixTool(Tool):
    name = "report_fix"
    description = ("Finish the fix: a short summary, outcome 'fixed' with the files it consists of (and which "
                   "repo_check proves it), or 'no_change' with the reason. Glyph commits exactly those files "
                   "and tests the change itself.")
    args_model = ReportFixArgs
    ends_turn_on_ok = False

    async def run(self, args: ReportFixArgs) -> dict:
        if args.outcome == "fixed":
            bad = [f for f in args.files if f.startswith("/") or ".." in f.replace("\\", "/").split("/")]
            if not args.files:
                return {"ok": False, "error": "List in `files` the files your fix consists of (the fix and "
                                              "its test), relative to the repository root — only those are committed."}
            if bad:
                return {"ok": False, "error": "`files` are relative to the repository root, inside it: "
                                              + ", ".join(bad)}
        return {"ok": True, "report": args.model_dump()}
