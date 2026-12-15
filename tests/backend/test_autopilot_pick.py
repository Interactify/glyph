"""Integration coverage for `pick()`/`refill()` — the real closures `server._autopilot_deps` builds,
not the pure predicates in `improve/prioritize.py` (those are covered standalone by
`test_improve_prioritize.py`). This file used to be `test_autopilot_value_floor.py`: it covered the
capability-ranked "value floor" that withheld a pick when nothing on the board served a ranked
capability. That mechanism is gone (task 7 fix round 1) — capabilities can no longer be created by
any code path, so the floor was permanently self-disabled and unreachable, and it has been deleted
outright from both `pick()` and `refill()` rather than left as a safeguard that can never fire.

What survives in `pick()`/`refill()`'s real wiring, and is exercised here instead: continuations
(`status == "improving"`) always sort ahead of fresh proposals; a build failure or a human-filed
issue jumps the queue over severity via `value_score`'s blocking/goal-bonus terms; and `refill()`
narrates a genuinely empty board honestly.

The gate that replaced the floor — what an item serves in the business picture (phase 6) — is
covered in `test_serves.py`; with no picture it is off, which is what every test here runs with."""
import pytest

from glyph.persistence.db import Database
from glyph.knowledge.improve import Proposal, ProposalStore


def _prop(pid, category="bugfix", area="src/misc", status="proposed", severity="med"):
    return Proposal(id=pid, category=category, area=area, title=pid, rationale="r",
                    planned_change="c", tier="verifiable", source={"severity": severity},
                    est_risk="low", status=status)


async def _rig(tmp_path, monkeypatch, proposals):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    (tmp_path / "code").mkdir()
    await db.create_project("p1", "P", root_dir=str(tmp_path / "code"))
    server.app.state.db = db
    pdir = tmp_path / "app" / "p1"
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    server._autopilot_logs.pop("p1", None)
    ProposalStore(str(pdir)).save(list(proposals))
    return server


def _logs(server):
    return [l["text"] for l in server._autopilot_logs.get("p1", [])]


# ---- continuation exemption ---------------------------------------------------------------------
# A continuation already holds a real branch mid-improvement, so finishing it beats starting
# something new — even something that would otherwise outrank it on value_score alone.

@pytest.mark.asyncio
async def test_continuation_is_picked_over_a_higher_scoring_fresh_proposal(tmp_path, monkeypatch):
    server = await _rig(
        tmp_path, monkeypatch,
        proposals=[
            _prop("continuing", category="bugfix", area="src/util", status="improving", severity="low"),
            # An issue gets a +15 goal bonus in value_score — it would win on score alone if the sort
            # didn't put continuations first regardless of score.
            _prop("fresh_issue", category="issue", area="src/checkout", status="proposed", severity="high"),
        ],
    )
    pick, *_rest = server._autopilot_deps("p1", str(tmp_path / "code"))
    chosen = await pick(set(), set())
    assert chosen is not None and chosen["id"] == "continuing"


@pytest.mark.asyncio
async def test_continuation_is_picked_when_it_is_the_only_thing_on_the_board(tmp_path, monkeypatch):
    server = await _rig(
        tmp_path, monkeypatch,
        proposals=[_prop("continuing", category="bugfix", area="src/util", status="improving",
                         severity="low")],
    )
    pick, *_rest = server._autopilot_deps("p1", str(tmp_path / "code"))
    chosen = await pick(set(), set())
    assert chosen is not None and chosen["id"] == "continuing"


# ---- build/issue queue-jumping -------------------------------------------------------------------
# value_score gives a build failure a +1000 "blocking" term (nothing else can be honestly verified
# while the tree doesn't compile) and a human-filed issue a +15 goal bonus — both outrank a plain
# bugfix on severity alone.

@pytest.mark.asyncio
async def test_a_build_failure_is_picked_over_a_higher_severity_bugfix(tmp_path, monkeypatch):
    server = await _rig(
        tmp_path, monkeypatch,
        proposals=[
            _prop("lint1", category="bugfix", area="src/util", severity="high"),
            _prop("build1", category="build", area="docs/irrelevant", severity="low"),
        ],
    )
    pick, *_rest = server._autopilot_deps("p1", str(tmp_path / "code"))
    chosen = await pick(set(), set())
    assert chosen is not None and chosen["id"] == "build1"


@pytest.mark.asyncio
async def test_a_human_filed_issue_is_picked_over_a_plain_bugfix(tmp_path, monkeypatch):
    # value_score's +15 goal bonus for a human-filed issue is a nudge, not an override — it only
    # needs to beat an item it is genuinely more valuable than, so both sit at the same severity.
    server = await _rig(
        tmp_path, monkeypatch,
        proposals=[
            _prop("lint1", category="bugfix", area="src/util", severity="low"),
            _prop("issue1", category="issue", area="docs/irrelevant", severity="low"),
        ],
    )
    pick, *_rest = server._autopilot_deps("p1", str(tmp_path / "code"))
    chosen = await pick(set(), set())
    assert chosen is not None and chosen["id"] == "issue1"


# ---- refill() narration ---------------------------------------------------------------------------

async def _no_scan(monkeypatch):
    """refill() would otherwise run the real scanners against a fake project directory — patch
    scan_project to a fast no-op so this test exercises only the log-line honesty, not scanning."""
    from glyph.improve import scan as scan_mod
    async def fake_scan_project(*a, **kw):
        return scan_mod.ScanResult()
    monkeypatch.setattr(scan_mod, "scan_project", fake_scan_project)


@pytest.mark.asyncio
async def test_refill_says_nothing_is_left_the_loop_can_take(tmp_path, monkeypatch):
    # Not "the board is empty": a finding waiting for the person's Plan stays on the board while the
    # loop has nothing it can take, and "Board empty" read as false next to it.
    await _no_scan(monkeypatch)
    server = await _rig(tmp_path, monkeypatch, proposals=[])
    await server.app.state.db.set_autopilot("p1", categories=["bugfix"])
    pick, dispatch, wait_terminal, deliver, reclaim, refill, on_state, note, holder = \
        server._autopilot_deps("p1", str(tmp_path / "code"))

    chosen = await pick(set(), set())
    assert chosen is None

    server._autopilot_logs.setdefault("p1", []).clear()
    await refill()
    logs = _logs(server)
    assert logs and "nothing left the loop can take" in logs[0].lower()
    assert "empty" not in logs[0].lower()
