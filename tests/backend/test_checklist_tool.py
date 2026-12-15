from glyph.tools.checklist import ChecklistTool, ChecklistArgs


async def test_set_plan_marks_first_active():
    t = ChecklistTool()
    r = await t.run(ChecklistArgs(steps=["a", "b", "c"]))
    assert [s["status"] for s in r["steps"]] == ["active", "pending", "pending"]
    assert r["active"] == 0


async def test_complete_step_advances_active():
    t = ChecklistTool()
    await t.run(ChecklistArgs(steps=["a", "b", "c"]))
    r = await t.run(ChecklistArgs(done=0))
    assert [s["status"] for s in r["steps"]] == ["done", "active", "pending"]
    assert r["active"] == 1


async def test_complete_all_steps():
    t = ChecklistTool()
    await t.run(ChecklistArgs(steps=["a", "b"]))
    await t.run(ChecklistArgs(done=0))
    r = await t.run(ChecklistArgs(done=1))
    assert [s["status"] for s in r["steps"]] == ["done", "done"]
    assert r["active"] is None
