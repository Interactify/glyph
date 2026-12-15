"""The answer prompt's "## Recently" block was really "alphabetically last".

`list_nodes` returns nodes in sorted-filename order, so slicing the finished ones [-12:] gives the
twelve whose ids sort highest — not the twelve that just happened. A task that blocked an hour ago
is invisible under a header the model is told is what happened recently, and tasks finished
overnight are reported as recent. The person asking "what have you been doing?" is then answered
from a list that is not an answer to that question.
"""
from glyph.knowledge.blueprint import BlueprintStore, TaskNode


def _store(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["02b", "31a", "40c"]))
    for i in ("02b", "31a", "40c"):
        s.write_node("s1", TaskNode(id=i, title=f"Task {i}", parent="root"))
    return s


def test_the_order_is_when_it_happened_not_what_it_is_called(tmp_path):
    s = _store(tmp_path)
    s.set_status("s1", "31a", "done")
    s.set_status("s1", "40c", "done")
    s.set_status("s1", "02b", "blocked")      # the most recent thing that happened

    order = [n.id for n in s.list_nodes_by_change("s1") if n.status in ("done", "blocked")]
    assert order[-1] == "02b", f"the newest change must be last, got {order}"


def test_it_still_returns_every_node(tmp_path):
    s = _store(tmp_path)
    s.set_status("s1", "31a", "done")
    assert {n.id for n in s.list_nodes_by_change("s1")} == {n.id for n in s.list_nodes("s1")}
