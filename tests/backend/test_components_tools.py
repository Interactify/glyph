import pytest

from glyph.builtin.tools import (ComponentStatusArgs, ComponentStatusTool, ComponentWriteArgs,
                                 ComponentWriteTool)
from glyph.knowledge.components import RUNAWAY_CAP, ComponentStore


class _DB:
    def __init__(self, working_dir):
        self._wd = working_dir

    async def get_session(self, _sid):
        return {"working_dir": self._wd}


def _tools(work_dir):
    st, wr = ComponentStatusTool(), ComponentWriteTool()
    for t in (st, wr):
        t.db = _DB(work_dir)
        t.session_id = "s1"
    return st, wr


@pytest.mark.asyncio
async def test_status_is_incomplete_before_any_boundary(tmp_path):
    st, _ = _tools(str(tmp_path))
    res = await st.run(ComponentStatusArgs())
    assert res["ok"] and res["complete"] is False and res["components"] == []
    assert res["count"] == 0


@pytest.mark.asyncio
async def test_write_then_status(tmp_path):
    st, wr = _tools(str(tmp_path))
    r = await wr.run(ComponentWriteArgs(name="Dungeon builder", purpose="lays out dungeons",
                                        paths=["src/dungeon"]))
    assert r["ok"] and r["id"] == "dungeon-builder"
    assert ComponentStore(str(tmp_path)).get("dungeon-builder").source == "declared"
    res = await st.run(ComponentStatusArgs())
    assert res["complete"] is True
    assert res["components"][0]["purpose"] == "lays out dungeons"


@pytest.mark.asyncio
async def test_write_replaces_by_id_rather_than_duplicating(tmp_path):
    _, wr = _tools(str(tmp_path))
    await wr.run(ComponentWriteArgs(name="Minimap", paths=["src/minimap"]))
    r = await wr.run(ComponentWriteArgs(name="Minimap", paths=["src/minimap", "src/icons"]))
    assert r["components"] == ["minimap"]
    assert len(ComponentStore(str(tmp_path)).get("minimap").paths) == 2


@pytest.mark.asyncio
async def test_write_refuses_an_ambiguous_boundary(tmp_path):
    _, wr = _tools(str(tmp_path))
    await wr.run(ComponentWriteArgs(name="Api", paths=["src/api"]))
    r = await wr.run(ComponentWriteArgs(name="Other", paths=["src/api"]))
    assert r["ok"] is False and "both claim" in r["error"]
    assert [c.id for c in ComponentStore(str(tmp_path)).load()] == ["api"]


@pytest.mark.asyncio
async def test_a_planner_may_write_as_many_as_the_project_has(tmp_path):
    _, wr = _tools(str(tmp_path))
    for i in range(20):
        r = await wr.run(ComponentWriteArgs(name=f"C{i}", paths=[f"src/c{i}"]))
        assert r["ok"], r.get("error")          # no quota to fight
    assert len(ComponentStore(str(tmp_path)).load()) == 20


@pytest.mark.asyncio
async def test_no_working_dir_yet_is_a_clear_error(tmp_path):
    st, wr = _tools("")
    assert (await st.run(ComponentStatusArgs()))["ok"] is False
    r = await wr.run(ComponentWriteArgs(name="Api", paths=["src/api"]))
    assert r["ok"] is False and "brief" in r["error"]


def test_project_build_skill_is_an_overview_and_the_phases_live_in_code():
    # the procedures moved to plan_phases.py — the skill must no longer carry conditional
    # self-diagnosis prose, and the code-side instructions keep the no-quota principle
    from pathlib import Path
    import glyph.builtin as b
    from glyph.agent.plan_phases import COMPONENTS_INSTRUCTION
    md = (Path(b.__file__).parent / "skills" / "project-build" / "SKILL.md").read_text()
    assert "plan_phases.py" in md                       # points at where the procedures live
    assert "run this phase if" not in md.lower()        # self-diagnosis prose is gone
    assert "component_write" in COMPONENTS_INSTRUCTION
    assert "however many that is" in COMPONENTS_INSTRUCTION
    assert "3-8 components" not in COMPONENTS_INSTRUCTION


def test_boundary_skill_tells_the_agent_what_to_do_when_a_contract_is_short():
    from pathlib import Path
    import glyph.builtin as b
    md = (Path(b.__file__).parent / "skills" / "microservice-boundaries" / "SKILL.md").read_text()
    assert "missing interface is a finding" in md
    assert "Never widen your own scope" in md
