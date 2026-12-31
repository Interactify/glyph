"""Open chats over HTTP: one list across projects, done/reopen, the No-project chat's own folder, and
the `open_chat_added` / `open_chat_removed` events that keep every screen's list current."""
import os

import pytest
from fastapi.testclient import TestClient

from glyph import config, server


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CHATS_DIR", str(tmp_path / "chats"))
    monkeypatch.setattr(server, "_NEEDS_YOU_SENT", {})       # what an earlier test left is not ours
    monkeypatch.setattr(server, "_NEEDS_YOU_LOCKS", {})
    with TestClient(server.app) as c:
        yield c


@pytest.fixture
def events():
    """What the hub sent since the last call."""
    q = server.hub.register()

    def drain() -> list[dict]:
        got = []
        while not q.empty():
            got.append(q.get_nowait())
        return got
    try:
        yield drain
    finally:
        server.hub.unregister(q)


def _open_ids(client) -> list[str]:
    r = client.get("/api/sessions", params={"state": "open"})
    assert r.status_code == 200
    return [c["id"] for c in r.json()]


def _done_ids(client) -> list[str]:
    r = client.get("/api/sessions", params={"state": "done", "limit": 50, "offset": 0})
    assert r.status_code == 200
    return [c["id"] for c in r.json()]


def _person_chat(client, project_id: str, title: str = "S") -> str:
    return client.post(f"/api/projects/{project_id}/sessions", json={"title": title}).json()["id"]


def _glyph_chat(client, sid: str, project_id: str = "default") -> str:
    client.portal.call(server.app.state.db.create_session, sid, project_id, "Fix: x")
    return sid


def _prompt(pid: str, sid: str) -> dict:
    return {"type": "clarify_requested", "id": pid, "session_id": sid}


def test_no_project_exists_after_lifespan(client):
    assert client.get("/api/sessions", params={"state": "open"}).status_code == 200
    proj = client.portal.call(server.app.state.db.get_project, config.NO_PROJECT_ID)
    assert proj is not None and proj["hidden"] == 1
    assert "no-project" not in [p["id"] for p in client.get("/api/projects").json()]


def test_person_session_is_open_with_project_name(client, events):
    pid = client.post("/api/projects", json={"name": "yam"}).json()["id"]
    sid = _person_chat(client, pid)
    chats = {c["id"]: c for c in client.get("/api/sessions", params={"state": "open"}).json()}
    assert chats[sid]["project_name"] == "yam"
    assert chats[sid]["project_id"] == pid
    assert chats[sid]["project_hidden"] == 0
    assert chats[sid]["needs_you"] == 0
    added = [e for e in events() if e.get("type") == "open_chat_added"]
    assert [e["chat"]["id"] for e in added] == [sid]
    assert added[0]["chat"]["project_name"] == "yam" and added[0]["chat"]["needs_you"] == 0


def test_no_project_chats_get_their_own_folder(client, tmp_path):
    made = [client.post("/api/projects/no-project/sessions", json={"title": "Plain"}).json()
            for _ in range(2)]
    dirs = []
    for m in made:
        wd = client.portal.call(server.app.state.db.get_session, m["id"])["working_dir"]
        assert wd == os.path.join(str(tmp_path / "chats"), m["id"]) == m["working_dir"]
        assert os.path.isabs(wd) and os.path.isdir(wd)
        dirs.append(wd)
    assert dirs[0] != dirs[1]
    chats = {c["id"]: c for c in client.get("/api/sessions", params={"state": "open"}).json()}
    assert chats[made[0]["id"]]["project_hidden"] == 1
    assert chats[made[0]["id"]]["project_name"] == "No project"


def test_done_then_send_reopens(client, monkeypatch, events):
    sid = _person_chat(client, "default")
    events()
    assert client.patch(f"/api/sessions/{sid}", json={"done": True}).status_code == 200
    assert sid not in _open_ids(client)
    assert sid in _done_ids(client)
    assert [e["session_id"] for e in events() if e.get("type") == "open_chat_removed"] == [sid]

    async def fake(session_id, project_id, text, **kw):
        return False
    monkeypatch.setattr(server.engine, "user_said", fake)
    assert client.post(f"/api/sessions/{sid}/tasks", json={"text": "once more"}).json()["ok"] is True
    assert sid in _open_ids(client)
    assert sid not in _done_ids(client)
    assert [e["chat"]["id"] for e in events() if e.get("type") == "open_chat_added"] == [sid]


def test_patch_done_false_reopens_and_says_so(client, events):
    sid = _person_chat(client, "default")
    client.patch(f"/api/sessions/{sid}", json={"done": True})
    events()
    assert client.patch(f"/api/sessions/{sid}", json={"done": False}).status_code == 200
    assert sid in _open_ids(client)
    assert [e["chat"]["id"] for e in events() if e.get("type") == "open_chat_added"] == [sid]


def test_sending_to_an_open_chat_says_nothing_new(client, monkeypatch, events):
    sid = _person_chat(client, "default")
    events()

    async def fake(session_id, project_id, text, **kw):
        return False
    monkeypatch.setattr(server.engine, "user_said", fake)
    client.post(f"/api/sessions/{sid}/tasks", json={"text": "hi"})
    assert not [e for e in events() if e.get("type") == "open_chat_added"]


def test_cannot_mark_running_or_waiting_done(client):
    sid = _person_chat(client, "default")
    client.portal.call(server.app.state.db.set_session_status, sid, "running")
    r = client.patch(f"/api/sessions/{sid}", json={"done": True})
    assert r.status_code == 409 and r.json() == {"error": "Stop it first"}
    client.portal.call(server.app.state.db.set_session_status, sid, "idle")
    server.approvals.note_prompt(_prompt("wait-1", sid))
    try:
        r = client.patch(f"/api/sessions/{sid}", json={"done": True})
        assert r.status_code == 409 and r.json() == {"error": "It is waiting on you"}
    finally:
        server.approvals.resolve("wait-1", None)
    assert sid in _open_ids(client)


def test_glyph_chat_listed_on_first_wait_and_event_sent(client, events):
    sid = _glyph_chat(client, "glyph-1")
    assert sid not in _open_ids(client)
    events()
    server.approvals.note_prompt(_prompt("g1", sid))
    try:
        client.portal.call(server._announce_needs_you, sid)
        chats = {c["id"]: c for c in client.get("/api/sessions", params={"state": "open"}).json()}
        assert chats[sid]["needs_you"] == 1
        added = [e for e in events() if e.get("type") == "open_chat_added"]
        assert [e["chat"]["id"] for e in added] == [sid]
        assert added[0]["chat"]["needs_you"] == 1
    finally:
        server.approvals.resolve("g1", None)


def test_done_glyph_chat_waiting_again_stays_done(client, events):
    sid = _glyph_chat(client, "glyph-2")
    db = server.app.state.db
    assert client.portal.call(db.mark_listed, sid) is True
    client.portal.call(db.set_session_done, sid, True)
    events()
    server.approvals.note_prompt(_prompt("g2", sid))
    try:
        client.portal.call(server._announce_needs_you, sid)
        assert sid not in _open_ids(client)
        assert sid in _done_ids(client)
        assert not [e for e in events() if e.get("type") == "open_chat_added"]
    finally:
        server.approvals.resolve("g2", None)


def test_a_glyph_chat_waiting_at_boot_is_listed(monkeypatch, tmp_path):
    """The migration's "waiting right now" rule and a restart's catch-up are one piece of code: a
    Glyph chat with a prompt waiting when the server comes up is in the open list."""
    monkeypatch.setattr(config, "CHATS_DIR", str(tmp_path / "chats"))
    monkeypatch.setattr(server, "_NEEDS_YOU_SENT", {})
    with TestClient(server.app) as c:
        _glyph_chat(c, "glyph-boot")
        _glyph_chat(c, "glyph-idle")
    server.approvals.note_prompt(_prompt("gb", "glyph-boot"))
    try:
        with TestClient(server.app) as c:
            ids = _open_ids(c)
            assert "glyph-boot" in ids
            assert "glyph-idle" not in ids
    finally:
        server.approvals.resolve("gb", None)


def test_delete_broadcasts_removed(client, events):
    sid = _person_chat(client, "default")
    events()
    assert client.delete(f"/api/sessions/{sid}").json()["ok"] is True
    assert [e["session_id"] for e in events() if e.get("type") == "open_chat_removed"] == [sid]
    assert sid not in _open_ids(client)


def test_overview_includes_no_project_chat(client, monkeypatch):
    sid = client.post("/api/projects/no-project/sessions", json={"title": "Plain"}).json()["id"]

    async def snapshot():
        return {"paused": False, "items": [
            {"status": "running", "project_id": "no-project", "session_id": sid, "title": "Plain"}]}
    monkeypatch.setattr(server.app.state.engine, "queue_snapshot", snapshot)
    projects = {p["id"]: p for p in client.get("/api/overview").json()["projects"]}
    assert [r["session_id"] for r in projects["no-project"]["running"]] == [sid]


def test_bad_state_is_400(client):
    assert client.get("/api/sessions", params={"state": "archived"}).status_code == 400
    assert client.get("/api/sessions").status_code == 400


def test_branch_reaches_the_open_list(client, events):
    sid = _person_chat(client, "default", "Origin")
    client.portal.call(server.app.state.db.add_message, "m1", sid, "user", "hello")
    events()
    new_id = client.post(f"/api/sessions/{sid}/branch", json={"message_id": "m1"}).json()["id"]
    assert new_id in _open_ids(client)
    assert [e["chat"]["id"] for e in events() if e.get("type") == "open_chat_added"] == [new_id]


def test_truncate_rejects_another_sessions_message(client):
    session_a = _person_chat(client, "default", "A")
    session_b = _person_chat(client, "default", "B")
    db = server.app.state.db
    client.portal.call(db.add_message, "message-b", session_b, "user", "from B")
    client.portal.call(db.add_message, "message-a", session_a, "user", "from A")
    before_a = client.get(f"/api/sessions/{session_a}/messages").json()
    before_b = client.get(f"/api/sessions/{session_b}/messages").json()

    response = client.post(f"/api/sessions/{session_a}/truncate",
                           json={"message_id": "message-b"})

    assert response.status_code in (400, 404)
    assert client.get(f"/api/sessions/{session_a}/messages").json() == before_a
    assert client.get(f"/api/sessions/{session_b}/messages").json() == before_b


def test_branch_rejects_another_sessions_message(client):
    session_a = _person_chat(client, "default", "A")
    session_b = _person_chat(client, "default", "B")
    db = server.app.state.db
    client.portal.call(db.add_message, "message-b", session_b, "user", "from B")
    client.portal.call(db.add_message, "message-a", session_a, "user", "from A")
    before_a = client.get(f"/api/sessions/{session_a}/messages").json()
    before_b = client.get(f"/api/sessions/{session_b}/messages").json()
    before_open = set(_open_ids(client))

    response = client.post(f"/api/sessions/{session_a}/branch",
                           json={"message_id": "message-b"})

    assert response.status_code in (400, 404)
    assert set(_open_ids(client)) == before_open
    assert client.get(f"/api/sessions/{session_a}/messages").json() == before_a
    assert client.get(f"/api/sessions/{session_b}/messages").json() == before_b


def test_talking_to_an_unlisted_glyph_chat_lists_it(client, monkeypatch, events):
    sid = _glyph_chat(client, "glyph-talk")
    assert sid not in _open_ids(client)
    events()

    async def fake(session_id, project_id, text, **kw):
        return False
    monkeypatch.setattr(server.engine, "user_said", fake)
    assert client.post(f"/api/sessions/{sid}/tasks", json={"text": "hi"}).json()["ok"] is True
    assert sid in _open_ids(client)
    assert [e["chat"]["id"] for e in events() if e.get("type") == "open_chat_added"] == [sid]


def test_patch_done_false_on_a_chat_that_is_not_done_is_a_no_op(client, events):
    open_sid = _person_chat(client, "default")
    glyph_sid = _glyph_chat(client, "glyph-notdone")
    events()
    assert client.patch(f"/api/sessions/{open_sid}", json={"done": False}).status_code == 200
    assert client.patch(f"/api/sessions/{glyph_sid}", json={"done": False}).status_code == 200
    assert not [e for e in events() if e.get("type") == "open_chat_added"]
    assert glyph_sid not in _open_ids(client)
    assert client.portal.call(server.app.state.db.get_session, glyph_sid)["listed_at"] is None


def test_a_failed_listing_on_first_wait_is_logged(client, monkeypatch, caplog):
    sid = _glyph_chat(client, "glyph-fail")

    async def boom(session_id):
        raise RuntimeError("db is gone")
    monkeypatch.setattr(server.app.state.db, "mark_listed", boom)
    server.approvals.note_prompt(_prompt("gf", sid))
    try:
        with caplog.at_level("WARNING"):
            client.portal.call(server._announce_needs_you, sid)
    finally:
        server.approvals.resolve("gf", None)
    assert any(sid in r.getMessage() and "db is gone" in r.getMessage() for r in caplog.records)


def test_the_hidden_project_cannot_be_deleted_or_reset(client):
    r = client.delete(f"/api/projects/{config.NO_PROJECT_ID}")
    assert r.status_code == 400
    r = client.post(f"/api/projects/{config.NO_PROJECT_ID}/reset")
    assert r.status_code == 400
    assert client.portal.call(server.app.state.db.get_project, config.NO_PROJECT_ID) is not None


def test_deleting_a_no_project_chat_removes_its_folder(client, tmp_path):
    sid = client.post("/api/projects/no-project/sessions", json={"title": "Plain"}).json()["id"]
    wd = client.portal.call(server.app.state.db.get_session, sid)["working_dir"]
    with open(os.path.join(wd, "note.txt"), "w") as f:
        f.write("x")
    assert client.delete(f"/api/sessions/{sid}").json()["ok"] is True
    assert not os.path.exists(wd)
    assert os.path.isdir(config.CHATS_DIR)           # never the chats folder itself


def test_deleting_a_no_project_chat_never_removes_outside_the_chats_folder(client, tmp_path):
    outside = tmp_path / "mine"
    outside.mkdir()
    (outside / "keep.txt").write_text("x")
    db = server.app.state.db
    # Pointed straight at a folder of the person's own...
    a = client.post("/api/projects/no-project/sessions", json={"title": "A"}).json()["id"]
    client.portal.call(db.set_session_working_dir, a, str(outside))
    # ...through a link inside the chats folder that resolves outside it...
    b = client.post("/api/projects/no-project/sessions", json={"title": "B"}).json()["id"]
    link = os.path.join(config.CHATS_DIR, "link-out")
    os.symlink(str(outside), link)
    client.portal.call(db.set_session_working_dir, b, link)
    # ...and at the chats folder itself.
    c = client.post("/api/projects/no-project/sessions", json={"title": "C"}).json()["id"]
    client.portal.call(db.set_session_working_dir, c, config.CHATS_DIR)
    for sid in (a, b, c):
        assert client.delete(f"/api/sessions/{sid}").json()["ok"] is True
    assert (outside / "keep.txt").exists()
    assert os.path.isdir(config.CHATS_DIR)


def test_deleting_a_project_chat_keeps_its_folder(client, tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    pid = client.post("/api/projects", json={"name": "r", "root_dir": str(root)}).json()["id"]
    sid = _person_chat(client, pid)
    assert client.delete(f"/api/sessions/{sid}").json()["ok"] is True
    assert root.is_dir()
