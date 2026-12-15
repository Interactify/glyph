"""Autopilot ran three `_improve_root` lookups that pick an arbitrary repository on a genuine
multi-repo project instead of the one the operation is actually about — the same hazard the rest of
this initiative already fixed everywhere else:

- `_gauntlet_round` reads an initiative's built artifact (`git rev-parse <branch>`) — the branch lives
  in whichever part the initiative was built in, not the project's default root.
- `_autopilot_issue_refill` scopes an adopted issue's fix to a detected source folder — it must look
  at every part, and the area it produces must be addressable (`<part>/<path>`) with `.part` set, or
  the fix dispatch can never find the right checkout later.
- `_start_autopilot_shift` used to resolve the ONE repository a whole shift works in, and refused a
  multi-repo project because nothing said which one. A shift now works every repository, resolving
  each item's own part when it is worked — but it must still examine every tree before it starts.

A single-repository project (no registered parts, or exactly one) must behave byte-identically to
before in all three cases."""
import asyncio
import json
from pathlib import Path

import pytest

from glyph.persistence.db import Database
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.agent.locks import RepoLocks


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


# ---- _gauntlet_round --------------------------------------------------------------------------

def _initiative(pid, part="", branch=""):
    return Proposal(id=pid, category="initiative", area="", title="t", rationale="r",
                    planned_change="c", tier="subjective",
                    source={"initiative_branch": branch}, est_risk="low",
                    status="improving", part=part)


def _fake_llm(content: str):
    class _Turn:
        pass
    turn = _Turn()
    turn.content = content

    class _LLM:
        async def complete(self, messages, tools, on_token):
            return turn
    return _LLM()


_TIE_VERDICT = json.dumps({"better": "tie", "largest_gap": "", "notes": ""})


@pytest.mark.asyncio
async def test_gauntlet_round_resolves_the_branch_in_the_initiative_own_part(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    await db.set_gauntlet("p1", enabled=True, reference_value="the reference", max_rounds=3)
    ProposalStore(pdir).save([_initiative("1", part="web", branch="initiative/1")])
    monkeypatch.setattr(server, "_reference_shots",
                        lambda pid: [{"label": "ref", "data_url": "data:image/png;base64,R"}])
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: _fake_llm(_TIE_VERDICT))

    seen_cwd = []
    async def fake_rc(argv, cwd):
        seen_cwd.append(cwd)
        return "deadbeef\n"
    monkeypatch.setattr(server, "_run_command", fake_rc)

    decision = await server._gauntlet_round(
        "p1", "1", [{"label": "after-desktop", "data_url": "data:image/png;base64,X"}])
    assert decision["action"] == "accept"
    assert seen_cwd == [web_root]        # resolved via the initiative's OWN part, not api (the default)


@pytest.mark.asyncio
async def test_gauntlet_round_skips_the_artifact_check_when_the_initiative_names_no_part(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    await db.set_gauntlet("p1", enabled=True, reference_value="the reference", max_rounds=3)
    ProposalStore(pdir).save([_initiative("1", part="", branch="initiative/1")])
    monkeypatch.setattr(server, "_reference_shots",
                        lambda pid: [{"label": "ref", "data_url": "data:image/png;base64,R"}])
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: _fake_llm(_TIE_VERDICT))

    async def fake_rc(argv, cwd):
        raise AssertionError("must not touch any checkout when the part is unknown")
    monkeypatch.setattr(server, "_run_command", fake_rc)

    # Still judged (the gauntlet itself doesn't need the artifact id) — only the stall-guard's identity
    # check is skipped, silently, rather than guessing which repository to look in.
    decision = await server._gauntlet_round(
        "p1", "1", [{"label": "after-desktop", "data_url": "data:image/png;base64,X"}])
    assert decision["action"] == "accept"


@pytest.mark.asyncio
async def test_gauntlet_round_on_a_single_repo_project_is_unaffected(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    code = tmp_path / "code"; code.mkdir()
    await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    pdir = tmp_path / "app" / "p1"
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    await db.set_gauntlet("p1", enabled=True, reference_value="the reference", max_rounds=3)
    ProposalStore(str(pdir)).save([_initiative("1", part="", branch="initiative/1")])
    monkeypatch.setattr(server, "_reference_shots",
                        lambda pid: [{"label": "ref", "data_url": "data:image/png;base64,R"}])
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: _fake_llm(_TIE_VERDICT))

    seen_cwd = []
    async def fake_rc(argv, cwd):
        seen_cwd.append(cwd)
        return "deadbeef\n"
    monkeypatch.setattr(server, "_run_command", fake_rc)

    decision = await server._gauntlet_round(
        "p1", "1", [{"label": "after-desktop", "data_url": "data:image/png;base64,X"}])
    assert decision["action"] == "accept"
    assert seen_cwd == [str(code)]


# ---- _autopilot_issue_refill ------------------------------------------------------------------

class _FakeRepoManager:
    def __init__(self, issues):
        self._issues = issues

    async def list_issues(self, slug, state):
        return {"ok": True, "issues": self._issues}

    async def read_issue(self, slug, number):
        return {"ok": True, "issue": {"body": "Please fix this."}}


@pytest.mark.asyncio
async def test_issue_refill_scopes_the_adopted_issue_to_the_right_part(tmp_path, monkeypatch):
    """'api' (the default, first-registered part) has only backend code — no detectable UI area. 'web'
    has one. Detection must consider BOTH parts (not stop at the first/default one) and the area it
    produces must say which part it's in, with `.part` set to match, or dispatch_fix_run refuses it
    later."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    (Path(api_root) / "backend").mkdir()
    (Path(api_root) / "backend" / "app.py").write_text("x = 1\n")
    (Path(web_root) / "src").mkdir()
    (Path(web_root) / "src" / "App.tsx").write_text("export const A = 1\n")
    await db.add_github_repo("acme__p1", "https://github.com/acme/p1", str(web_root), "main",
                             "gated_pr", "p1", "propose")

    monkeypatch.setattr(server, "_repo_manager",
                        lambda: _FakeRepoManager([{"number": 42, "title": "Fix the thing", "labels": []}]))

    await server._autopilot_issue_refill("p1")

    props = ProposalStore(pdir).load()
    assert len(props) == 1
    assert props[0].area == "web/src"    # addressable at the project level
    assert props[0].part == "web"        # so dispatch_fix_run resolves the right checkout


@pytest.mark.asyncio
async def test_issue_refill_declines_when_no_part_has_any_detectable_source(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    # neither part has any source folder at all
    await db.add_github_repo("acme__p1", "https://github.com/acme/p1", str(web_root), "main",
                             "gated_pr", "p1", "propose")

    async def fail_list_issues(slug, state):
        raise AssertionError("must not even list issues when there's nothing to scope a fix to")
    monkeypatch.setattr(server, "_repo_manager",
                        lambda: type("M", (), {"list_issues": fail_list_issues})())

    await server._autopilot_issue_refill("p1")
    assert ProposalStore(pdir).load() == []


@pytest.mark.asyncio
async def test_issue_refill_on_a_single_repo_project_is_unaffected(tmp_path, monkeypatch):
    from glyph import server
    root = tmp_path / "code"; (root / "src").mkdir(parents=True)
    (root / "src" / "App.tsx").write_text("export const A = 1\n")
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(root))
    await db.add_github_repo("acme__p1", "https://github.com/acme/p1", str(root), "main",
                             "gated_pr", "p1", "propose")
    server.app.state.db = db
    pdir = tmp_path / "app" / "p1"
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(server, "_repo_manager",
                        lambda: _FakeRepoManager([{"number": 7, "title": "Fix it", "labels": []}]))

    await server._autopilot_issue_refill("p1")
    props = ProposalStore(str(pdir)).load()
    assert len(props) == 1
    assert props[0].area == "src"        # unprefixed — single-repo project unaffected
    assert props[0].part == ""


# ---- _start_autopilot_shift -------------------------------------------------------------------

@pytest.mark.asyncio
async def test_start_shift_covers_every_repository_of_a_solution(tmp_path, monkeypatch):
    """It used to refuse here: a shift was handed ONE root and worked in it for its whole life, and
    nothing said which one a shift was about. Now each item resolves its own repository when it is
    worked, so the shift needs no single root — but it must still check EVERY tree before starting,
    or a dirty sibling is discovered several fixes in."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    server._autopilot_tasks.pop("p1", None)

    checked = []
    async def fake_rc(argv, cwd):
        checked.append(cwd)
        return ""                                  # clean tree everywhere
    monkeypatch.setattr(server, "_run_command", fake_rc)

    started = asyncio.Event()
    async def fake_run(project_id, root):
        started.set()
        await asyncio.sleep(3600)
    monkeypatch.setattr(server, "_run_autopilot", fake_run)

    res = await server._start_autopilot_shift("p1")
    assert res["ok"] is True and res["state"] == "running"
    await asyncio.wait_for(started.wait(), timeout=2)
    assert set(checked) == {api_root, web_root}    # both trees examined, not just the default part

    task = server._autopilot_tasks.pop("p1", None)
    if task:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_start_shift_names_the_repository_whose_tree_is_dirty(tmp_path, monkeypatch):
    """"you have uncommitted changes on 'main'" is unactionable when the project has four of them."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    server._autopilot_tasks.pop("p1", None)

    async def fake_rc(argv, cwd):
        if cwd == web_root and argv[:2] == ["git", "status"]:
            return " M src/App.tsx\n"
        if argv[:2] == ["git", "rev-parse"]:
            return "main\n"
        return ""
    monkeypatch.setattr(server, "_run_command", fake_rc)

    async def fake_run(project_id, root):
        raise AssertionError("must not start a shift with a dirty tree")
    monkeypatch.setattr(server, "_run_autopilot", fake_run)

    res = await server._start_autopilot_shift("p1")
    assert res["ok"] is False
    assert "web" in res["error"] and "uncommitted" in res["error"]
    assert "p1" not in server._autopilot_tasks    # slot not left reserved


@pytest.mark.asyncio
async def test_start_shift_on_a_single_repo_project_is_unaffected(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    code = tmp_path / "code"; code.mkdir()
    await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    server._autopilot_tasks.pop("p1", None)
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / "p1"))

    started = asyncio.Event()
    seen_roots = []
    async def fake_run(project_id, root):
        seen_roots.append(root)
        started.set()
        await asyncio.sleep(3600)
    monkeypatch.setattr(server, "_run_autopilot", fake_run)

    res = await server._start_autopilot_shift("p1")
    assert res["ok"] is True and res["state"] == "running"
    await asyncio.wait_for(started.wait(), timeout=2)
    assert seen_roots == [str(code)]

    task = server._autopilot_tasks.pop("p1", None)
    if task:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_start_shift_on_a_genuinely_rootless_project_keeps_the_old_wording(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")                 # no root_dir, no parts, no sessions
    server.app.state.db = db
    server._autopilot_tasks.pop("p1", None)

    res = await server._start_autopilot_shift("p1")
    assert res["ok"] is False and "project folder" in res["error"]


@pytest.mark.asyncio
async def test_the_refusal_carries_what_to_commit_and_a_message_for_it(tmp_path, monkeypatch):
    """A refusal the user can act on from the screen they are already looking at. The real one cost
    six hours: a shift blocked at 10:00 by one modified lock file, and nobody at the keyboard."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    server._autopilot_tasks.pop("p1", None)

    async def fake_rc(argv, cwd):
        if cwd == web_root and argv[:3] == ["git", "status", "--porcelain"]:
            return " M package-lock.json\n"
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return "main\n"
        return ""
    monkeypatch.setattr(server, "_run_command", fake_rc)

    async def fake_run(project_id, root):
        raise AssertionError("must not start a shift with a dirty tree")
    monkeypatch.setattr(server, "_run_autopilot", fake_run)

    res = await server._start_autopilot_shift("p1")
    assert res["ok"] is False
    assert res["uncommitted"]["part"] == "web"
    assert res["uncommitted"]["files"] == [{"code": "M", "path": "package-lock.json"}]
    assert res["uncommitted"]["message"] == "chore(deps): update package-lock.json"


@pytest.mark.asyncio
async def test_a_refusal_that_is_not_about_uncommitted_work_offers_no_commit(tmp_path, monkeypatch):
    """Parked on someone's feature branch with a clean tree — there is nothing to commit, and
    offering to would be nonsense."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    server._autopilot_tasks.pop("p1", None)

    async def fake_rc(argv, cwd):
        if argv[:3] == ["git", "status", "--porcelain"]:
            return ""
        if argv == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return "feat/editor\n"
        if argv == ["git", "rev-parse", "--abbrev-ref", "origin/HEAD"]:
            return "origin/main\n"
        return ""
    monkeypatch.setattr(server, "_run_command", fake_rc)
    monkeypatch.setattr(server, "_run_autopilot", lambda *a: None)

    res = await server._start_autopilot_shift("p1")
    assert res["ok"] is False and res["uncommitted"] is None
    assert "feat/editor" in res["error"]


class _PerRepoIssues:
    """Two trackers, each with its own issue."""

    def __init__(self, by_slug):
        self._by_slug = by_slug
        self.listed = []

    async def list_issues(self, slug, state):
        self.listed.append(slug)
        return {"ok": True, "issues": self._by_slug.get(slug, [])}

    async def read_issue(self, slug, number):
        return {"ok": True, "issue": {"body": f"Please fix {slug}#{number}."}}


@pytest.mark.asyncio
async def test_issue_refill_reads_every_tracker_and_scopes_each_to_its_own_repo(tmp_path, monkeypatch):
    """One tracker was read and its issues scoped to whichever part had a detectable source folder
    first. On a four-part solution that means three repositories' issues are never adopted at all —
    and the ones that are get dispatched into another repository's checkout."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    (Path(api_root) / "src").mkdir(); (Path(api_root) / "src" / "app.ts").write_text("export const a = 1\n")
    (Path(web_root) / "src").mkdir(); (Path(web_root) / "src" / "App.tsx").write_text("export const A = 1\n")
    await db.add_github_repo("acme__api", "https://github.com/acme/api", api_root, "main",
                             "gated_pr", "p1", "propose")
    await db.add_github_repo("acme__web", "https://github.com/acme/web", web_root, "main",
                             "gated_pr", "p1", "propose")

    mgr = _PerRepoIssues({
        "acme__api": [{"number": 11, "title": "API returns 500", "labels": []}],
        "acme__web": [{"number": 22, "title": "Button is invisible", "labels": []}],
    })
    monkeypatch.setattr(server, "_repo_manager", lambda: mgr)

    await server._autopilot_issue_refill("p1")

    assert sorted(mgr.listed) == ["acme__api", "acme__web"]
    props = {p.source["issue_number"]: p for p in ProposalStore(pdir).load()}
    assert set(props) == {11, 22}
    assert props[11].part == "api" and props[11].area.startswith("api/")
    assert props[22].part == "web" and props[22].area.startswith("web/")


@pytest.mark.asyncio
async def test_a_part_with_nothing_to_scope_to_is_skipped_not_misfiled(tmp_path, monkeypatch):
    """An issue that cannot be scoped inside its OWN repository is left on the tracker. Scoping it
    into a sibling would send the fix to the wrong checkout — worse than not adopting it."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    (Path(web_root) / "src").mkdir(); (Path(web_root) / "src" / "App.tsx").write_text("x\n")
    # api has no source folder at all
    await db.add_github_repo("acme__api", "https://github.com/acme/api", api_root, "main",
                             "gated_pr", "p1", "propose")
    await db.add_github_repo("acme__web", "https://github.com/acme/web", web_root, "main",
                             "gated_pr", "p1", "propose")
    mgr = _PerRepoIssues({"acme__api": [{"number": 11, "title": "API is slow", "labels": []}],
                          "acme__web": [{"number": 22, "title": "Button", "labels": []}]})
    monkeypatch.setattr(server, "_repo_manager", lambda: mgr)

    await server._autopilot_issue_refill("p1")
    props = ProposalStore(pdir).load()
    assert [p.source["issue_number"] for p in props] == [22]
    assert "acme__api" not in mgr.listed          # nothing to scope to → not even listed


@pytest.mark.asyncio
async def test_stale_leases_are_released_on_every_tracker(tmp_path, monkeypatch):
    """A crash leaves a lease label on whichever repo was mid-fix. Sweeping one tracker leaves the
    others claiming work nobody is doing."""
    from glyph import server
    from glyph.improve.issues import LEASE_LABEL
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    await db.add_github_repo("acme__api", "https://github.com/acme/api", api_root, "main",
                             "gated_pr", "p1", "propose")
    await db.add_github_repo("acme__web", "https://github.com/acme/web", web_root, "main",
                             "gated_pr", "p1", "propose")
    removed = []

    class _Leases:
        async def list_issues(self, slug, state):
            return {"ok": True, "issues": [{"number": 7, "labels": [{"name": LEASE_LABEL}]}]}

        async def label_issue(self, slug, number, add=None, remove=None):
            removed.append((slug, number, tuple(remove or ())))
            return {"ok": True}

    monkeypatch.setattr(server, "_repo_manager", lambda: _Leases())
    await server._reconcile_issue_leases("p1")
    assert sorted(s for s, _n, _r in removed) == ["acme__api", "acme__web"]


@pytest.mark.asyncio
async def test_one_unreachable_tracker_does_not_hide_the_others_leases(tmp_path, monkeypatch):
    from glyph import server
    from glyph.improve.issues import LEASE_LABEL
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    await db.add_github_repo("acme__api", "https://github.com/acme/api", api_root, "main",
                             "gated_pr", "p1", "propose")
    await db.add_github_repo("acme__web", "https://github.com/acme/web", web_root, "main",
                             "gated_pr", "p1", "propose")
    removed = []

    class _OneDown:
        async def list_issues(self, slug, state):
            if slug == "acme__api":
                raise RuntimeError("gh: could not reach github")
            return {"ok": True, "issues": [{"number": 7, "labels": [{"name": LEASE_LABEL}]}]}

        async def label_issue(self, slug, number, add=None, remove=None):
            removed.append(slug)
            return {"ok": True}

    monkeypatch.setattr(server, "_repo_manager", lambda: _OneDown())
    await server._reconcile_issue_leases("p1")
    assert removed == ["acme__web"]


@pytest.mark.asyncio
async def test_the_commit_endpoint_stages_only_what_the_card_showed(tmp_path, monkeypatch):
    """The whole design — module docstring, function docstring, commit message and the card itself
    — says only the shown paths are staged. The endpoint sent none, so the server re-read the tree
    at press time: a file saved while the card was on screen landed in a commit whose subject
    named only the file the user approved."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()
    staged, committed = [], []

    async def git(argv, cwd):
        if argv[:2] == ["git", "add"]:
            staged.append((cwd, tuple(argv[3:])))
            return ""
        if argv[:2] == ["git", "commit"]:
            committed.append(argv)
            return ""
        if argv[:3] == ["git", "status", "--porcelain"]:
            return " M package-lock.json\n M half-written.ts\n" if not staged else ""
        if argv[:3] == ["git", "diff", "--cached"]:
            return "package-lock.json\n"
        if argv[:2] == ["git", "rev-parse"]:
            return "abc1234\n" if committed else "0000000\n"   # HEAD moves when a commit lands
        return ""
    monkeypatch.setattr(server, "_run_command", git)

    res = await server.autopilot_commit_uncommitted("p1", server.AutopilotCommit(
        part="web", root=web_root, message="chore(deps): update package-lock.json",
        paths=["package-lock.json"]))
    assert res["ok"] is True
    assert staged == [(web_root, ("package-lock.json",))]


@pytest.mark.asyncio
async def test_a_card_from_another_project_cannot_commit_here(tmp_path, monkeypatch):
    """The card outlives a project switch (nothing unmounts it), and `""` — a single-repository
    project's part name — matches any project. The absolute root the refusal carried is the only
    thing that can tell them apart."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    server.app.state.engine = type("E", (), {"repo_locks": RepoLocks()})()

    async def git(argv, cwd):
        raise AssertionError("touched a checkout for a card belonging to another project")
    monkeypatch.setattr(server, "_run_command", git)

    res = await server.autopilot_commit_uncommitted("p1", server.AutopilotCommit(
        part="", root=str(tmp_path / "somewhere-else"), message="m", paths=["a.ts"]))
    assert res["ok"] is False and "this project" in res["error"]


@pytest.mark.asyncio
async def test_the_subjective_review_covers_every_part_and_records_which(tmp_path, monkeypatch):
    """It reviewed repo[0] only, and the proposals it produced carried no part — so
    `dispatch_fix_run` refused every one of them. Four categories generated board items each shift
    that could never be worked, while three of four repositories were never reviewed at all."""
    from glyph import server
    from glyph.knowledge.improve import Proposal
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    for root in (api_root, web_root):
        (Path(root) / "src").mkdir()
        (Path(root) / "src" / "a.ts").write_text("export const a = 1\n")

    seen = []

    def fake_reviewer(_llm):
        async def review(area, code, cats):
            seen.append(area)
            return [Proposal(id=f"x{len(seen)}", category="improvement", area=area, title=f"t {area}",
                             rationale="r", planned_change="c", tier="subjective",
                             source={"area": area}, est_risk="med", status="proposed")]
        return review
    monkeypatch.setattr("glyph.improve.review.make_reviewer", fake_reviewer)
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: object())
    monkeypatch.setattr(server, "_read_area_code", lambda root, area: "code")
    # The second check, confirming everything (explicit): this test is about the parts.
    from tests.backend.second_check_fakes import ConfirmAllEngine
    monkeypatch.setattr(server.app.state, "engine", ConfirmAllEngine(), raising=False)

    await server._autopilot_subjective_refill("p1", api_root, set(), {"improvement"})

    assert sorted(seen) == ["api/src", "web/src"]           # both repositories reviewed
    props = {p.area: p.part for p in ProposalStore(pdir).load()}
    assert props == {"api/src": "api", "web/src": "web"}    # …and each says which one it is in


@pytest.mark.asyncio
async def test_the_same_issue_number_in_two_repos_is_adopted_twice(tmp_path, monkeypatch):
    """Issue numbers restart at 1 in every repository. Deduping on the bare number meant #3 adopted
    from the first tracker permanently hid #3 in all the others — a human-filed issue in three of
    four repos would never be picked up, ever."""
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    for root in (api_root, web_root):
        (Path(root) / "src").mkdir(); (Path(root) / "src" / "a.ts").write_text("x\n")
    await db.add_github_repo("acme__api", "https://github.com/acme/api", api_root, "main",
                             "gated_pr", "p1", "propose")
    await db.add_github_repo("acme__web", "https://github.com/acme/web", web_root, "main",
                             "gated_pr", "p1", "propose")
    mgr = _PerRepoIssues({"acme__api": [{"number": 3, "title": "API bug", "labels": []}],
                          "acme__web": [{"number": 3, "title": "Web bug", "labels": []}]})
    monkeypatch.setattr(server, "_repo_manager", lambda: mgr)

    await server._autopilot_issue_refill("p1")
    titles = sorted(p.title for p in ProposalStore(pdir).load())
    assert titles == ["API bug", "Web bug"]


@pytest.mark.asyncio
async def test_an_already_adopted_issue_is_not_adopted_again(tmp_path, monkeypatch):
    from glyph import server
    db, pdir, api_root, web_root = await _multi_part_project(tmp_path, monkeypatch, server)
    (Path(api_root) / "src").mkdir(); (Path(api_root) / "src" / "a.ts").write_text("x\n")
    await db.add_github_repo("acme__api", "https://github.com/acme/api", api_root, "main",
                             "gated_pr", "p1", "propose")
    mgr = _PerRepoIssues({"acme__api": [{"number": 3, "title": "API bug", "labels": []}]})
    monkeypatch.setattr(server, "_repo_manager", lambda: mgr)

    await server._autopilot_issue_refill("p1")
    await server._autopilot_issue_refill("p1")
    assert len(ProposalStore(pdir).load()) == 1
