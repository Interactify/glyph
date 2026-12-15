"""The RTS tree from session 0bd3dd10 had 12 flat tasks and passed review. With its requirements in
a ledger, the same tree must fail — naming the person's own words."""
from glyph.knowledge.blueprint import TaskNode
from glyph.knowledge.plan_review import plan_review, render_problems, plan_summary
from glyph.knowledge.requirements import Ledger, Requirement, Area


def _ledger():
    return Ledger(confirmed=True, areas=[Area(id="codex", name="Codex", status="settled"),
                                         Area(id="grafik", name="Grafik", status="settled")],
                  requirements=[
                      Requirement(id="R1", area="codex", text="Codex plays sounds", kind="feature",
                                  source="message", quote="Man skal kunne høre lyde der er tilknyttet dem"),
                      Requirement(id="R2", area="grafik", text="AAA look", kind="quality",
                                  source="message", quote="Det skal være i bedste AAA stil"),
                      Requirement(id="R3", area="codex", text="Runs on the NVIDIA box", kind="constraint",
                                  source="interview"),
                      Requirement(id="R4", area="codex", text="dropped", kind="feature",
                                  source="interview", status="dropped")])


def _rts_flat_tree():
    ids = ["01-architecture", "02-setup", "03-manifest", "04-engine-camera", "05-selection",
           "06-economy", "07-combat", "08-review", "09-worldmap", "10-codex-app", "11-genserver",
           "12-trellis"]
    return [TaskNode(id=i, title=i, acceptance="a") for i in ids]


def test_the_rts_tree_fails_and_quotes_the_person():
    rv = plan_review(_rts_flat_tree(), ledger=_ledger())
    codes = [p.code for p in rv.errors]
    assert not rv.ok
    assert "requirement-uncovered" in codes and "quality-no-reference" in codes
    assert codes.count("phase-single-leaf") == 12
    text = render_problems(rv)
    assert "Man skal kunne høre lyde der er tilknyttet dem" in text
    assert "R3" not in text and "R4" not in text          # constraints and dropped need no task


def _good_tree():
    return [
        TaskNode(id="01-codex", title="Codex", children=["01a-sounds"]),
        TaskNode(id="01a-sounds", title="Play sounds", parent="01-codex", covers=["R1"], acceptance="a"),
        TaskNode(id="02-look", title="Look", children=["02a-target", "02b-terrain"]),
        TaskNode(id="02a-target", title="Target image", parent="02-look", covers=["R2"],
                 makes_reference=True, acceptance="a"),
        TaskNode(id="02b-terrain", title="Terrain", parent="02-look", covers=["R2"],
                 reference="docs/target.png vs ?shot=tactical", acceptance="a"),
    ]


def test_a_covering_tree_passes_and_summarises():
    rv = plan_review(_good_tree(), ledger=_ledger())
    assert rv.ok, render_problems(rv)
    s = plan_summary(_good_tree(), _ledger())
    assert "2 of 2" in s and "02a-target" in s


def test_done_node_coverage_counts():
    led = _ledger()
    led.requirements[0].covered_by_done = ["07-combat"]
    tree = [t for t in _good_tree() if t.id != "01a-sounds"]
    tree[0].children = []
    tree = [n for n in tree if n.id != "01-codex"]
    rv = plan_review(tree, ledger=led)
    assert "requirement-uncovered" not in [p.code for p in rv.errors]


def test_unknown_requirement_and_uncovering_leaf():
    tree = _good_tree() + [TaskNode(id="02c-x", title="x", parent="02-look", covers=["R99"]),
                           TaskNode(id="02d-setup", title="setup", parent="02-look")]
    tree[2].children += ["02c-x", "02d-setup"]
    rv = plan_review(tree, ledger=_ledger())
    assert "unknown-requirement" in [p.code for p in rv.errors]
    assert "task-covers-nothing" in [p.code for p in rv.warnings]


def test_without_a_ledger_nothing_new_fires():
    rv = plan_review(_rts_flat_tree())
    assert rv.ok


# ---------------------------------------------------------------------------
# `covers` on a CONTAINER used to satisfy the coverage rules: two phase nodes
# carrying every requirement (and makes_reference/reference) passed review over
# four empty leaves. Only a leaf can deliver anything.
# ---------------------------------------------------------------------------

def _containers_claim_everything():
    return [
        TaskNode(id="01-codex", title="Codex", children=["01a", "01b"], covers=["R1"]),
        TaskNode(id="01a", title="a", parent="01-codex", acceptance="a"),
        TaskNode(id="01b", title="b", parent="01-codex", acceptance="a"),
        TaskNode(id="02-look", title="Look", children=["02a", "02b"], covers=["R2"],
                 makes_reference=True, reference="docs/target.png vs ?shot=tactical"),
        TaskNode(id="02a", title="c", parent="02-look", acceptance="a"),
        TaskNode(id="02b", title="d", parent="02-look", acceptance="a"),
    ]


def test_a_container_carrying_covers_does_not_cover_anything():
    rv = plan_review(_containers_claim_everything(), ledger=_ledger())
    codes = [p.code for p in rv.errors]
    assert not rv.ok
    assert "requirement-uncovered" in codes            # R1 is claimed by a container only
    assert "quality-no-reference" in codes             # so are makes_reference and reference


def test_a_container_reference_does_not_satisfy_the_quality_halves():
    # the feature half is delivered by a real leaf; only the quality reference sits on containers
    tree = _containers_claim_everything()
    tree[1].covers = ["R1"]
    tree[0].covers = []
    rv = plan_review(tree, ledger=_ledger())
    codes = [p.code for p in rv.errors]
    assert "requirement-uncovered" not in codes
    assert "quality-no-reference" in codes


def test_the_summary_counts_only_what_leaves_cover():
    s = plan_summary(_containers_claim_everything(), _ledger())
    assert "0 of 2" in s
    assert "02-look" not in s                          # a container is not a reference task


# ---------------------------------------------------------------------------
# A split must not uncover a requirement. Driven through the REAL store split
# (BlueprintStore.decompose), which is what auto-decompose and task_decompose
# both go through, not a re-implementation of it.
# ---------------------------------------------------------------------------

def _split_for_real(tmp_path, tree, parent_id, kids):
    from glyph.knowledge.blueprint import BlueprintStore
    bp = BlueprintStore(str(tmp_path))
    for n in tree:
        bp.write_node("s1", n)
    bp.decompose("s1", parent_id, kids)
    return bp.list_nodes("s1")


def test_splitting_a_covering_leaf_keeps_the_plan_ok(tmp_path):
    nodes = _split_for_real(tmp_path, _good_tree(), "01a-sounds",
                            [TaskNode(id="01a-1", title="one", acceptance="a"),
                             TaskNode(id="01a-2", title="two", acceptance="a")])
    rv = plan_review(nodes, ledger=_ledger())
    assert rv.ok, render_problems(rv)
    kids = [n for n in nodes if n.parent == "01a-sounds"]
    assert len(kids) == 2 and all(k.covers == ["R1"] for k in kids)


def test_splitting_the_reference_maker_keeps_the_quality_rule_quiet(tmp_path):
    nodes = _split_for_real(tmp_path, _good_tree(), "02a-target",
                            [TaskNode(id="02a-1", title="one", acceptance="a"),
                             TaskNode(id="02a-2", title="two", acceptance="a")])
    rv = plan_review(nodes, ledger=_ledger())
    assert "quality-no-reference" not in [p.code for p in rv.errors], render_problems(rv)
    assert any(n.makes_reference and not n.children for n in nodes if n.parent == "02a-target")


async def test_writing_a_subtask_under_a_covering_leaf_keeps_the_plan_ok(tmp_path):
    """The `task_write(parent=...)` door into the same defect, through the real tool."""
    from glyph.builtin.tools import TaskWriteTool, TaskWriteArgs
    from glyph.knowledge.blueprint import BlueprintStore

    class _DB:
        async def get_session(self, sid):
            return {"id": sid, "working_dir": ""}

    bp = BlueprintStore(str(tmp_path))
    for n in _good_tree():
        bp.write_node("s1", n)
    t = TaskWriteTool()
    t.db, t.session_id, t.fallback_dir = _DB(), "s1", str(tmp_path)
    for kid in ("01a-1", "01a-2"):
        assert (await t.run(TaskWriteArgs(id=kid, title=kid, parent="01a-sounds",
                                          acceptance="a")))["ok"]
    nodes = bp.list_nodes("s1")
    rv = plan_review(nodes, ledger=_ledger())
    assert rv.ok, render_problems(rv)
    assert all(n.covers == ["R1"] for n in nodes if n.parent == "01a-sounds")


def test_a_cancelled_task_is_not_part_of_the_plan_it_was_taken_out_of():
    # a cancelled top-level leaf is not a one-task phase, and what it covered is not covered
    tree = _good_tree() + [TaskNode(id="00-check", title="Check the plan", acceptance="a",
                                    status="cancelled")]
    rv = plan_review(tree, ledger=_ledger())
    assert rv.ok, render_problems(rv)

    tree = _good_tree()
    tree[1] = TaskNode(id="01a-sounds", title="Play sounds", parent="01-codex", covers=["R1"],
                       acceptance="a", status="cancelled")
    rv = plan_review(tree, ledger=_ledger())
    assert "requirement-uncovered" in [p.code for p in rv.errors]
