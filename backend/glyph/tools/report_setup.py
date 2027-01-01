"""`report_setup` — how a setup run ends: the recipe, or what the machine does not have.

The tool refuses what code can already see is wrong (a quote the file does not hold, a command that
reaches outside the copy), so the run can mend it. Whether the recipe WORKS is decided afterwards, in a
fresh copy, by running the tests (github/desk_setup.py)."""
from __future__ import annotations

from pydantic import Field

from glyph.github.desk_recipe import Recipe, Source, Step, problems
from glyph.tools.base import Tool


class ReportSetupArgs(Recipe):
    versions: list[Source] = Field(default_factory=list, description=(
        "Each language or program version you chose and where the repository says so. Leave a version out "
        "when the repository says nothing about it."))
    install: list[Step] = Field(default_factory=list, description=(
        "The commands that set a fresh copy up, in order. They run once per copy."))
    build: list[Step] = Field(default_factory=list, description=(
        "Only commands the tests need that turn the SOURCE into files (a compile, a bundle). They run again "
        "for every version of the code. Most repositories need none."))
    path: list[str] = Field(default_factory=list, description=(
        "Folders with the programs the tests use, put first in PATH: relative to the repository root "
        "(`.venv/bin`), or the full path of an installed version (`…/node/v22.1.0/bin`)."))
    missing: list[Source] = Field(default_factory=list, description=(
        "Only when the tests cannot run on this machine: each program it does not have, and where the "
        "repository asks for it."))


class ReportSetupTool(Tool):
    name = "report_setup"
    description = ("Finish the setup: the commands that make a fresh copy of this repository run its tests, the "
                   "versions with the file and words that say so, and the folders to put in PATH. Glyph "
                   "repeats it in a fresh copy and runs the tests there.")
    args_model = ReportSetupArgs
    ends_turn_on_ok = False

    def __init__(self, root: str = ""):
        self.root = root
        self.person_roots: list[str] = []

    async def run(self, args: ReportSetupArgs) -> dict:
        bad = problems(args, self.root, self.person_roots)
        if bad:
            return {"ok": False, "error": "Mend this and report again:\n- " + "\n- ".join(bad)}
        return {"ok": True, "report": args.model_dump()}
