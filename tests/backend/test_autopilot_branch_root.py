"""autopilot_diff / autopilot_merge act on the improve/autopilot integration branch — but on a
multi-repo project EACH part carries its own such branch (dispatch_fix_run stacks a fix onto the
branch inside the proposal's own part). Neither endpoint names a proposal in its request, so which
repository's branch is 'the' one to show is resolved from `current_id` — the proposal autopilot most
recently worked on — via the same part-resolution every other proposal-scoped action uses. A wrong
guess here would diff or merge the wrong checkout invisibly, so an unresolvable project must refuse."""
import asyncio

import pytest

from glyph.persistence.db import Database
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.agent.locks import RepoLocks


def _prop(pid, part=""):
    return Proposal(id=pid, category="bugfix", area="a.py", title="t", rationale="r",
                    planned_change="c", tier="verifiable",
                    source={"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1,
                           "severity": "low"},
                    est_risk="low", status="delivered", part=part)


async def _multi_part_project(tmp_path, monkeypatch, server):
    pdir = tmp_path / "app" / "p1"; pdir.mkdir(parents=True)
    api_root = tmp_path / "api"; api_root.mkdir()
    web_root = tmp_path / "web"; web_root.mkdir()
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(api_root))
    await db.create_part("p1", "web", str(web_root))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    return db, str(pdir), str(api_root), str(web_root)


# ---- autopilot_diff ------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_diff_uses_the_repository_of_the_last_dispatched_proposal(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="web")])
    await db.set_autopilot("p1", current_id="1")

    seen_cwd = []
    async def fake_rc(argv, cwd):
        seen_cwd.append(cwd)
        return ""                        # branch doesn't exist → empty diff, but cwd is what we check
    monkeypatch.setattr(server, "_run_command", fake_rc)

    res = await server.autopilot_diff("p1")
    assert res["ok"] is True and res["diff"] == ""
    assert seen_cwd == [web_root]        # resolved via the proposal's OWN part, not api (the default)


@pytest.mark.asyncio
async def test_diff_refuses_when_autopilot_has_never_dispatched_anything(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    # current_id is unset (autopilot never ran) — nothing tells us which repository to show

    async def fake_rc(argv, cwd):
        raise AssertionError("must not touch any checkout when the target repository is unknown")
    monkeypatch.setattr(server, "_run_command", fake_rc)

    res = await server.autopilot_diff("p1")
    assert res["ok"] is False and res["diff"] == ""
    assert "hasn't worked on anything" in res["error"]


@pytest.mark.asyncio
async def test_diff_refuses_when_the_last_dispatched_proposal_names_no_part(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="")])
    await db.set_autopilot("p1", current_id="1")

    async def fake_rc(argv, cwd):
        raise AssertionError("must not touch any checkout when the part is unknown")
    monkeypatch.setattr(server, "_run_command", fake_rc)

    res = await server.autopilot_diff("p1")
    assert res["ok"] is False
    assert "repository" in res["error"] and "scan" in res["error"]


@pytest.mark.asyncio
async def test_diff_on_a_single_repo_project_is_unaffected_by_current_id(tmp_path, monkeypatch):
    """No real parts at all: resolution goes straight through the ordinary single root, regardless of
    whether autopilot has ever run — there's only one repository it could possibly mean."""
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    code = tmp_path / "code"; code.mkdir()
    await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db

    seen_cwd = []
    async def fake_rc(argv, cwd):
        seen_cwd.append(cwd)
        return ""
    monkeypatch.setattr(server, "_run_command", fake_rc)

    res = await server.autopilot_diff("p1")
    assert res["ok"] is True
    assert seen_cwd == [str(code)]


# ---- autopilot_merge ------------------------------------------------------------------------------

def _merge_rc(seen_cwd):
    async def fake_rc(argv, cwd):
        seen_cwd.append(cwd)
        if argv[:2] == ["git", "rev-parse"]:
            return "main\n"
        if argv[:3] == ["git", "rev-list", "--count"]:
            return "0\n"
        return ""
    return fake_rc


@pytest.mark.asyncio
async def test_merge_uses_the_repository_of_the_last_dispatched_proposal(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="web")])
    await db.set_autopilot("p1", current_id="1", state="paused")
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()

    seen_cwd = []
    monkeypatch.setattr(server, "_run_command", _merge_rc(seen_cwd))

    await server.autopilot_merge("p1")
    assert seen_cwd and all(c == web_root for c in seen_cwd)   # every git call ran in web's checkout


@pytest.mark.asyncio
async def test_merge_refuses_when_the_last_dispatched_proposal_names_no_part(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="")])
    await db.set_autopilot("p1", current_id="1", state="paused")
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()

    async def fake_rc(argv, cwd):
        raise AssertionError("must not touch any checkout when the part is unknown")
    monkeypatch.setattr(server, "_run_command", fake_rc)

    res = await server.autopilot_merge("p1")
    assert res["ok"] is False
    assert "repository" in res["error"] and "scan" in res["error"]


@pytest.mark.asyncio
async def test_merge_still_refuses_while_autopilot_is_running_before_resolving_anything(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    await db.set_autopilot("p1", state="running")

    async def fake_rc(argv, cwd):
        raise AssertionError("must not resolve a repository while autopilot is running")
    monkeypatch.setattr(server, "_run_command", fake_rc)

    res = await server.autopilot_merge("p1")
    assert res["ok"] is False and "pause autopilot" in res["error"]


@pytest.mark.asyncio
async def test_the_branch_is_resolved_from_where_a_fix_was_delivered(tmp_path, monkeypatch):
    """`current_id` is written at DISPATCH and names what is being worked. The moment the next item
    comes from another part — or fails its gate, so that repo never gets an `improve/autopilot`
    branch at all — Branch diff pointed there and reported "(no changes)" while a verified fix sat
    on another repository's branch. `delivered_root` was already recorded and read by nothing."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    delivered = _prop("1", part="web")
    delivered.source = {**delivered.source, "delivered_root": web_root}
    ProposalStore(pdir).save([delivered, _prop("2", part="api")])
    await db.set_autopilot("p1", current_id="2")          # api was picked up after web was delivered

    seen = []
    async def fake_rc(argv, cwd):
        seen.append(cwd)
        return ""
    monkeypatch.setattr(server, "_run_command", fake_rc)

    await server.autopilot_diff("p1")
    assert seen and set(seen) == {web_root}


@pytest.mark.asyncio
async def test_it_still_falls_back_to_what_is_being_worked(tmp_path, monkeypatch):
    """Before anything has been delivered there is nothing better to go on."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    ProposalStore(pdir).save([_prop("1", part="api")])
    await db.set_autopilot("p1", current_id="1")

    seen = []
    async def fake_rc(argv, cwd):
        seen.append(cwd)
        return ""
    monkeypatch.setattr(server, "_run_command", fake_rc)

    await server.autopilot_diff("p1")
    assert seen and set(seen) == {api_root}
