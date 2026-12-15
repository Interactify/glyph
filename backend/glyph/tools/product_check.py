"""`product_check` — what an Improve button did, asked for in words or run on the rhythm.

Decisions stay controls; instructions become tools (memory `decisions-stay-controls`). Scan, audit
the running site, walk its routes, review its design, test it as a user: each was a button that
sent the server off to do one thing. This tool reaches the SAME code (`server._improve_*_core`,
through `engine.product_checks`), so a check the person asks for in words — or the `survey` rhythm
runs at night — is exactly the check the button ran. What a model judges goes through the second
check before it is listed; a measurement is written as it always was.

A user test is started only when the person asks: it drives an interactive session with a browser,
so in a run nobody is watching it is refused.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from glyph.tools.base import Tool

_NA = {"ok": False, "error": "product checks are not available in this context"}


class ProductCheckArgs(BaseModel):
    kind: Literal["scan", "audit", "uxwalk", "design", "usertest"] = Field(
        ..., description="scan: the code scanners; audit: links/SEO/a11y/weight of the running "
                         "site; uxwalk: review each route; design: review the rendered UI; "
                         "usertest: a session that uses the product as a user.")
    quote: str = Field(..., description="The person's words asking for it (or the rhythm's).")
    part: str = Field(default="", description="design: the repository the area is in.")
    area: str = Field(default="", description="design: the folder the UI lives in.")
    surface: str = Field(default="", description="Which surface to look at; empty = the first.")


class ProductCheckTool(Tool):
    name = "product_check"
    description = ("Run one product check — scan, audit, uxwalk, design or usertest. Reports what it "
                   "found, listed and held, or why not.")
    args_model = ProductCheckArgs
    #: The walks and reviews drive a browser and a judge; the loop's TOOL_TIMEOUT must not cut them.
    timeout_s = 1800.0

    def __init__(self):
        self.project_id = ""      # wired per run by the engine
        self.runner = None        # engine.product_checks
        self.unattended = None    # () -> bool, read when the tool runs
        #: async () -> the person's own messages in this session (a rhythm's run: its task, which
        #: carries the rhythm's words). A quote is shown as the person's only when it is in them.
        self.messages_provider = None

    async def _said(self, quote: str) -> bool:
        if not quote.strip() or self.messages_provider is None:
            return False
        from glyph.knowledge.requirements import quote_in
        return quote_in(quote, await self.messages_provider())

    async def run(self, args: ProductCheckArgs) -> dict:
        if not self.project_id or self.runner is None:
            return _NA
        unattended = bool(self.unattended()) if callable(self.unattended) else False
        quote = (args.quote or "").strip()
        # The model writes this argument: it is logged as the person's words only when they are.
        said = await self._said(quote)
        out = await self.runner(self.project_id, args.kind, quote=quote if said else "",
                                part=(args.part or "").strip(), area=(args.area or "").strip(),
                                surface=(args.surface or "").strip(), unattended=unattended)
        if quote and not said and isinstance(out, dict):
            out = {**out, "quote_not_theirs": "the quote is not in the person's words, so it was "
                                              "not recorded as theirs"}
        return out
