"""A Glyph project can be several repositories (its *parts*). find_project_initiatives and
define_project_charter reason about the project AS A WHOLE, so they must resolve every part rather
than a single `_improve_root` — a real multi-repo project routinely has no project-level root_dir of
its own at all. (infer_capabilities and infer_components used to union the parts' Codebase Atlases the
same way; the atlas is deleted, and both endpoints now just refuse — see test_capabilities_api.py and
test_component_scope.py's siblings for that.)"""
import json

import pytest

from glyph.persistence.db import Database


async def _two_part_project(tmp_path, monkeypatch, server):
    """A two-repo project ('api' and 'web'), each with its own checkout and no project-level root_dir
    of its own — a real multi-repo project has none."""
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    api_root = tmp_path / "api"; (api_root / "src").mkdir(parents=True)
    (api_root / "src" / "routes.py").write_text("def route(): pass\n")
    web_root = tmp_path / "web"; (web_root / "src").mkdir(parents=True)
    (web_root / "src" / "socket.py").write_text("def socket(): pass\n")
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(api_root))
    await db.create_part("p1", "web", str(web_root))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    return db, str(pdir), str(api_root), str(web_root)


class _T:
    def __init__(self, c): self.content = c
class _RecordingLLM:
    """Captures the prompt it was called with, so a test can check whose areas made it in."""
    def __init__(self, reply="[]"):
        self.calls = []
        self._reply = reply
    async def complete(self, m, tools, on_token=None):
        self.calls.append(m)
        return _T(self._reply)


# ---- find_project_initiatives ------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_find_project_initiatives_refuses_a_parts_only_project_with_no_directory(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.set_project_goal("p1", "Grow demo bookings")
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / "p1"))
    res = await server.find_project_initiatives("p1")
    assert res["ok"] is False and res["error"] == "no project directory"


@pytest.mark.asyncio
async def test_find_project_initiatives_does_not_double_log_a_refused_sign_in(tmp_path, monkeypatch):
    """A refused sign-in already gets an honest, specific reason from `_product_evidence` ("could not
    sign in to <surface>: <reason> — analysing the goal without a live look"). The generic "couldn't
    load the preview URL" line that used to follow it is a DEV-SERVER diagnosis — wrong for a
    credential problem, and redundant with the line right above it. It must not fire when the first
    line already explained the empty evidence."""
    from glyph import server
    db, pdir, api_root, web_root = await _two_part_project(tmp_path, monkeypatch, server)
    await db.set_project_goal("p1", "Grow demo bookings")
    await db.set_project_surfaces("p1", json.dumps({
        "surfaces": [{"name": "app", "url": "http://a.test", "account": "admin"}],
        "accounts": [{"name": "admin", "username": "u", "password": "s3cret",
                      "sign_in_url": "http://a.test/login"}],
    }))
    llm = _RecordingLLM()
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: llm)

    async def refuse(*a, **k):
        raise server.SignInRefused("no sign_in_url")
    monkeypatch.setattr(server, "_capture_design", refuse)
    server._autopilot_logs.pop("p1", None)

    res = await server.find_project_initiatives("p1")
    assert res["ok"] is True

    texts = [l["text"] for l in server._autopilot_logs.get("p1", [])]
    assert any("could not sign in to app" in t for t in texts)          # the honest reason WAS logged
    assert not any("couldn't load the preview URL" in t for t in texts)  # not the generic dev-server line


# ---- define_project_charter --------------------------------------------------------------------------

class _FakeEngine:
    def __init__(self):
        self.enqueued = []
    async def enqueue(self, session_id, project_id, text, **kw):
        self.enqueued.append((session_id, project_id, text))


@pytest.mark.asyncio
async def test_define_charter_opens_a_session_for_a_parts_only_project(tmp_path, monkeypatch):
    """A real multi-repo project has no project-level root_dir of its own — this used to wrongly refuse
    with 'set a project folder first' even though its parts plainly have code."""
    from glyph import server
    db, pdir, api_root, web_root = await _two_part_project(tmp_path, monkeypatch, server)
    server.app.state.engine = _FakeEngine()

    res = await server.define_project_charter("p1")
    assert res["ok"] is True and res["session_id"]
    session = await db.get_session(res["session_id"])
    assert session["working_dir"] in (api_root, web_root)   # anchored in one of the real parts


@pytest.mark.asyncio
async def test_define_charter_still_refuses_a_genuinely_rootless_project(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")                 # no root_dir, no parts, no sessions
    server.app.state.db = db
    server.app.state.engine = _FakeEngine()
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / "p1"))

    res = await server.define_project_charter("p1")
    assert res["ok"] is False and res["error"] == "set a project folder first"
    assert server.app.state.engine.enqueued == []
