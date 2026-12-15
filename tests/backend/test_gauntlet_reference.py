"""The gauntlet's reference lookup: when the task tree has produced the file its `makes_reference`
task promised, and that file still exists on disk, it can serve as the quality bar WITHOUT a
separately captured screenshot. It never displaces one, though — a CAPTURED reference is the
person's deliberate act and wins. A project with no plan, or a plan with no reference, yields
nothing; `project_reference_shots` never captures anything itself.

The second half of this file exercises the real caller, `server._gauntlet_round`, end to end: a
lookup nothing calls is not a feature, it is dead code with tests — the exact "built but unreachable"
failure this branch exists to remove."""
from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from glyph.improve.gauntlet import project_reference_shots

# A minimal valid PNG (1x1, transparent) — enough for a real read+base64 round trip.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


@dataclass
class _Node:
    """TaskNode-shaped enough for the lookup (duck-typed: children, reference)."""
    id: str
    children: list = field(default_factory=list)
    reference: str = ""
    makes_reference: bool = False


def _lookup(nodes, root):
    """`project_reference_shots` over ONE tree: write `nodes` into a blueprint store under `root`
    and read them back the way the production caller does. `tree_reference_shots` used to be a
    second entry point for exactly this and nothing called it — it duplicated
    `_reference_candidates` + `_shots_for_winner`, the two building blocks below it."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    base = Path(root) / ".glyph"
    store = BlueprintStore(str(base))
    for n in (nodes or []):
        store.write_node("s1", TaskNode(id=n.id, title=n.id, children=list(n.children),
                                        reference=n.reference, makes_reference=n.makes_reference))
    return project_reference_shots([str(base)], str(root))


def test_the_written_reference_file_wins(tmp_path):
    target = tmp_path / "docs" / "target.png"
    target.parent.mkdir(parents=True)
    target.write_bytes(_PNG)
    nodes = [_Node(id="make-target", reference="docs/target.png vs ?shot=hero", makes_reference=True)]

    shots = _lookup(nodes, str(tmp_path))

    assert len(shots) == 1
    assert shots[0]["label"] == "target.png"
    assert shots[0]["data_url"] == f"data:image/png;base64,{base64.b64encode(_PNG).decode()}"


def test_a_project_with_no_plan_falls_back_to_nothing(tmp_path):
    assert _lookup([], str(tmp_path)) == []
    assert _lookup(None, str(tmp_path)) == []


def test_a_plan_with_no_reference_field_falls_back_to_nothing(tmp_path):
    nodes = [_Node(id="build", reference="", makes_reference=False)]
    assert _lookup(nodes, str(tmp_path)) == []


def test_a_reference_named_but_not_yet_written_falls_back(tmp_path):
    """The task exists, but its leaf has not run yet (or wrote somewhere else) — the file the plan
    promised is not there, so this must not invent a reference or crash trying to read one."""
    nodes = [_Node(id="make-target", reference="docs/target.png vs pixel-diff", makes_reference=True)]
    assert _lookup(nodes, str(tmp_path)) == []


def test_a_container_nodes_reference_is_not_a_file_it_wrote(tmp_path):
    """Only leaves execute; a phase/container inherits `reference`/`makes_reference` from its children
    (see `blueprint.inherited_promise`) but never writes anything itself."""
    (tmp_path / "target.png").write_bytes(_PNG)
    nodes = [_Node(id="phase", children=["leaf-1"], reference="target.png", makes_reference=True)]
    assert _lookup(nodes, str(tmp_path)) == []


def test_a_path_that_escapes_the_project_directory_is_refused(tmp_path):
    outside = tmp_path.parent / f"outside-{tmp_path.name}.png"
    outside.write_bytes(_PNG)
    nodes = [_Node(id="make-target", reference=f"../{outside.name}", makes_reference=True)]
    assert _lookup(nodes, str(tmp_path)) == []
    outside.unlink()


def test_an_absolute_path_reference_is_refused(tmp_path):
    outside = tmp_path.parent / f"abs-{tmp_path.name}.png"
    outside.write_bytes(_PNG)
    nodes = [_Node(id="make-target", reference=str(outside), makes_reference=True)]
    assert _lookup(nodes, str(tmp_path)) == []
    outside.unlink()


def test_a_non_image_reference_is_refused(tmp_path):
    (tmp_path / "notes.txt").write_text("not an image")
    nodes = [_Node(id="make-target", reference="notes.txt vs read it", makes_reference=True)]
    assert _lookup(nodes, str(tmp_path)) == []


def test_the_most_recently_written_of_several_references_wins(tmp_path):
    old, new = tmp_path / "old.png", tmp_path / "new.png"
    old.write_bytes(_PNG)
    new.write_bytes(_PNG)
    now = 2_000_000
    os.utime(old, (now - 1000, now - 1000))
    os.utime(new, (now, now))
    nodes = [
        _Node(id="a", reference="old.png vs a", makes_reference=True),
        _Node(id="b", reference="new.png vs b", makes_reference=True),
    ]

    shots = _lookup(nodes, str(tmp_path))

    assert len(shots) == 1
    assert shots[0]["label"] == "new.png"


# ---- the real caller: server._gauntlet_round --------------------------------------------------------
# A project's blueprint store may hold more than one tree (more than one planning session), and
# nothing names "the" session whose plan belongs to a project — so the wiring reads every tree under
# the project's own blueprint bases (`<root>/.glyph` and the project's global dir), never a session.

_TIE_VERDICT = json.dumps({"better": "tie", "largest_gap": "", "notes": ""})


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _initiative(pid, part="", branch=""):
    from glyph.knowledge.improve import Proposal
    return Proposal(id=pid, category="initiative", area="", title="t", rationale="r",
                    planned_change="c", tier="subjective",
                    source={"initiative_branch": branch}, est_risk="low",
                    status="improving", part=part)


class _CapturingLLM:
    """Stands in for the critic model: records the messages it was shown instead of judging them, so
    a test can see which images actually reached the critic — the tree's, the captured ones, or
    neither — without caring what verdict comes back."""
    def __init__(self, content):
        self._content = content
        self.seen: list[dict] = []

    async def complete(self, messages, tools, on_token):
        self.seen = messages

        class _Turn:
            pass
        turn = _Turn()
        turn.content = self._content
        return turn


def _image_urls(messages: list[dict]) -> list[str]:
    for m in messages:
        if m.get("role") == "user":
            return [c["image_url"]["url"] for c in m["content"] if c.get("type") == "image_url"]
    return []


async def _wired_project(tmp_path, monkeypatch, root: Path):
    from glyph import server
    from glyph.persistence.db import Database
    pdir = tmp_path / "app" / "p1"
    pdir.mkdir(parents=True)
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(root))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(pdir))
    monkeypatch.setattr(server, "_autopilot_log", lambda *a, **k: None)
    return server, db, str(pdir)


def _write_tree(root: Path, slug: str, node) -> None:
    from glyph.knowledge.blueprint import BlueprintStore
    BlueprintStore(str(root / ".glyph")).write_node(slug, node)


def _make_target_node(reference: str):
    from glyph.knowledge.blueprint import TaskNode
    return TaskNode(id="make-target", title="Make the target", reference=reference, makes_reference=True)


async def test_1_a_captured_reference_wins_over_the_trees_own_file(tmp_path, monkeypatch):
    """Capturing a reference is the person's deliberate act. A file found by walking the task tree
    may not displace it — the spec's wording is "instead of *requiring* a separately captured one",
    which is about a project that HAS none."""
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "target.png").write_bytes(b"TREE-BYTES")
    server, db, pdir = await _wired_project(tmp_path, monkeypatch, root)
    await db.set_gauntlet("p1", enabled=True, reference_value="the reference", max_rounds=3)
    _write_tree(root, "s1", _make_target_node("docs/target.png vs pixel-diff"))
    from glyph.knowledge.improve import ProposalStore
    ProposalStore(pdir).save([_initiative("1")])
    monkeypatch.setattr(server, "_reference_shots",
                        lambda pid: [{"label": "captured", "data_url": f"data:image/png;base64,{_b64(b'CAPTURED-BYTES')}"}])
    llm = _CapturingLLM(_TIE_VERDICT)
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: llm)

    decision = await server._gauntlet_round(
        "p1", "1", [{"label": "ours", "data_url": f"data:image/png;base64,{_b64(b'OURS-BYTES')}"}])

    assert decision["action"] == "accept"
    urls = _image_urls(llm.seen)
    assert any(_b64(b"CAPTURED-BYTES") in u for u in urls), "the person's own capture must be used"
    assert not any(_b64(b"TREE-BYTES") in u for u in urls), (
        "a tree-derived file must never displace a deliberately captured reference")


async def test_1b_the_trees_reference_is_used_when_nothing_was_captured(tmp_path, monkeypatch):
    """The capability itself: a project that captured nothing still gets a bar, off its own plan."""
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "target.png").write_bytes(b"TREE-BYTES")
    server, db, pdir = await _wired_project(tmp_path, monkeypatch, root)
    await db.set_gauntlet("p1", enabled=True, reference_value="", max_rounds=3)
    _write_tree(root, "s1", _make_target_node("docs/target.png vs pixel-diff"))
    from glyph.knowledge.improve import ProposalStore
    ProposalStore(pdir).save([_initiative("1")])
    monkeypatch.setattr(server, "_reference_shots", lambda pid: [])
    llm = _CapturingLLM(_TIE_VERDICT)
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: llm)

    decision = await server._gauntlet_round(
        "p1", "1", [{"label": "ours", "data_url": f"data:image/png;base64,{_b64(b'OURS-BYTES')}"}])

    assert decision["action"] == "accept"
    assert any(_b64(b"TREE-BYTES") in u for u in _image_urls(llm.seen))


async def test_1c_the_log_names_the_reference_that_was_actually_used(tmp_path, monkeypatch):
    """The narration logged `reference_value` — the CAPTURED one — after the substitution had
    already happened, so a person read that their capture had been judged while the critic had in
    fact been shown a file off the plan. Whichever reference is used is the one named, with its
    path."""
    from glyph.knowledge.improve import ProposalStore
    lines: list[str] = []

    async def _round(root, captured, reference_value):
        server, db, pdir = await _wired_project(tmp_path / root, monkeypatch, tmp_path / root / "repo")
        await db.set_gauntlet("p1", enabled=True, reference_value=reference_value, max_rounds=3)
        _write_tree(tmp_path / root / "repo", "s1", _make_target_node("docs/target.png vs x"))
        ProposalStore(pdir).save([_initiative("1")])
        monkeypatch.setattr(server, "_reference_shots", lambda pid: captured)
        monkeypatch.setattr(server, "_autopilot_log",
                            lambda pid, text, **k: lines.append(text))
        monkeypatch.setattr(server, "build_llm", lambda *a, **k: _CapturingLLM(_TIE_VERDICT))
        await server._gauntlet_round(
            "p1", "1", [{"label": "ours", "data_url": f"data:image/png;base64,{_b64(b'OURS-BYTES')}"}])
        await db.close()

    for name in ("captured", "fromtree"):
        (tmp_path / name / "repo" / "docs").mkdir(parents=True)
        (tmp_path / name / "repo" / "docs" / "target.png").write_bytes(b"TREE-BYTES")

    await _round("captured",
                 [{"label": "cap", "data_url": f"data:image/png;base64,{_b64(b'CAPTURED-BYTES')}"}],
                 "Diablo 2")
    assert any("Diablo 2" in l for l in lines), lines

    lines.clear()
    await _round("fromtree", [], "Diablo 2")
    used = [l for l in lines if "comparing against" in l]
    assert used, lines
    assert "Diablo 2" not in used[0], "named the capture while comparing against the plan's file"
    assert str(tmp_path / "fromtree" / "repo" / "docs" / "target.png") in used[0], used[0]


async def test_2_the_newer_of_two_trees_reference_files_wins(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    old, new = root / "old.png", root / "new.png"
    old.write_bytes(b"OLD-BYTES")
    new.write_bytes(b"NEW-BYTES")
    os.utime(old, (1_000_000, 1_000_000))
    os.utime(new, (2_000_000, 2_000_000))
    server, db, pdir = await _wired_project(tmp_path, monkeypatch, root)
    await db.set_gauntlet("p1", enabled=True, reference_value="the reference", max_rounds=3)
    _write_tree(root, "session-a", _make_target_node("old.png vs a"))
    _write_tree(root, "session-b", _make_target_node("new.png vs b"))
    from glyph.knowledge.improve import ProposalStore
    ProposalStore(pdir).save([_initiative("1")])
    monkeypatch.setattr(server, "_reference_shots", lambda pid: [])
    llm = _CapturingLLM(_TIE_VERDICT)
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: llm)

    decision = await server._gauntlet_round(
        "p1", "1", [{"label": "ours", "data_url": f"data:image/png;base64,{_b64(b'OURS-BYTES')}"}])

    assert decision["action"] == "accept"
    urls = _image_urls(llm.seen)
    assert any(_b64(b"NEW-BYTES") in u for u in urls)
    assert not any(_b64(b"OLD-BYTES") in u for u in urls)


async def test_3_a_reference_named_but_not_written_and_nothing_captured_skips_the_round(tmp_path, monkeypatch):
    """No bar at all is a skip, never a judgement against nothing."""
    root = tmp_path / "repo"
    root.mkdir()
    server, db, pdir = await _wired_project(tmp_path, monkeypatch, root)
    await db.set_gauntlet("p1", enabled=True, reference_value="the reference", max_rounds=3)
    _write_tree(root, "s1", _make_target_node("docs/target.png vs pixel-diff"))   # never written
    from glyph.knowledge.improve import ProposalStore
    ProposalStore(pdir).save([_initiative("1")])
    monkeypatch.setattr(server, "_reference_shots", lambda pid: [])
    llm = _CapturingLLM(_TIE_VERDICT)
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: llm)

    decision = await server._gauntlet_round(
        "p1", "1", [{"label": "ours", "data_url": f"data:image/png;base64,{_b64(b'OURS-BYTES')}"}])

    assert decision == {"action": "accept", "reason": "no reference set"}
    assert llm.seen == [], "nothing should have been judged"


async def test_4_no_tree_at_all_behaves_exactly_as_today(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()          # no .glyph/blueprints anywhere under it
    server, db, pdir = await _wired_project(tmp_path, monkeypatch, root)
    await db.set_gauntlet("p1", enabled=True, reference_value="the reference", max_rounds=3)
    from glyph.knowledge.improve import ProposalStore
    ProposalStore(pdir).save([_initiative("1")])
    monkeypatch.setattr(server, "_reference_shots",
                        lambda pid: [{"label": "captured", "data_url": f"data:image/png;base64,{_b64(b'CAPTURED-BYTES')}"}])
    llm = _CapturingLLM(_TIE_VERDICT)
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: llm)

    decision = await server._gauntlet_round(
        "p1", "1", [{"label": "ours", "data_url": f"data:image/png;base64,{_b64(b'OURS-BYTES')}"}])

    assert decision["action"] == "accept"
    urls = _image_urls(llm.seen)
    assert any(_b64(b"CAPTURED-BYTES") in u for u in urls)


async def test_5_a_reference_path_escaping_the_project_root_is_ignored(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"OUTSIDE-BYTES")
    server, db, pdir = await _wired_project(tmp_path, monkeypatch, root)
    await db.set_gauntlet("p1", enabled=True, reference_value="the reference", max_rounds=3)
    _write_tree(root, "s1", _make_target_node("../outside.png vs x"))
    from glyph.knowledge.improve import ProposalStore
    ProposalStore(pdir).save([_initiative("1")])
    monkeypatch.setattr(server, "_reference_shots", lambda pid: [])   # nothing to hide behind
    llm = _CapturingLLM(_TIE_VERDICT)
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: llm)

    decision = await server._gauntlet_round(
        "p1", "1", [{"label": "ours", "data_url": f"data:image/png;base64,{_b64(b'OURS-BYTES')}"}])

    assert decision == {"action": "accept", "reason": "no reference set"}
    assert llm.seen == [], "a path outside the project root must not be read as the bar"
