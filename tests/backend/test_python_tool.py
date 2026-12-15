from glyph.builtin.tools import PythonTool, PythonArgs


async def test_runs_and_captures_stdout():
    out = await PythonTool().run(PythonArgs(code="print(6*7)"))
    assert out["ok"] is True and "42" in out["stdout"]


async def test_nonzero_exit_is_reported():
    out = await PythonTool().run(PythonArgs(code="import sys; sys.exit(3)"))
    assert out["ok"] is False and out["exit_code"] == 3


async def test_timeout_is_graceful():
    out = await PythonTool().run(PythonArgs(code="import time; time.sleep(5)", timeout_sec=1))
    assert out["ok"] is False and "error" in out


async def test_python_denied_when_approver_says_no():
    t = PythonTool()
    t.require_approval = True
    async def deny(code): return False
    t.approver = deny
    out = await t.run(PythonArgs(code="print(1)"))
    assert out["ok"] is False and "denied" in out["error"]


async def test_python_runs_when_approved():
    t = PythonTool()
    t.require_approval = True
    async def ok(code): return True
    t.approver = ok
    out = await t.run(PythonArgs(code="print(7)"))
    assert out["ok"] is True and "7" in out["stdout"]
