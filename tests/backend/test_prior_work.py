"""A synthesis sub-task must be given the findings it is asked to synthesise.

The real failure: a session ran five sub-tasks over four repositories; the fifth was dispatched
with "COLLECT THE FINDINGS IN ONE REPORT" and no findings attached. It started blank and wrote a
report that filed one repo's dependencies under another's heading."""
from glyph.agent.prior_work import MAX_CHARS, block_budget, prior_work_block


def _row(id, task, result, status="done"):
    return {"id": id, "task": task, "result": result, "status": status}


def test_nothing_ran_yet_produces_no_block():
    """An empty heading reads as "the earlier tasks found nothing", which is a different claim."""
    assert prior_work_block([]) == ""
    assert prior_work_block([_row("a", "t", "", status="running")]) == ""


def test_it_carries_the_findings_forward():
    rows = [
        _row("1", "1. Map the admin backend", "Laravel ^8.0 in composer.json line 18."),
        _row("2", "2. Map the admin frontend", "mobx and mobx-react are dependencies."),
        _row("3", "3. Collect the findings", "", status="running"),
    ]
    block = prior_work_block(rows, current_id="3")
    assert "Laravel ^8.0 in composer.json line 18." in block
    assert "mobx and mobx-react are dependencies." in block
    assert "Map the admin backend" in block


def test_the_task_itself_is_never_quoted_back_at_it():
    rows = [_row("1", "Map it", "found things"), _row("2", "Collect", "partial")]
    assert "partial" not in prior_work_block(rows, current_id="2")


def test_unfinished_and_empty_siblings_are_left_out():
    rows = [
        _row("1", "Ran and failed", "boom", status="error"),
        _row("2", "Still going", "", status="running"),
        _row("3", "Finished", "the real finding"),
    ]
    block = prior_work_block(rows, current_id="x")
    assert "the real finding" in block
    assert "boom" not in block


def test_it_says_the_findings_are_not_evidence():
    """The block hands over conclusions, not proof. Restating a version number from it without
    reopening the file is how the wrong repo's dependencies got copied across."""
    block = prior_work_block([_row("1", "Map", "Next.js 14.1.0")], current_id="2")
    assert "confirm" in block.lower()


def test_only_the_most_recent_siblings_survive_the_cap():
    rows = [_row(str(i), f"Task {i}", f"finding {i}") for i in range(1, 12)]
    block = prior_work_block(rows, current_id="12", max_items=3)
    assert "finding 11" in block and "finding 10" in block and "finding 9" in block
    assert "finding 8" not in block


def test_the_block_stays_inside_its_budget():
    rows = [_row(str(i), f"Task {i}", "x" * 50_000) for i in range(1, 7)]
    block = prior_work_block(rows, current_id="9", max_chars=3000)
    # The header is fixed prose; what is bounded is the material carried in.
    assert sum(len(p) for p in block.split("### Earlier sub-task:")[1:]) <= 3300


def test_the_oldest_is_the_one_dropped_when_the_budget_runs_out():
    rows = [_row("1", "Oldest", "A" * 900), _row("2", "Newest", "B" * 900)]
    block = prior_work_block(rows, current_id="3", max_chars=1000)
    assert "B" * 500 in block
    assert "A" * 500 not in block


def test_entries_read_oldest_first():
    rows = [_row("1", "First", "alpha"), _row("2", "Second", "beta")]
    block = prior_work_block(rows, current_id="3")
    assert block.index("alpha") < block.index("beta")


def test_the_budget_is_a_share_of_the_window_not_a_constant():
    """6,000 characters is a footnote in a 262k window and a third of an 8k one."""
    assert block_budget(262144) == MAX_CHARS
    assert block_budget(8192) < MAX_CHARS
    assert block_budget(0) == MAX_CHARS      # unknown window: the plain ceiling
