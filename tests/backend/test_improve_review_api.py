import json
import pytest

from glyph.persistence.db import Database
from glyph.knowledge.improve import ProposalStore


class _T:
    def __init__(self, c):
        self.content = c


class FakeLLM:
    def __init__(self, content):
        self._c = content

    async def complete(self, m, t, on_token=None):
        return _T(self._c)


@pytest.mark.asyncio
async def test_improve_review_endpoint_produces_subjective_proposals(tmp_path, monkeypatch):
    from glyph import server
    code = tmp_path / "code"; (code / "pkg").mkdir(parents=True); (code / "pkg" / "a.py").write_text("x = 1\n")
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    db = await Database.connect(str(tmp_path / "db.sqlite")); await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    payload = json.dumps([{"category": "ux", "title": "Add a loading state", "rationale": "clarity", "planned_change": "spinner"}])
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: FakeLLM(payload))

    res = await server.improve_review("p1", server.ImproveReview(area="pkg/a.py", categories=["ux", "design"]))
    assert res["ok"] is True and res["reviewed"] == 1
    assert any(p["category"] == "ux" and p["tier"] == "subjective" and p["area"] == "pkg/a.py" for p in res["proposals"])
    assert any(p.tier == "subjective" for p in ProposalStore(str(pdir)).load())     # persisted


def test_read_area_code_is_confined_to_the_project_root(tmp_path):
    from glyph import server
    root = tmp_path / "proj"; root.mkdir(); (root / "a.py").write_text("inside the project")
    (tmp_path / "secret.txt").write_text("SECRET OUTSIDE")
    assert "inside the project" in server._read_area_code(str(root), "a.py")
    assert server._read_area_code(str(root), "../secret.txt") == ""     # traversal refused
    assert server._read_area_code(str(root), "/etc/hosts") == ""        # absolute path refused
    assert server._read_area_code(str(root), "..") == ""                # dir escape refused, no crash


@pytest.mark.asyncio
async def test_improve_review_rejects_when_no_subjective_categories(tmp_path, monkeypatch):
    from glyph import server
    code = tmp_path / "code"; code.mkdir()
    db = await Database.connect(str(tmp_path / "db.sqlite")); await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    res = await server.improve_review("p1", server.ImproveReview(area="x", categories=["bugfix", "security"]))
    assert res["ok"] is False and "subjective" in res["error"]
