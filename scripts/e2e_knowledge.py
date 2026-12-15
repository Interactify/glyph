"""E2E for M2 self-improvement: seed a memory fact, then ask the real model for
it — proving learned knowledge is injected into context AND actually used.
"""
import asyncio
import tempfile

from glyph import config
from glyph.agent.llm import OllamaClient
from glyph.agent.orchestrator import run_task
from glyph.knowledge.store import KnowledgeStore
from glyph.tools.base import ToolRegistry
from glyph.tools.browser import BrowserTool
from glyph.tools.shell import ShellTool

SECRET = "XYZZY-42"


async def main():
    tmp = tempfile.mkdtemp(prefix="glyph-know-")
    store = KnowledgeStore(global_dir=f"{tmp}/global", project_dir=f"{tmp}/proj")
    store.append_memory(f"The project magic word is {SECRET}.", "global")

    browser = BrowserTool(headless=True)
    registry = ToolRegistry([ShellTool(), browser])
    llm = OllamaClient(model=config.MODEL, base_url=config.OLLAMA_BASE_URL)

    final = {"text": ""}

    def emit(e):
        if e.type == "assistant_message_complete":
            final["text"] = e.content
        elif e.type == "knowledge_learned":
            print(f"  🧠 learned: skills={e.skills} memory={e.memory}", flush=True)

    try:
        await run_task(
            "What is the project magic word? Answer directly — you do not need any tools.",
            llm, registry, store, emit, max_steps=6,
        )
    finally:
        await browser.close()

    print("final answer:", final["text"])
    assert SECRET in final["text"], f"expected {SECRET} in answer (injected knowledge not used)"
    print("E2E OK — seeded memory was injected and used by the real model")


if __name__ == "__main__":
    asyncio.run(main())
