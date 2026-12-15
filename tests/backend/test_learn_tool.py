from glyph.knowledge.store import KnowledgeStore
from glyph.tools.learn import LearnTool, LearnArgs


def _store(tmp_path):
    return KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))


async def test_learn_saves_skill_to_project(tmp_path):
    store = _store(tmp_path)
    tool = LearnTool(store)
    out = await tool.run(LearnArgs(
        name="find-train-times",
        instructions="Open dsb.dk, search station, read the departure board.",
        when="when the user asks about train departures",
    ))
    assert out["ok"] is True and out["learned"] == "find-train-times"
    assert out["scope"] == "project"
    skills = {s.name: s for s in store.list_skills() if s.tier != "builtin"}
    assert "find-train-times" in skills
    s = skills["find-train-times"]
    assert s.tier == "project"
    assert s.description == "when the user asks about train departures"
    assert "departure board" in s.body


async def test_learn_when_defaults_to_name(tmp_path):
    store = _store(tmp_path)
    out = await LearnTool(store).run(LearnArgs(name="deploy", instructions="run rsync"))
    assert out["ok"] is True
    s = next(s for s in store.list_skills() if s.name == "deploy")
    assert s.description == "deploy"


async def test_learn_global_scope(tmp_path):
    store = _store(tmp_path)
    out = await LearnTool(store).run(LearnArgs(
        name="use-gh", instructions="gh pr create ...", scope="global"))
    assert out["ok"] is True and out["scope"] == "global"
    s = next(s for s in store.list_skills() if s.name == "use-gh")
    assert s.tier == "global"


async def test_learn_without_store_returns_error():
    out = await LearnTool(None).run(LearnArgs(name="x", instructions="y"))
    assert out["ok"] is False
    assert "error" in out


