"""The run's own code_search reaches every part of the project, as its files and shell do.

Found live (session 4009c88d, 2026-10-11): a review of a four-repository project, working directory
`acme-api`. The shell read `acme-render-v2/src` fine; `files` would have too; the
orchestrator's code_search refused it as "outside the working directory". The engine handed
`part_roots` to the main registry's `files` and never to its `code_search` — every sub-agent got
both, so only the run's own search was blind to its siblings.
"""
from glyph.agent.engine import Engine


async def test_the_runs_own_code_search_is_handed_the_projects_parts(tmp_path):
    from glyph.agent.llm import AssistantTurn
    from glyph.builtin.tools import CodeSearchArgs, CodeSearchTool, FilesTool
    from glyph.knowledge.store import KnowledgeStore
    from glyph.persistence.db import Database
    from glyph.tools.base import ToolRegistry
    from glyph.tools.shell import ShellTool

    api = tmp_path / "api"; api.mkdir()
    web = tmp_path / "web"; (web / "src").mkdir(parents=True)
    (web / "src" / "render.js").write_text("execSync('ls')\n")
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(api))
    await db.create_part("p1", "web", str(web))
    await db.create_session("s1", "p1", "Review")
    await db.set_session_working_dir("s1", str(api))

    seen: list = []

    def registry_factory(store=None, disabled=None):
        search = CodeSearchTool()
        seen.append(search)
        return ToolRegistry([ShellTool(), FilesTool(), search])

    class _LLM:
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            return AssistantTurn(content="done", tool_calls=[])

    eng = Engine(db=db, llm_factory=lambda model=None: _LLM(),
                 registry_factory=registry_factory,
                 store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                 broadcast=lambda e: None, reflect_enabled=lambda: False)
    eng.start()
    await eng.enqueue("s1", "p1", "review all four repositories")
    await eng.resume()
    await eng.queue_idle()

    assert seen, "the registry was never built"
    main = seen[0]
    assert str(web) in main.part_roots, main.part_roots
    res = await main.run(CodeSearchArgs(pattern="execSync", path=str(web / "src")))
    assert res["ok"], res
    assert "render.js" in str(res)
    await db.close()
