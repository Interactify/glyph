"""The source-control bar's endpoints: one row per repository, and three actions that do exactly
what their button says and nothing else.

The defect this feature exists to remove is a weld: `autopilot/commit` commits AND STARTS THE SHIFT,
so there was no way to commit and stop. Every test below that says "and nothing else" is guarding
that seam.
"""
import asyncio
from types import SimpleNamespace

import pytest

from glyph.persistence.db import Database
from glyph.agent.locks import RepoLocks


async def _setup(tmp_path, *, parts=(("main", None),)):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    server.app.state.db = db
    server.app.state.engine = SimpleNamespace(repo_locks=RepoLocks())
    await db.create_project("p1", "P")
    roots = {}
    for name, root in parts:
        import os
        root = root or str(tmp_path / name)
        os.makedirs(root, exist_ok=True)
        await db.create_part("p1", name, root)
        roots[name] = root
    return server, db, roots


@pytest.mark.asyncio
async def test_it_reports_one_row_per_repository(tmp_path, monkeypatch):
    server, _db, roots = await _setup(tmp_path, parts=[("api", None), ("web", None)])
    import glyph.improve.sourcecontrol as sc

    seen = []

    async def fake_describe(root, part="", *, run_command):
        seen.append((part, root))
        return {"part": part, "root": root, "branch": "master", "detached": False,
                "upstream": "", "ahead": 0, "files": [], "message": ""}

    monkeypatch.setattr(sc, "describe_repo", fake_describe)
    res = await server.source_control_status("p1")
    assert res["ok"] is True
    assert [r["part"] for r in res["repos"]] == ["api", "web"]
    assert seen == [("api", roots["api"]), ("web", roots["web"])]


@pytest.mark.asyncio
async def test_a_folder_from_another_project_cannot_be_committed_in_this_one(tmp_path):
    """The bar is on every screen and outlives a project switch in the sidebar. Resolving by part
    name alone cannot tell the difference — a single-repo project's part name is often ''."""
    server, _db, _roots = await _setup(tmp_path)
    res = await server.source_control_commit(
        "p1", server.SourceControlAction(root=str(tmp_path / "elsewhere"), message="m",
                                         paths=["a.txt"]))
    assert res["ok"] is False and "this project" in res["error"]


@pytest.mark.asyncio
async def test_committing_starts_nothing(tmp_path, monkeypatch):
    """The whole reason this endpoint exists next to `autopilot/commit`, which commits and then
    starts the shift. A person pressing Commit asked for a commit."""
    server, db, roots = await _setup(tmp_path)
    import glyph.improve.sourcecontrol as sc

    async def fake_commit(root, message, paths, *, run_command):
        return {"ok": True, "sha": "abc1234", "branch": "master", "committed": paths}

    monkeypatch.setattr(sc, "commit_here", fake_commit)
    started = []
    monkeypatch.setattr(server, "_start_autopilot_shift",
                        lambda pid: started.append(pid))          # never awaited => never called

    res = await server.source_control_commit(
        "p1", server.SourceControlAction(root=roots["main"], message="m", paths=["a.txt"]))
    assert res["ok"] is True and res["sha"] == "abc1234"
    assert started == []
    assert (await db.get_autopilot("p1"))["state"] in ("off", "", None)
    assert "p1" not in server._autopilot_tasks


@pytest.mark.asyncio
async def test_the_message_and_paths_that_were_shown_are_the_ones_sent(tmp_path, monkeypatch):
    """No re-reading the tree at press time: a file that appeared while the card was on screen must
    not be swept into a commit whose subject names only what the person approved."""
    server, _db, roots = await _setup(tmp_path)
    import glyph.improve.sourcecontrol as sc
    got = {}

    async def fake_commit(root, message, paths, *, run_command):
        got.update(root=root, message=message, paths=paths)
        return {"ok": True, "sha": "abc1234", "branch": "master"}

    monkeypatch.setattr(sc, "commit_here", fake_commit)
    await server.source_control_commit(
        "p1", server.SourceControlAction(root=roots["main"], message="fix(bar): honest counts",
                                         paths=["src/App.tsx", "src/Bar.tsx"]))
    assert got == {"root": roots["main"], "message": "fix(bar): honest counts",
                   "paths": ["src/App.tsx", "src/Bar.tsx"]}


@pytest.mark.asyncio
async def test_setting_aside_hands_the_refusal_through_untouched(tmp_path, monkeypatch):
    """`set_work_aside` already distinguishes "the tree is clean now" from "the stash ran and
    nothing moved". The endpoint's job is not to improve on that wording — a generic "could not set
    aside" would drop the stash ref, which is the only way back to the work."""
    server, _db, roots = await _setup(tmp_path)
    import glyph.improve.sourcecontrol as sc

    async def fake_aside(root, *, run_command):
        return {"ok": False, "ref": "stash@{0}",
                "error": "only part of your uncommitted work could be set aside — M src/other.tsx "
                         "and possibly more is still in the tree. The rest is safe in "
                         "`git stash list` as stash@{0}."}

    monkeypatch.setattr(sc, "set_work_aside", fake_aside)
    res = await server.source_control_set_aside(
        "p1", server.SourceControlAction(root=roots["main"]))
    assert res["ok"] is False
    assert "src/other.tsx" in res["error"] and "stash@{0}" in res["error"]


@pytest.mark.asyncio
async def test_pushing_goes_to_the_repository_that_was_named(tmp_path, monkeypatch):
    server, _db, roots = await _setup(tmp_path, parts=[("api", None), ("web", None)])
    import glyph.improve.sourcecontrol as sc
    pushed = []

    async def fake_push(root, *, run_command):
        pushed.append(root)
        return {"ok": True, "pushed": 1, "upstream": "origin/master", "branch": "master"}

    monkeypatch.setattr(sc, "push_repo", fake_push)
    res = await server.source_control_push("p1", server.SourceControlAction(root=roots["web"]))
    assert res["ok"] is True and pushed == [roots["web"]]


@pytest.mark.asyncio
async def test_putting_work_back_goes_to_the_named_repository_and_the_named_entry(tmp_path,
                                                                                  monkeypatch):
    """The token travels from the row the person read, not a `stash@{N}`. Stash refs are POSITIONS:
    one `git stash` between the bar's last poll and the press renumbers them all, and popping the
    entry that has moved into that slot is exactly the loss this whole module exists to prevent."""
    server, _db, roots = await _setup(tmp_path, parts=[("api", None), ("web", None)])
    import glyph.improve.sourcecontrol as sc
    got = {}

    async def fake_put_back(root, token, *, run_command):
        got.update(root=root, token=token)
        return {"ok": True, "restored": True, "token": token}

    monkeypatch.setattr(sc, "put_back", fake_put_back)
    res = await server.source_control_put_back(
        "p1", server.SourceControlAction(root=roots["web"], token="aec6b12a"))
    assert res["ok"] is True
    assert got == {"root": roots["web"], "token": "aec6b12a"}


@pytest.mark.asyncio
async def test_a_folder_from_another_project_cannot_be_popped_into(tmp_path, monkeypatch):
    """The same guard the other three actions have, and it matters more here: this one WRITES into a
    working tree, and the bar outlives a project switch in the sidebar."""
    server, _db, _roots = await _setup(tmp_path)
    import glyph.improve.sourcecontrol as sc
    called = []
    monkeypatch.setattr(sc, "put_back",
                        lambda *a, **k: called.append(a) or {"ok": True})
    res = await server.source_control_put_back(
        "p1", server.SourceControlAction(root=str(tmp_path / "elsewhere"), token="aec6b12a"))
    assert res["ok"] is False and "this project" in res["error"]
    assert called == []


@pytest.mark.asyncio
async def test_publishing_goes_to_the_repository_that_was_named(tmp_path, monkeypatch):
    """Its own endpoint rather than a flag on push: the two verbs refuse in opposite directions —
    `push_repo` refuses WITHOUT an upstream and `publish_branch` refuses WITH one — so a shared
    handler would have to decide which of them the person meant, from a button they already chose."""
    server, _db, roots = await _setup(tmp_path, parts=[("api", None), ("web", None)])
    import glyph.improve.sourcecontrol as sc
    published = []

    async def fake_publish(root, *, run_command):
        published.append(root)
        return {"ok": True, "branch": "chore/secrets-out-of-source",
                "upstream": "origin/chore/secrets-out-of-source", "remote": "origin",
                "published": 1}

    monkeypatch.setattr(sc, "publish_branch", fake_publish)
    res = await server.source_control_publish("p1", server.SourceControlAction(root=roots["web"]))
    assert res["ok"] is True and published == [roots["web"]]
    assert res["upstream"] == "origin/chore/secrets-out-of-source"


@pytest.mark.asyncio
async def test_a_folder_from_another_project_cannot_be_published(tmp_path, monkeypatch):
    """The same guard the other four actions have. It matters here because publishing is the one
    action that leaves the machine: a row left over from another project would put someone else's
    branch on a remote."""
    server, _db, _roots = await _setup(tmp_path)
    import glyph.improve.sourcecontrol as sc
    called = []
    monkeypatch.setattr(sc, "publish_branch",
                        lambda *a, **k: called.append(a) or {"ok": True})
    res = await server.source_control_publish(
        "p1", server.SourceControlAction(root=str(tmp_path / "elsewhere")))
    assert res["ok"] is False and "this project" in res["error"]
    assert called == []


@pytest.mark.asyncio
async def test_publishing_takes_the_git_lock(tmp_path, monkeypatch):
    """It writes to the shared checkout a fix run, a session and the autopilot are all standing in —
    the same reason commit, set-aside and put-back are all under it. Status is the only one outside,
    because it is read-only and the bar polls."""
    server, _db, roots = await _setup(tmp_path)
    import glyph.improve.sourcecontrol as sc
    held = []

    async def fake_publish(root, *, run_command):
        held.append(server.app.state.engine.repo_locks.for_root(root).locked())
        return {"ok": True, "branch": "wip", "upstream": "origin/wip", "remote": "origin",
                "published": 1}

    monkeypatch.setattr(sc, "publish_branch", fake_publish)
    await server.source_control_publish("p1", server.SourceControlAction(root=roots["main"]))
    assert held == [True]


@pytest.mark.asyncio
async def test_discarding_goes_to_the_named_repository_with_the_named_files(tmp_path, monkeypatch):
    server, _db, roots = await _setup(tmp_path)
    import glyph.improve.sourcecontrol as sc
    seen = []

    async def fake_discard(root, paths, *, run_command):
        seen.append((root, paths))
        return {"ok": True, "discarded": paths}

    monkeypatch.setattr(sc, "discard_files", fake_discard)
    res = await server.source_control_discard(
        "p1", server.SourceControlAction(root=roots["main"], paths=["a.php"]))
    assert res["ok"] is True and seen == [(roots["main"], ["a.php"])]


@pytest.mark.asyncio
async def test_a_folder_from_another_project_cannot_be_discarded_in(tmp_path, monkeypatch):
    server, _db, _roots = await _setup(tmp_path)
    import glyph.improve.sourcecontrol as sc
    called = []
    monkeypatch.setattr(sc, "discard_files", lambda *a, **k: called.append(a) or {"ok": True})
    res = await server.source_control_discard(
        "p1", server.SourceControlAction(root=str(tmp_path / "elsewhere"), paths=["a.php"]))
    assert res["ok"] is False and "this project" in res["error"]
    assert called == []
