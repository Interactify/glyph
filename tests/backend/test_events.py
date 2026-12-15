from glyph.agent import events as ev

def test_tool_events_carry_optional_delegation_id():
    s = ev.ToolCallStart(id="t1", tool="shell", args_raw="{}")
    assert s.delegation_id is None
    s2 = ev.ToolCallStart(id="t1", tool="shell", args_raw="{}", delegation_id="dlg1")
    assert s2.model_dump()["delegation_id"] == "dlg1"

def test_delegation_events_exist():
    a = ev.DelegationStarted(id="dlg1", employee="Anna", role="researcher", task="analyse")
    b = ev.DelegationComplete(id="dlg1", ok=True, result="fandt 3 ting")
    assert a.type == "delegation_started" and a.role == "researcher"
    assert b.type == "delegation_complete" and b.ok is True
