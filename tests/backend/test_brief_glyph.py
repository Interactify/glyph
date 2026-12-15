import os
from glyph.builtin.tools import BriefTool, BriefArgs


class _FakeDB:
    def __init__(self): self.brief = None; self.wd = None
    async def set_session_brief(self, sid, text): self.brief = text
    async def set_session_working_dir(self, sid, wd): self.wd = wd
    async def get_session(self, sid): return {"working_dir": self.wd}


async def test_brief_writes_glyph_brief_md(tmp_path):
    proj = str(tmp_path / "site")
    tool = BriefTool()
    tool.db = _FakeDB()
    tool.session_id = "s1"
    res = await tool.run(BriefArgs(text="Mina Barber. Storgade 4.", project_dir=proj))
    assert res["ok"] is True
    md = os.path.join(proj, ".glyph", "brief.md")
    assert os.path.isfile(md)
    assert "Mina Barber" in open(md, encoding="utf-8").read()


async def test_brief_bad_project_dir_returns_clean_error(tmp_path):
    from glyph.builtin.tools import BriefTool, BriefArgs

    class _FakeDB:
        async def set_session_brief(self, sid, text): pass
        async def set_session_working_dir(self, sid, wd): pass
        async def get_session(self, sid): return None

    tool = BriefTool(); tool.db = _FakeDB(); tool.session_id = "s1"
    res = await tool.run(BriefArgs(text="x", project_dir="/Users/s"))  # unwritable path
    assert res["ok"] is False and "project folder" in res["error"].lower()
