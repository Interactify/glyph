"""Tool abstraction: every tool exposes a Pydantic args model (single source of
truth for the JSON schema we hand the LLM) and an async ``run``."""
from __future__ import annotations

import re
from abc import ABC, abstractmethod

from pydantic import BaseModel

#: Fragments of tool-call syntax leaking into a field that is supposed to hold prose. A "question"
#: made of these is a mis-parsed tool call, not something a person can answer — and since asking a
#: human has NO timeout (see `waits_for_human`), putting one in front of the user blocks the run
#: forever behind a prompt that means nothing. (Seen in the wild: "<parameter=query>".)
MALFORMED_TOOL_CALL = re.compile(r"<\s*/?\s*(?:function|parameter|tool_call)\b", re.IGNORECASE)


class Tool(ABC):
    name: str
    description: str
    args_model: type[BaseModel]

    #: Does this tool block on a HUMAN rather than on a machine? The run loop bounds every tool with
    #: TOOL_TIMEOUT so a hung subprocess can't stall a run — but that clock is meaningless for a
    #: question waiting on a person, who may be in a meeting. Timing one out doesn't rescue the run: the
    #: answer is still missing, and the model proceeds on a guess. Tools that set this wait as long as
    #: it takes; the user cancels the run if they've changed their mind.
    waits_for_human: bool = False
    #: This tool's work is bounded by a SUB-AGENT's own limits (its step cap and loop guards), not by
    #: the generic tool timeout. That timeout exists to catch a hung subprocess; a sub-agent
    #: investigating a codebase is not one. Observed: both delegated reviewers on a real session were
    #: killed at exactly 180s, and the orchestrator did all the work itself instead.
    runs_a_subagent: bool = False
    #: A successful call queues THIS session's next run, which cannot start until the calling turn
    #: ends — so the loop ends the turn after this call's round (`loop._close_handed_off_turn`).
    #: Anything the model did after it would be spent waiting on itself.
    ends_turn_on_ok: bool = False

    @abstractmethod
    async def run(self, args: BaseModel) -> dict:
        """Execute the tool with validated args, returning a JSON-serialisable dict."""

    def json_schema(self) -> dict:
        """OpenAI/Ollama tool-calling schema, derived from the Pydantic model.

        Sanitised (see ``schema_sanitize``) so weak local models and grammar
        compilers get a lean, self-contained schema — no ``$ref``/``title``/
        nullable-``anyOf`` noise."""
        from glyph.tools.schema_sanitize import sanitize_schema

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": sanitize_schema(self.args_model.model_json_schema()),
            },
        }


class ToolRegistry:
    """Holds a run's tools and decides which of them the model is SHOWN.

    Every schema in `schemas()` rides in every turn's prompt, so a registry built with a *core*
    shows only those tools and hides the rest: measured before this, a plain run carried 46 schemas
    (~10,670 tokens) before the person's first word. Hidden is not gone — `get()` still returns a
    hidden tool, so a call to it by name is dispatched, and `activate_tools` exposes one the moment
    the run's evidence (or `find_tool`) says it is needed. `revision` bumps whenever the shown set
    changes so the loop rebuilds the schemas (and a strict tool grammar) for the next turn.

    `core=None` — a registry never restricted — shows everything, exactly as before."""

    def __init__(self, tools: list[Tool] | None = None, core=None):
        self._tools: dict[str, Tool] = {}
        self._hidden: set[str] = set()
        self.revision = 0
        for tool in tools or []:
            self.register(tool)
        if core is not None:
            self.restrict_to(core)

    def register(self, tool: Tool) -> None:
        # Hiding is decided by `restrict_to` over the names present at that moment, so a NEW name
        # registered afterwards is shown — it was added for this run on purpose (diagnose's
        # save_orientation). Re-registering an existing name keeps whatever state that name had.
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def remove(self, name: str) -> None:
        """Take a tool out altogether. Not hidden: a removed tool cannot be dispatched by name or
        brought back by `find_tool` — how a read-only run (the second opinion) is made read-only."""
        if self._tools.pop(name, None) is None:
            return
        self._hidden.discard(name)
        self.revision += 1          # the shown set, or find_tool's listing of the hidden, changed

    def restrict_to(self, core) -> None:
        """Show only the tools named in `core`; hide every other one. A core name with no tool
        behind it (disabled by the project, gated out by engine detection) is simply not there."""
        hidden = set(self._tools) - set(core)
        if hidden != self._hidden:
            self._hidden = hidden
            self.revision += 1

    def activate_tools(self, names) -> list[str]:
        """Expose the named hidden tools. Returns those newly exposed; bumps `revision` iff any."""
        newly = [n for n in dict.fromkeys(names) if n in self._hidden]
        if newly:
            self._hidden.difference_update(newly)
            self.revision += 1
        return newly

    def hidden(self) -> list[Tool]:
        return [t for name, t in self._tools.items() if name in self._hidden]

    def schemas(self) -> list[dict]:
        return [t.json_schema() for name, t in self._tools.items() if name not in self._hidden]
