"""A task file a sub-agent overwrote does not take the whole plan down with it.

The last task of a real plan finished its work and then wrote its report over its own task file —
`files write .glyph/blueprints/<session>/10-boot-verify.md`, 2,932 characters of markdown and no
frontmatter. The next thing the executor did was read that node back to record the delegation: the
file parsed to a task with no id, writing it raised "node id must not be empty", and the run ended in
`error`. Every later Run plan would read the same file.

The files tool now refuses that write. This is the other half: a task whose header is gone is
recovered from the manifest — which knows its id, title, status, parent and children — and the next
write puts the header back.
"""
from glyph.agent.plan_executor import execute_plan
from glyph.knowledge.blueprint import BlueprintStore, TaskNode

REPORT = "# Task 10 — Milestone 1 integration smoke test — DONE & VERIFIED\n\nAll green.\n"


def _tree(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="m1", title="Milestone 1", children=["09-menu", "10-boot"]))
    s.write_node("s1", TaskNode(id="09-menu", title="Menu shell", parent="m1", status="done"))
    s.write_node("s1", TaskNode(id="10-boot", title="Integration smoke test", parent="m1",
                                acceptance="boots", checks=[{"type": "command", "command": "true"}]))
    s.set_status("s1", "10-boot", "in_progress")
    return s


def _overwrite(s, node_id, text=REPORT):
    (s._dir("s1") / f"{node_id}.md").write_text(text, encoding="utf-8")


def test_the_task_keeps_its_place_in_the_tree(tmp_path):
    s = _tree(tmp_path)
    _overwrite(s, "10-boot")
    n = s.get_node("s1", "10-boot")
    assert n is not None and n.id == "10-boot"
    assert (n.title, n.status, n.parent) == ("Integration smoke test", "in_progress", "m1")
    assert "10-boot" in [x.id for x in s.list_nodes("s1")]
    assert "" not in [x.id for x in s.list_nodes("s1")], "no nameless task appears in the tree"


def test_the_next_write_puts_the_header_back(tmp_path):
    s = _tree(tmp_path)
    _overwrite(s, "10-boot")
    n = s.get_node("s1", "10-boot")
    n.delegation_id = "d1"
    s.write_node("s1", n)
    text = (s._dir("s1") / "10-boot.md").read_text()
    assert text.startswith("---\nid: 10-boot\n")
    assert s.get_node("s1", "10-boot").delegation_id == "d1"


def test_a_stray_markdown_file_is_not_a_task(tmp_path):
    s = _tree(tmp_path)
    _overwrite(s, "notes", "some notes somebody left here\n")
    assert "notes" not in [x.id for x in s.list_nodes("s1")]
    assert s.get_node("s1", "notes") is None


async def test_the_plan_run_that_ended_in_error_now_finishes(tmp_path):
    s = _tree(tmp_path)
    s.set_status("s1", "10-boot", "todo")

    async def run_leaf(node, feedback=""):
        _overwrite(s, node.id)                    # what the sub-agent did, as its last act
        return ("del-10", "done and verified")

    async def verify_leaf(node, result):
        return True, ""

    async def on_blocked(node, fb):
        return "skip"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None)
    assert res["complete"] is True
    n = s.get_node("s1", "10-boot")
    assert n.status == "done" and n.delegation_id == "del-10"
