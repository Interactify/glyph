from glyph.builtin.tools import SkillsTool, SkillsArgs
from glyph.knowledge.store import KnowledgeStore
from glyph.knowledge.models import Skill


def _store(tmp_path):
    return KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))


async def test_skills_unavailable_without_store():
    out = await SkillsTool().run(SkillsArgs(action="list"))
    assert out["ok"] is False


async def test_list_returns_menu_without_bodies(tmp_path):
    store = _store(tmp_path)
    store.save_skill(Skill(name="Deploy", description="how to deploy", body="rsync x y", tier="project"))
    t = SkillsTool()
    t.store = store
    out = await t.run(SkillsArgs(action="list"))
    assert out["ok"] is True
    deploy = next(s for s in out["skills"] if s["name"] == "Deploy")
    assert deploy["description"] == "how to deploy"
    assert "body" not in deploy  # the menu is name + description only


async def test_list_query_filters(tmp_path):
    store = _store(tmp_path)
    store.save_skill(Skill(name="Deploy", description="ship it", body="b", tier="project"))
    t = SkillsTool()
    t.store = store
    out = await t.run(SkillsArgs(action="list", query="deploy"))
    names = [s["name"] for s in out["skills"]]
    assert "Deploy" in names
    assert all("deploy" in (s["name"] + s["description"]).lower() for s in out["skills"])


async def test_load_returns_full_body_and_calls_on_load(tmp_path):
    store = _store(tmp_path)
    store.save_skill(Skill(name="Deploy", description="d", body="rsync x y", tier="project"))
    loaded = []
    t = SkillsTool()
    t.store = store
    t.on_load = lambda s: loaded.append(s.name)
    out = await t.run(SkillsArgs(action="load", name="deploy"))  # case-insensitive
    assert out["ok"] is True and out["body"] == "rsync x y"
    assert loaded == ["Deploy"]


async def test_load_unknown_is_error(tmp_path):
    t = SkillsTool()
    t.store = _store(tmp_path)
    out = await t.run(SkillsArgs(action="load", name="nope"))
    assert out["ok"] is False


async def test_disabled_skill_is_hidden_from_list_and_load(tmp_path):
    store = _store(tmp_path)
    store.save_skill(Skill(name="Secret", description="d", body="b", tier="project"))
    t = SkillsTool()
    t.store = store
    t.disabled = {"Secret"}
    listed = await t.run(SkillsArgs(action="list"))
    assert all(s["name"] != "Secret" for s in listed["skills"])
    loaded = await t.run(SkillsArgs(action="load", name="Secret"))
    assert loaded["ok"] is False
