import pytest

from glyph.persistence.db import Database


async def _setup(tmp_path, monkeypatch, *, parts=(("", None),)):
    """A project with one session and the given parts: [(name, root_dir_or_None)]. root_dir=None
    makes a real tmp directory named after the part (so root_dir uniqueness holds)."""
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    server.app.state.db = db
    await db.create_project("p1", "P")
    for name, root in parts:
        root = root or str(tmp_path / (name or "code"))
        import os
        os.makedirs(root, exist_ok=True)
        await db.create_part("p1", name or "main", root)
    await db.create_session("s1", "p1", "My session")
    return server, db


@pytest.mark.asyncio
async def test_delivery_reports_no_such_session(tmp_path, monkeypatch):
    server, _db = await _setup(tmp_path, monkeypatch)
    res = await server.session_delivery("nope")
    assert res == {"ok": False, "error": "no such session"}


@pytest.mark.asyncio
async def test_delivery_reports_no_project_directory(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    server.app.state.db = db
    await db.create_project("p1", "P")           # no root_dir, no parts
    await db.create_session("s1", "p1", "S")
    res = await server.session_delivery("s1")
    assert res == {"ok": False, "error": "no project directory"}


@pytest.mark.asyncio
async def test_delivery_reports_one_row_per_part(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, _db = await _setup(tmp_path, monkeypatch,
                               parts=[("api", None), ("web", None)])

    calls = []

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        calls.append(root)
        return {"examined": True, "branch": "main", "default_branch": "main", "ahead": 0,
                "dirty": False, "has_repo": False, "deliverable": False,
                "reason": "nothing to deliver", "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.session_delivery("s1")
    assert res["ok"] is True
    names = sorted(p["part"] for p in res["parts"])
    assert names == ["api", "web"]
    assert len(calls) == 2
    for p in res["parts"]:
        assert p["examined"] is True and p["deliverable"] is False
        assert p["reason"] == "nothing to deliver"
        assert "root_dir" in p


@pytest.mark.asyncio
async def test_delivery_never_confuses_not_examined_with_nothing_to_deliver(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, _db = await _setup(tmp_path, monkeypatch, parts=[("broken", None)])

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        return {"examined": False, "branch": None, "default_branch": None, "ahead": None,
                "dirty": None, "has_repo": False, "deliverable": False,
                "reason": "could not read git state for this repository", "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.session_delivery("s1")
    row = res["parts"][0]
    assert row["examined"] is False
    assert row["reason"] == "could not read git state for this repository"
    # never the same shape as a clean/examined "nothing to deliver" row
    assert row["examined"] is not True


@pytest.mark.asyncio
async def test_delivery_passes_the_registered_repo_for_each_root(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, db = await _setup(tmp_path, monkeypatch, parts=[("api", None)])
    parts = await db.list_parts("p1")
    root = parts[0]["root_dir"]
    await db.add_github_repo("acme__api", "https://github.com/acme/api", root, "main",
                             project_id="p1")

    seen = {}

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        seen["repo"] = repo
        return {"examined": True, "branch": "main", "default_branch": "main", "ahead": 0,
                "dirty": False, "has_repo": repo is not None, "deliverable": False,
                "reason": "nothing to deliver", "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    await server.session_delivery("s1")
    assert seen["repo"]["slug"] == "acme__api"


# --- POST /deliver -----------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_deliver_no_such_session(tmp_path, monkeypatch):
    server, _db = await _setup(tmp_path, monkeypatch)
    res = await server.deliver_session("nope", server.DeliverBody(part=""))
    assert res == {"ok": False, "error": "no such session"}


@pytest.mark.asyncio
async def test_deliver_unknown_part_is_refused(tmp_path, monkeypatch):
    server, _db = await _setup(tmp_path, monkeypatch, parts=[("api", None)])
    res = await server.deliver_session("s1", server.DeliverBody(part="nope"))
    assert res["ok"] is False and "nope" in res["error"]


@pytest.mark.asyncio
async def test_deliver_refuses_when_not_examined(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, _db = await _setup(tmp_path, monkeypatch, parts=[("api", None)])

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        return {"examined": False, "branch": None, "default_branch": None, "ahead": None,
                "dirty": None, "has_repo": False, "deliverable": False,
                "reason": "could not read git state for this repository", "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.deliver_session("s1", server.DeliverBody(part=""))
    assert res["ok"] is False
    assert res["error"] == "could not read git state for this repository"


@pytest.mark.asyncio
async def test_deliver_refuses_on_the_default_branch(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, _db = await _setup(tmp_path, monkeypatch, parts=[("api", None)])

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        return {"examined": True, "branch": "main", "default_branch": "main", "ahead": 0,
                "dirty": False, "has_repo": True, "deliverable": False,
                "reason": "on the default branch — nothing to deliver", "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.deliver_session("s1", server.DeliverBody(part=""))
    assert res["ok"] is False and "default branch" in res["error"]


@pytest.mark.asyncio
async def test_deliver_refuses_zero_commits_ahead(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, _db = await _setup(tmp_path, monkeypatch, parts=[("api", None)])

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        return {"examined": True, "branch": "fix/x", "default_branch": "main", "ahead": 0,
                "dirty": False, "has_repo": True, "deliverable": False,
                "reason": "no commits ahead — nothing to deliver", "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.deliver_session("s1", server.DeliverBody(part=""))
    assert res["ok"] is False and "commits ahead" in res["error"]


@pytest.mark.asyncio
async def test_deliver_refuses_a_dirty_tree(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, db = await _setup(tmp_path, monkeypatch, parts=[("api", None)])
    parts = await db.list_parts("p1")
    root = parts[0]["root_dir"]
    await db.add_github_repo("acme__api", "https://github.com/acme/api", root, "main",
                             project_id="p1")

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        return {"examined": True, "branch": "fix/x", "default_branch": "main", "ahead": 1,
                "dirty": True, "has_repo": True, "deliverable": True, "reason": None, "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.deliver_session("s1", server.DeliverBody(part=""))
    assert res["ok"] is False and "uncommitted" in res["error"]


@pytest.mark.asyncio
async def test_deliver_refuses_without_a_registered_repo(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, _db = await _setup(tmp_path, monkeypatch, parts=[("api", None)])

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        return {"examined": True, "branch": "fix/x", "default_branch": "main", "ahead": 1,
                "dirty": False, "has_repo": False, "deliverable": False,
                "reason": "no GitHub repository is registered", "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.deliver_session("s1", server.DeliverBody(part=""))
    assert res["ok"] is False and "GitHub" in res["error"]


@pytest.mark.asyncio
async def test_deliver_pushes_and_opens_pr_on_success(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, db = await _setup(tmp_path, monkeypatch, parts=[("api", None)])
    parts = await db.list_parts("p1")
    root = parts[0]["root_dir"]
    await db.add_github_repo("acme__api", "https://github.com/acme/api", root, "main",
                             project_id="p1")

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        return {"examined": True, "branch": "fix/x", "default_branch": "main", "ahead": 1,
                "dirty": False, "has_repo": True, "deliverable": True, "reason": None, "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    seen = {}

    async def fake_deliver(repo_manager, repo, branch, default_branch, title, session_id, *,
                           open_issue=False):
        seen.update(repo=repo, branch=branch, default_branch=default_branch, title=title,
                   session_id=session_id, open_issue=open_issue)
        return {"ok": True, "pr_url": "https://gh/pr/1", "issue_url": None,
                "issue_number": None, "issue_error": None}
    monkeypatch.setattr(delivermod, "deliver_part", fake_deliver)

    res = await server.deliver_session("s1", server.DeliverBody(part="", open_issue=True))
    assert res == {"ok": True, "pr_url": "https://gh/pr/1", "issue_url": None,
                   "issue_number": None, "issue_error": None}
    assert seen["repo"]["slug"] == "acme__api"
    assert seen["branch"] == "fix/x" and seen["default_branch"] == "main"
    assert seen["session_id"] == "s1"
    assert seen["open_issue"] is True


@pytest.mark.asyncio
async def test_deliver_issue_defaults_to_off(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, db = await _setup(tmp_path, monkeypatch, parts=[("api", None)])
    parts = await db.list_parts("p1")
    root = parts[0]["root_dir"]
    await db.add_github_repo("acme__api", "https://github.com/acme/api", root, "main",
                             project_id="p1")

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        return {"examined": True, "branch": "fix/x", "default_branch": "main", "ahead": 1,
                "dirty": False, "has_repo": True, "deliverable": True, "reason": None, "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    seen = {}

    async def fake_deliver(repo_manager, repo, branch, default_branch, title, session_id, *,
                           open_issue=False):
        seen["open_issue"] = open_issue
        return {"ok": True, "pr_url": "https://gh/pr/1", "issue_url": None,
                "issue_number": None, "issue_error": None}
    monkeypatch.setattr(delivermod, "deliver_part", fake_deliver)

    await server.deliver_session("s1", server.DeliverBody(part=""))
    assert seen["open_issue"] is False
