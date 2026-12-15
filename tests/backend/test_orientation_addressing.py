"""A finished task's answer is cut to 300 characters before the next task sees it — and the cut is
silent and mid-word, so the next task cannot tell there was more. Measured on the real database: 75%
of delegation results are longer than that summary, and the id that reaches the full text is already
stored on the node and thrown away. What the next task does instead is derive it again: 31% of the
re-readable bytes in a session are re-reads of the same file.

Three things together make the summary addressable: the cut says it is a cut, the brief carries the
id, and the tool that fetches the rest is not disabled for the run that would use it. All three are
needed — a pointer to a tool the run does not have is worse than no pointer at all."""
from glyph.knowledge.blueprint import BlueprintStore, TaskNode, truncate_result


def _store(tmp_path):
    return BlueprintStore(str(tmp_path))


def _plan(tmp_path, *, result, delegation_id=None):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="Build the tooltip", parent="root", status="done",
                                result=result, delegation_id=delegation_id))
    s.write_node("s1", TaskNode(id="b", title="Use the tooltip", parent="root", status="in_progress"))
    return s


LONG = "The tooltip scene exposes update_tooltip(data). " * 20      # 940 chars
SHORT = "Scaffolded the app."


# ---- the cut announces itself -------------------------------------------------------------------

def test_a_cut_summary_says_it_was_cut():
    out = truncate_result(LONG, 300)
    assert len(out) <= 300, "the cap is still the cap"
    assert out.endswith("…"), "a silent cut is indistinguishable from a complete short answer"


def test_a_complete_summary_is_left_exactly_as_it_was():
    assert truncate_result(SHORT, 300) == SHORT
    assert truncate_result("", 300) == ""


# ---- the brief carries the id ------------------------------------------------------------------

def test_the_brief_points_at_the_full_answer(tmp_path):
    s = _plan(tmp_path, result=truncate_result(LONG), delegation_id="deadbeef")
    block = s.orientation_block("s1", "b", read_tool="delegation_read")
    assert 'delegation_read(id="deadbeef")' in block
    assert "the rest is stored" in block.lower(), "the pointer must say WHY it is worth calling"


def test_a_complete_answer_gets_no_pointer(tmp_path):
    """Nothing to fetch — offering the call would only invite a wasted round trip."""
    s = _plan(tmp_path, result=truncate_result(SHORT), delegation_id="deadbeef")
    assert "delegation_read" not in s.orientation_block("s1", "b", read_tool="delegation_read")


def test_a_cut_answer_with_no_delegation_gets_no_pointer(tmp_path):
    """Older trees have no delegation link. There is no id to hand over, so say nothing."""
    s = _plan(tmp_path, result=truncate_result(LONG), delegation_id=None)
    assert "delegation_read" not in s.orientation_block("s1", "b", read_tool="delegation_read")


def test_no_pointer_when_the_tool_is_not_in_the_run(tmp_path):
    """The trap this repeats otherwise: `recall` is advertised on every truncated tool result while
    being a per-project toggleable builtin, so a run with it disabled is told to call a tool that is
    not there — a guaranteed failed call exactly when context is short."""
    s = _plan(tmp_path, result=truncate_result(LONG), delegation_id="deadbeef")
    assert "delegation_read" not in s.orientation_block("s1", "b", read_tool=None)


def test_the_pointer_is_off_unless_a_caller_asks_for_it(tmp_path):
    s = _plan(tmp_path, result=truncate_result(LONG), delegation_id="deadbeef")
    assert "delegation_read" not in s.orientation_block("s1", "b")


# ---- the tool is actually available to a plan leaf ---------------------------------------------

def test_a_plan_leaf_may_read_an_earlier_result_but_still_may_not_nest():
    """The one deliberate difference between a plan leaf and any other sub-run. Reading a sibling's
    stored answer is the whole point; spawning a sub-sub-agent is a separate decision that has not
    been taken."""
    from glyph.agent.engine import PLAN_LEAF_DISABLED, SUB_AGENT_DISABLED

    assert "delegation_read" in SUB_AGENT_DISABLED
    assert "delegation_read" not in PLAN_LEAF_DISABLED
    assert "delegate" in PLAN_LEAF_DISABLED, "nesting stays off"
    # nothing else may drift apart between the two
    assert SUB_AGENT_DISABLED - PLAN_LEAF_DISABLED == {"delegation_read"}
    assert PLAN_LEAF_DISABLED - SUB_AGENT_DISABLED == set()


def test_the_tool_names_the_place_a_plan_leaf_actually_gets_an_id_from():
    """The description is the only thing connecting the brief's id to the call. It used to name
    `delegate` as the source — a tool a plan leaf does not have and an id it never sees that way —
    so a leaf reading `delegation_read(id=...)` in its brief had nothing telling it these are the
    same id. Prose, but load-bearing prose: it is the model's whole path from pointer to call."""
    from glyph.builtin.tools import DelegationReadTool

    d = DelegationReadTool.description.lower()
    assert "delegate" in d, "the original source still has to be named"
    assert "brief" in d, "so does the orientation brief a plan leaf reads its id from"


# ── what an adversarial review found in the first cut of this feature ────────────────────────────

def test_a_finished_task_records_its_answer_even_in_a_repo_glyph_does_not_own(tmp_path):
    """The critical one. `node.result` had exactly ONE writer, and it sat below
    `if not _baseline.get("owned") ... : return` — the guard that stops Glyph committing to a
    repository it did not create. So on glyph itself, on acme, on every adopted GitHub repo,
    no task ever recorded an answer and the orientation brief was bare titles. Committing is what
    ownership gates. Remembering what a task produced is not: the next task needs it either way.

    The function therefore takes no ownership argument at all — the guarantee is structural."""
    from glyph.agent.engine import record_leaf_result
    import inspect

    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="a", title="Map the scanner", status="done"))

    record_leaf_result(s, "s1", s.get_node("s1", "a"), LONG)

    stored = s.get_node("s1", "a")
    assert stored.result, "the answer has to survive the run"
    assert stored.result_chars == len(" ".join(LONG.split())), "and so does how much was cut away"
    assert "owned" not in inspect.signature(record_leaf_result).parameters


def test_recording_the_answer_does_not_revert_what_the_run_wrote(tmp_path):
    """The node object was read BEFORE the leaf ran. Writing it back whole after the run silently
    reverts everything the leaf changed about its own record — this project has already shipped that
    bug once, as a container marked done over todo children."""
    from glyph.agent.engine import record_leaf_result

    s = _store(tmp_path)
    stale = TaskNode(id="a", title="Split me", status="in_progress")
    s.write_node("s1", stale)
    # the run itself decomposed the node while it was working
    s.write_node("s1", TaskNode(id="a", title="Split me", status="in_progress",
                                children=["a1", "a2"], auto_decomposed=True))

    record_leaf_result(s, "s1", stale, LONG)

    fresh = s.get_node("s1", "a")
    assert fresh.children == ["a1", "a2"], "the run's own children must survive"
    assert fresh.auto_decomposed is True
    assert fresh.result, "and the answer is still recorded"


def test_a_complete_answer_that_ends_in_an_ellipsis_is_not_called_cut(tmp_path):
    """Sniffing the last character cannot tell this change's marker from a model that ended its own
    sentence with "…". The brief would then state something false and spend a tool call proving it.
    The length is recorded, so the question is answered instead of guessed."""
    ends_in_ellipsis = "Done. The rest is listed in TODO.md…"
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="Tidy up", parent="root", status="done",
                                result=ends_in_ellipsis, result_chars=len(ends_in_ellipsis),
                                delegation_id="deadbeef"))
    s.write_node("s1", TaskNode(id="b", title="Next", parent="root", status="in_progress"))

    assert "delegation_read" not in s.orientation_block("s1", "b", read_tool="delegation_read")


def test_a_tree_written_before_this_change_still_earns_its_pointer(tmp_path):
    """Every node already on disk holds a silent 300-char cut and no recorded length — including the
    real one this feature was measured on. Resuming such a plan is exactly when the brief matters,
    so an unmarked result sitting exactly at the cap is read as the cut it almost certainly is."""
    legacy = " ".join(LONG.split())[:300]           # what the old code stored: no marker, no length
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="Old task", parent="root", status="done",
                                result=legacy, delegation_id="deadbeef"))   # result_chars unset
    s.write_node("s1", TaskNode(id="b", title="Next", parent="root", status="in_progress"))

    assert 'delegation_read(id="deadbeef")' in s.orientation_block("s1", "b", read_tool="delegation_read")


def test_the_pointer_says_how_much_is_behind_it(tmp_path):
    """"There is more" is a weaker offer than "there are 5,856 characters and you have seen 300".
    The recorded length makes the second one possible."""
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="Build it", parent="root", status="done",
                                result=truncate_result(LONG), result_chars=940,
                                delegation_id="deadbeef"))
    s.write_node("s1", TaskNode(id="b", title="Next", parent="root", status="in_progress"))

    assert "940" in s.orientation_block("s1", "b", read_tool="delegation_read")


def test_result_chars_round_trips_through_the_node_file(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="a", title="t", result="abc", result_chars=1234))
    assert s.get_node("s1", "a").result_chars == 1234
    # a file written before the field existed reads back as 0, not a crash
    s.write_node("s1", TaskNode(id="b", title="t", result="abc"))
    assert s.get_node("s1", "b").result_chars == 0
