import json, pytest
from glyph.persistence.db import Database


@pytest.mark.asyncio
async def test_improve_scan_and_list(tmp_path, monkeypatch):
    from glyph import server
    code = tmp_path / "code"; (code).mkdir(); (code / "pyproject.toml").write_text("")
    (code / "a.py").write_text("import os\n")
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return json.dumps([{"code": "F401", "message": "m", "filename": str(code / "a.py"),
                                "location": {"row": 1, "column": 1}}])
        raise FileNotFoundError(argv[0])
    monkeypatch.setattr(server, "_run_command", fake_run)

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"] and len(res["proposals"]) == 1
    listing = await server.get_improve("p1")
    assert len(listing["proposals"]) == 1 and listing["config"]["bugfix"] == "propose"
    pid = res["proposals"][0]["id"]
    await server.dismiss_proposal("p1", pid)
    assert all(p["status"] == "dismissed" for p in (await server.get_improve("p1"))["proposals"])


@pytest.mark.asyncio
async def test_set_improve_config_rejects_invalid_level(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(tmp_path))
    server.app.state.db = db

    before = await db.get_improve_config("p1")
    res = await server.set_improve_config("p1", server.ImproveConfigPatch(category="bugfix", level="bogus"))
    assert res == {"ok": False, "error": "invalid level"}
    after = await db.get_improve_config("p1")
    assert after == before

    ok_res = await server.set_improve_config("p1", server.ImproveConfigPatch(category="bugfix", level="auto"))
    assert ok_res == {"ok": True}
    after2 = await db.get_improve_config("p1")
    assert after2["bugfix"] == "auto"


@pytest.mark.asyncio
async def test_run_command_returns_stdout_and_times_out_gracefully():
    from glyph import server
    # normal path: returns stdout
    out = await server._run_command(["echo", "hello-improve"], "/tmp")
    assert "hello-improve" in out
    # timeout path: a slow command exceeding the timeout returns "" quickly, does not hang
    slow = await server._run_command(["sleep", "5"], "/tmp", timeout=0.2)
    assert slow == ""


@pytest.mark.asyncio
async def test_run_command_raises_on_a_missing_binary():
    """_run_command is the PRODUCTION run_command handed to evaluate_fix -> sources.scan(), and that
    path's whole "did anything actually verify the fix" guarantee depends on a spawn failure
    RAISING, not returning "" — sources.scan()'s except-based failed/ran split (see the sibling test
    below) is unreachable otherwise, and a missing scanner binary would certify a fix nothing looked
    at. Returning "" here is indistinguishable from "the scanner ran and found nothing"."""
    from glyph import server
    with pytest.raises(Exception):
        await server._run_command(["definitely-not-a-real-binary-xyz-123"], "/tmp")


@pytest.mark.asyncio
async def test_run_command_checked_never_raises_on_a_missing_binary():
    """The sweep-marker seam (`_run_command_checked`) has the opposite contract on purpose — it
    reports failure as `(False, "")` rather than raising, because its caller degrades a marker
    rather than propagating an exception up through a scan."""
    from glyph import server
    ok, out = await server._run_command_checked(["definitely-not-a-real-binary-xyz-123"], "/tmp")
    assert ok is False and out == ""
