"""GET /api/projects/{project_id}/improve/session-tasks — the Improve tab's OTHER source of work.

A session where a user described a problem and Glyph fixed it is a task, exactly like a proposal
the Improve panel found on its own — it just has nowhere to appear today. This endpoint reports,
per project, which sessions have COMMITTED work waiting on a branch: a fact read off disk via the
same `part_status` that `session_delivery` (test_session_deliver_api.py) already uses for one
session at a time. Most sessions are questions and exploration and must never appear."""
import pytest
from glyph.persistence.db import Database


async def _setup(tmp_path, *, parts=(("", None),)):
    """A project with the given parts: [(name, root_dir_or_None)]. root_dir=None makes a real tmp
    directory named after the part (so root_dir uniqueness holds, matching test_session_deliver_api)."""
    import os

    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    server.app.state.db = db
    await db.create_project("p1", "P")
    roots = {}
    for name, root in parts:
        root = root or str(tmp_path / (name or "code"))
        os.makedirs(root, exist_ok=True)
        await db.create_part("p1", name or "main", root)
        roots[name] = root
    return server, db, roots


async def _add_session(db, sid, title, working_dir=""):
    await db.create_session(sid, "p1", title)
    await db.add_message(f"t-{sid}", sid, "tool", "{}")       # a session that ran a tool
    if working_dir:
        await db.set_session_working_dir(sid, working_dir)


@pytest.mark.asyncio
async def test_no_sessions_reports_empty(tmp_path):
    server, _db, _roots = await _setup(tmp_path)
    res = await server.project_session_tasks("p1")
    assert res == {"ok": True, "tasks": [], "examined": 0, "total_sessions": 0, "truncated": False}


@pytest.mark.asyncio
async def test_deliverable_session_appears_with_expected_fields(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, db, roots = await _setup(tmp_path)
    await _add_session(db, "s1", "Fix the login bug", roots[""])

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        return {"examined": True, "branch": "fix/login", "default_branch": "main", "ahead": 2,
                "dirty": False, "has_repo": True, "deliverable": True, "reason": None,
                "pr": {"exists": False, "url": None, "number": None}}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.project_session_tasks("p1")
    assert res["ok"] is True
    assert res["examined"] == 1 and res["total_sessions"] == 1 and res["truncated"] is False
    assert len(res["tasks"]) == 1
    t = res["tasks"][0]
    assert t["session_id"] == "s1"
    assert t["title"] == "Fix the login bug"
    assert t["branch"] == "fix/login"
    assert t["default_branch"] == "main"
    assert t["pr"] == {"exists": False, "url": None, "number": None}
    assert t["part"] == ""
    assert t["root_dir"] == roots[""]


@pytest.mark.asyncio
async def test_non_deliverable_session_is_omitted(tmp_path, monkeypatch):
    """Most sessions are questions/exploration — nothing to deliver — and must not appear."""
    import glyph.improve.deliver as delivermod
    server, db, roots = await _setup(tmp_path)
    await _add_session(db, "s1", "What does this function do?", roots[""])

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        return {"examined": True, "branch": "main", "default_branch": "main", "ahead": 0,
                "dirty": False, "has_repo": True, "deliverable": False,
                "reason": "on the default branch — nothing to deliver", "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.project_session_tasks("p1")
    assert res["tasks"] == []
    assert res["examined"] == 1


@pytest.mark.asyncio
async def test_unexamined_session_is_omitted_not_shown_as_deliverable(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, db, roots = await _setup(tmp_path)
    await _add_session(db, "s1", "broken repo", roots[""])

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        return {"examined": False, "branch": None, "default_branch": None, "ahead": None,
                "dirty": None, "has_repo": False, "deliverable": False,
                "reason": "could not read git state for this repository", "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.project_session_tasks("p1")
    assert res["tasks"] == []


@pytest.mark.asyncio
async def test_session_with_no_working_dir_resolves_to_the_sole_part(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, db, roots = await _setup(tmp_path)          # single part, default name ""
    await _add_session(db, "s1", "Add a retry")          # no working_dir set

    seen = {}

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        seen["root"] = root
        return {"examined": True, "branch": "fix/retry", "default_branch": "main", "ahead": 1,
                "dirty": False, "has_repo": True, "deliverable": True, "reason": None, "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.project_session_tasks("p1")
    assert len(res["tasks"]) == 1
    assert seen["root"] == roots[""]


@pytest.mark.asyncio
async def test_session_with_no_working_dir_and_multiple_parts_is_skipped(tmp_path, monkeypatch):
    """Guessing which of several repositories an unrooted session's work landed in would
    misattribute it — skip rather than guess."""
    import glyph.improve.deliver as delivermod
    server, db, _roots = await _setup(tmp_path, parts=[("api", None), ("web", None)])
    await _add_session(db, "s1", "Add a retry")          # no working_dir set

    called = []

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        called.append(root)
        return {"examined": True, "branch": "fix/retry", "default_branch": "main", "ahead": 1,
                "dirty": False, "has_repo": True, "deliverable": True, "reason": None, "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.project_session_tasks("p1")
    assert res["tasks"] == []
    assert called == []          # never even checked — no way to know which repo


@pytest.mark.asyncio
async def test_working_dir_matching_no_known_part_is_skipped(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, db, _roots = await _setup(tmp_path, parts=[("api", None), ("web", None)])
    await _add_session(db, "s1", "Random", "/nonexistent/somewhere/else")

    called = []

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        called.append(root)
        return {"examined": True, "branch": "x", "default_branch": "main", "ahead": 1,
                "dirty": False, "has_repo": True, "deliverable": True, "reason": None, "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.project_session_tasks("p1")
    assert res["tasks"] == []
    assert called == []


@pytest.mark.asyncio
async def test_examines_the_matching_part_when_working_dir_names_one(tmp_path, monkeypatch):
    import glyph.improve.deliver as delivermod
    server, db, roots = await _setup(tmp_path, parts=[("api", None), ("web", None)])
    await _add_session(db, "s1", "Fix the API bug", roots["api"])
    await _add_session(db, "s2", "Fix the web bug", roots["web"])

    seen = []

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        seen.append(root)
        return {"examined": True, "branch": "fix/x", "default_branch": "main", "ahead": 1,
                "dirty": False, "has_repo": True, "deliverable": True, "reason": None, "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server.project_session_tasks("p1")
    parts_seen = sorted(t["part"] for t in res["tasks"])
    assert parts_seen == ["api", "web"]
    assert sorted(seen) == sorted([roots["api"], roots["web"]])


@pytest.mark.asyncio
async def test_bounds_how_many_sessions_are_examined_and_says_so(tmp_path, monkeypatch):
    """Cost control: this walks a repository per session. Bounding is legitimate, but a capped
    response must SAY it was capped — the codebase has already been bitten by silent truncation."""
    import glyph.improve.deliver as delivermod
    server_, db, roots = await _setup(tmp_path)
    n = server_._SESSION_TASK_CAP + 5
    for i in range(n):
        await _add_session(db, f"s{i}", f"task {i}", roots[""])

    calls = {"n": 0}

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        calls["n"] += 1
        return {"examined": True, "branch": "main", "default_branch": "main", "ahead": 0,
                "dirty": False, "has_repo": True, "deliverable": False,
                "reason": "nothing to deliver", "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)

    res = await server_.project_session_tasks("p1")
    assert res["ok"] is True
    assert res["total_sessions"] == n
    assert res["examined"] == server_._SESSION_TASK_CAP
    assert res["truncated"] is True
    # BEHAVIOUR CHANGED, not the test: `part_status` describes a REPOSITORY, so it is called once
    # per distinct root rather than once per session. These sessions all share one working
    # directory, so one call covers them. `examined` above still reports how many SESSIONS were
    # considered, which is what the cap is about and what `truncated` is measured against.
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_no_project_parts_reports_empty_without_error(tmp_path):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    server.app.state.db = db
    await db.create_project("p1", "P")           # no parts, no root_dir
    await db.create_session("s1", "p1", "Some session")
    res = await server.project_session_tasks("p1")
    assert res["ok"] is True
    assert res["tasks"] == []


async def test_a_brand_new_empty_session_never_owns_a_branch(tmp_path, monkeypatch):
    """Reported 9/10: a new session with no messages in a project showed "The fix is on beta" —
    it was the most recently updated session in that folder, and that alone made it the owner."""
    import glyph.improve.deliver as delivermod
    server, db, roots = await _setup(tmp_path)
    await _add_session(db, "worker", "Fix the login bug", roots[""])
    await db.create_session("fresh", "p1", "New session")             # never ran anything
    await db.set_session_working_dir("fresh", roots[""])

    async def fake_status(root, repo, *, run_command, repo_manager=None, **_kw):
        return {"examined": True, "branch": "fix/login", "default_branch": "main", "ahead": 2,
                "dirty": False, "has_repo": True, "deliverable": True, "reason": None, "pr": None}
    monkeypatch.setattr(delivermod, "part_status", fake_status)
    monkeypatch.setattr(server, "_devenv_parts", lambda pid: _parts(roots))

    tasks = (await server.project_session_tasks("p1"))["tasks"]
    assert [t["session_id"] for t in tasks] == ["worker"]
    fresh = await server.session_delivery("fresh")
    assert fresh["ok"] is True and not any(p["deliverable"] for p in fresh["parts"])
    worker = await server.session_delivery("worker")
    assert any(p["deliverable"] for p in worker["parts"])


async def _parts(roots):
    return [("main", r) for r in roots.values()]


async def test_a_read_only_session_is_not_offered_a_branch_it_did_not_commit_to(tmp_path, monkeypatch):
    """2026-10-09: a read-only four-repo review ended under "The fix is on beta in acme-api.
    [Deliver]". It was the most recent session to run a tool there, and `beta` was ahead of `main`
    — by commits made weeks before the session began. A real repository, a real `part_status`."""
    from .test_session_deliver import beta_ahead_of_main, _git
    root = beta_ahead_of_main(tmp_path / "api")
    server, db, _roots = await _setup(tmp_path, parts=(("api", str(root)),))
    await _add_session(db, "review", "Review Acme", str(root))
    await db.conn.execute("UPDATE sessions SET created_at = datetime('now', '-1 hour') "
                          "WHERE id = 'review'")
    await db.conn.commit()

    async def _repo_for(pid, r):
        return {"slug": "acme/api", "local_path": r, "default_branch": "main", "url": ""}
    monkeypatch.setattr(server, "_github_repo_for_project", _repo_for)
    monkeypatch.setattr(server, "_repo_manager", lambda: None)

    res = await server.session_delivery("review")
    part = res["parts"][0]
    assert part["branch"] == "beta" and part["ahead"] == 2
    assert part["deliverable"] is False, part
    assert (await server.project_session_tasks("p1"))["tasks"] == []

    _git(root, "commit", "-q", "--allow-empty", "-m", "the session's fix")    # now it made one
    res = await server.session_delivery("review")
    assert res["parts"][0]["deliverable"] is True, res["parts"][0]
    assert [t["session_id"] for t in (await server.project_session_tasks("p1"))["tasks"]] == ["review"]
