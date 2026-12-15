"""CLI spike — run the agent loop against a real Ollama model with both tools.

This exists to validate M1's core risk before any UI: can a medium local model
actually drive shell + browser to completion? Usage:

    python -m glyph.cli_spike "your task here"
"""
from __future__ import annotations

import asyncio
import sys

from glyph import config
from glyph.agent.llm import OllamaClient
from glyph.agent.loop import run_agent
from glyph.tools.base import ToolRegistry
from glyph.tools.browser import BrowserTool
from glyph.tools.shell import ShellTool


def make_emit():
    def emit(e):
        t = e.type
        if t == "run_started":
            print(f"[task] {e.task}\n", flush=True)
        elif t == "assistant_token":
            print(e.delta, end="", flush=True)
        elif t == "tool_call_start":
            print(f"\n  → {e.tool}({e.args_raw})", flush=True)
        elif t == "tool_call_result":
            print(f"  {'✓' if e.ok else '✗'} {e.summary}", flush=True)
        elif t == "assistant_message_complete":
            print(flush=True)
        elif t == "run_finished":
            print("\n[done]", flush=True)
        elif t == "run_error":
            print(f"\n[error] {e.message}", flush=True)

    return emit


async def main():
    task = " ".join(sys.argv[1:]) or "Print the current working directory and list its files."
    browser = BrowserTool()
    registry = ToolRegistry([ShellTool(), browser])
    llm = OllamaClient(model=config.MODEL, base_url=config.OLLAMA_BASE_URL)
    try:
        await run_agent(task, llm, registry, make_emit(), max_steps=config.MAX_STEPS)
    finally:
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
