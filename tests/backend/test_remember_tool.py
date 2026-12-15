from glyph.knowledge.store import KnowledgeStore
from glyph.tools.remember import RememberTool, RememberArgs


def _store(tmp_path):
    return KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))


async def test_remember_saves_rule_to_project_memory(tmp_path):
    store = _store(tmp_path)
    tool = RememberTool(store)
    out = await tool.run(RememberArgs(rule="Svar altid på dansk"))
    assert out["ok"] is True and out["remembered"] == "Svar altid på dansk"
    # the rule is now durable memory and will be injected into future runs
    assert "Svar altid på dansk" in store.read_memory()["project"]
    assert "Svar altid på dansk" in store.render_context()


async def test_remember_global_scope(tmp_path):
    store = _store(tmp_path)
    await RememberTool(store).run(RememberArgs(rule="Brug altid tabs", scope="global"))
    assert "Brug altid tabs" in store.read_memory()["global"]
