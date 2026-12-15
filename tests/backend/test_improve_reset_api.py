"""Resetting the Improve board — the "start over" that `sweeps.py` describes but nothing exposed.

The board's own memory lives in the rows: `ProposalStore.replace_for_categories` keeps every
non-`proposed` proposal and uses it as a key so a re-scan never re-surfaces a dismissed finding. A
sweep marker suppresses a whole pile. Both live in the project's `improve/` directory, which is why
sweeps.py's docstring names deleting that directory as the way to start over — "there is no separate
place that remembers a sweep once the directory is gone".

So this endpoint removes that directory and nothing else. What it must NOT take is the rest of the
project directory: `outcomes.json` records what the user tends to accept, which is about them and not
about these rows, and the integration scan and orientation are knowledge about the code that no
board reset should cost.
"""
import json

from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.persistence.db import Database


async def _setup(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    server.app.state.db = db
    pdir = tmp_path / "app" / "p1"
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    return server, pdir


def _proposal(pid: str, status: str = "proposed") -> Proposal:
    return Proposal(id=pid, category="bugfix", area="", title=f"t-{pid}", rationale="r",
                    planned_change="c", tier="verifiable", est_risk="low", status=status,
                    source={"tool": "ruff", "rule_id": "F401", "file": "a.py", "line": 1})


async def test_reset_removes_every_proposal_and_every_sweep_marker(tmp_path, monkeypatch):
    server, pdir = await _setup(tmp_path, monkeypatch)
    ProposalStore(str(pdir)).save([_proposal("a"), _proposal("b", "dismissed")])
    sweeps = pdir / "improve" / "sweeps.json"
    sweeps.write_text(json.dumps({"markers": {"": {"bugfix": {"commit": "abc", "swept_at": "x"}}}}))

    res = await server.improve_reset("p1")

    assert res["ok"] is True
    assert res["proposals"] == 2          # what it removed, so the UI can say so afterwards
    assert res["sweep_markers"] == 1
    assert ProposalStore(str(pdir)).load() == []
    assert not sweeps.exists()
    assert not (pdir / "improve").exists()


async def test_reset_without_a_board_is_a_quiet_no_op(tmp_path, monkeypatch):
    server, _pdir = await _setup(tmp_path, monkeypatch)

    res = await server.improve_reset("p1")

    assert res["ok"] is True
    assert res["proposals"] == 0 and res["sweep_markers"] == 0


async def test_reset_leaves_the_rest_of_the_project_directory_alone(tmp_path, monkeypatch):
    server, pdir = await _setup(tmp_path, monkeypatch)
    ProposalStore(str(pdir)).save([_proposal("a")])
    (pdir / "outcomes.json").write_text('{"accepted": 3}')
    (pdir / "integrations_scan.json").write_text('{"edges": []}')
    (pdir / "orientation.json").write_text('{"parts": []}')

    await server.improve_reset("p1")

    assert json.loads((pdir / "outcomes.json").read_text()) == {"accepted": 3}
    assert (pdir / "integrations_scan.json").is_file()
    assert (pdir / "orientation.json").is_file()


async def test_reset_counts_a_board_it_could_not_parse_as_empty_rather_than_failing(tmp_path, monkeypatch):
    """A corrupt proposals.json must still be removable — it is exactly the state a person resets
    from. `ProposalStore.load` already answers [] for unreadable JSON, so the count is 0 and the
    removal still happens."""
    server, pdir = await _setup(tmp_path, monkeypatch)
    (pdir / "improve").mkdir(parents=True)
    (pdir / "improve" / "proposals.json").write_text("{not json")

    res = await server.improve_reset("p1")

    assert res["ok"] is True and res["proposals"] == 0
    assert not (pdir / "improve").exists()
