"""A fix run is scoped to the repository its proposal names.

Found live. The proposal for `@nivo/legends` names `acme-api`, and `dispatch_fix_run` set
the session's working directory to that root — but the run was also handed every OTHER part of the
solution as equally in bounds: `FilesTool.part_roots`, the shell approver, and a working-directory
note saying a change spanning two parts is ordinary. The run branched, ran npm, and committed three
times inside `acme.example`, deleting 549 lines from a lock file in a repository nobody had
asked it to touch — while the gate looked at the working directory and saw nothing there.

That widening is right for a CHAT session about the whole solution. A scoped fix is the opposite
case: one advisory, one manifest, one repository.
"""
import json

import pytest

from glyph.agent.engine import Engine
from glyph.knowledge.improve import Proposal, ProposalStore


def _seed(tmp_path, monkeypatch, part):
    pdir = tmp_path / "pdata"
    (pdir / "improve").mkdir(parents=True)
    ProposalStore(str(pdir)).save([Proposal(
        id="prop-1", category="dependencies", area="package.json", title="Pin @nivo/legends",
        rationale="r", planned_change="c", tier="verifiable", source={}, est_risk="low",
        status="in_progress", part=part)])
    import glyph.improve.dispatch as dispatch_mod
    monkeypatch.setattr(dispatch_mod, "project_dir", lambda pid: str(pdir))
    return pdir


async def test_a_fix_runs_boundary_is_its_own_repository(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, "api")
    eng = Engine.__new__(Engine)
    part = await eng._proposal_part({"project_id": "p1", "proposal_id": "prop-1"})
    assert part == "api"


async def test_a_proposal_with_no_part_leaves_the_boundary_alone(tmp_path, monkeypatch):
    """A proposal written before `part` existed must not silently narrow anything."""
    _seed(tmp_path, monkeypatch, "")
    eng = Engine.__new__(Engine)
    assert await eng._proposal_part({"project_id": "p1", "proposal_id": "prop-1"}) == ""


async def test_a_chat_session_keeps_the_whole_solution(tmp_path, monkeypatch):
    """The widening exists for exactly this: a change spanning two parts is ordinary here."""
    _seed(tmp_path, monkeypatch, "api")
    eng = Engine.__new__(Engine)
    assert await eng._proposal_part({"project_id": "p1", "proposal_id": None}) == ""
    assert await eng._proposal_part(None) == ""


async def test_an_unreadable_ledger_narrows_nothing(tmp_path, monkeypatch):
    import glyph.improve.dispatch as dispatch_mod
    monkeypatch.setattr(dispatch_mod, "project_dir", lambda pid: str(tmp_path / "nowhere"))
    eng = Engine.__new__(Engine)
    assert await eng._proposal_part({"project_id": "p1", "proposal_id": "prop-1"}) == ""


async def test_the_run_is_handed_only_its_own_repository(tmp_path, monkeypatch):
    """The behaviour, not just the lookup: `part_roots` is what makes a sibling repo reachable to
    `files`, and the same list feeds the shell approver and the working-directory note."""
    from glyph.agent.llm import AssistantTurn
    from glyph.builtin.tools import FilesTool
    from glyph.knowledge.store import KnowledgeStore
    from glyph.persistence.db import Database
    from glyph.tools.base import ToolRegistry
    from glyph.tools.shell import ShellTool

    _seed(tmp_path, monkeypatch, "api")
    import subprocess
    api = tmp_path / "api"; api.mkdir()
    web = tmp_path / "web"; web.mkdir()
    for d in (api, web):          # real repos, so prepare_fix succeeds and cannot mask the assertion
        subprocess.run(["git", "init", "-q"], cwd=d, check=True)
        subprocess.run(["git", "config", "user.email", "t@t"], cwd=d, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=d, check=True)
        (d / "package.json").write_text("{}")
        subprocess.run(["git", "add", "-A"], cwd=d, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "base"], cwd=d, check=True, capture_output=True)
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(api))
    await db.create_part("p1", "web", str(web))
    await db.create_session("s1", "p1", "Fix", proposal_id="prop-1")
    await db.set_session_working_dir("s1", str(api))

    seen: list = []

    def registry_factory(store=None, disabled=None):
        files = FilesTool()
        seen.append(files)
        return ToolRegistry([ShellTool(), files])

    class _LLM:
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            return AssistantTurn(content="done", tool_calls=[])

    eng = Engine(db=db, llm_factory=lambda model=None: _LLM(),
                 registry_factory=registry_factory,
                 store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                 broadcast=lambda e: None, reflect_enabled=lambda: False)
    eng.start()
    await eng.enqueue("s1", "p1", "fix the advisory")
    await eng.resume()
    await eng.queue_idle()

    assert seen, "the registry was never built"
    assert seen[0].part_roots == [str(api)], (
        "a fix for `api` must not be handed `web` as equally in bounds — that is how three commits "
        "landed in the wrong repository")
    await db.close()
