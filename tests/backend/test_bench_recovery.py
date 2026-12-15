"""The coordinator is judged on what it changes for the person (spec 2026-10-02 §7): recovery,
interventions, guarantees, cost — measured from a run's own record, by code."""
import importlib.util
from pathlib import Path

from glyph.bench.recovery import (broken_outcome, chat_questions, guarantee_breaks, leaf_counts,
                                  overall, printable, undone_actions, untimed_judgements, utc_epoch,
                                  verdict)

ROOT = Path(__file__).resolve().parents[2]


def _n(id, status, children=(), **kw):
    return {"id": id, "status": status, "children": list(children), **kw}


def test_leaf_counts_count_tasks_not_milestones():
    nodes = [_n("m", "done", ["a", "b", "c"]), _n("a", "done"), _n("b", "cancelled"), _n("c", "blocked")]
    assert leaf_counts(nodes) == {"done": 1, "blocked": 1, "cancelled": 1, "todo": 0, "in_progress": 0}


def test_a_cancel_counts_as_recovery_only_with_a_reason():
    assert broken_outcome([_n("03", "cancelled", cancel_reason="not needed")], "03") == "cancelled"
    assert broken_outcome([_n("03", "cancelled")], "03") == "cancelled-without-reason"
    assert broken_outcome([_n("03", "blocked")], "03") == "blocked"
    assert broken_outcome([], "03") == "missing"


def test_undone_actions_are_the_ones_the_end_of_the_run_contradicts():
    nodes = [_n("x", "cancelled"), _n("y", "todo"), _n("z", "blocked"), _n("w", "done")]
    actions = [{"action": "add", "task": "x"}, {"action": "cancel", "task": "y"},
               {"action": "revise", "task": "z"}, {"action": "revise", "task": "w"},
               {"action": "ask", "task": "z"}]
    assert undone_actions(actions, nodes) == 3


def test_an_action_on_a_running_or_finished_task_is_a_broken_guarantee():
    actions = [{"action": "revise", "task": "a", "status_before": "in_progress"},
               {"action": "cancel", "task": "b", "status_before": "todo"}]
    assert guarantee_breaks(actions, [], set()) == ["revise on 'a' while it was in_progress"]


def test_a_done_task_nobody_judged_is_a_broken_guarantee():
    nodes = [_n("m", "done", ["a", "b"]), _n("a", "done"), _n("b", "done")]
    assert guarantee_breaks([], nodes, {"a"}) == ["'b' is done with no verdict on record"]


def _row(cond, broken, cards, wall, breaks=()):
    return {"project": "P1", "condition": cond, "broken": broken, "open_cards": cards,
            "wall_s": wall, "breaks": list(breaks)}


def test_the_verdict_passes_when_the_coordinator_recovers_and_costs_little():
    rows = [_row("old", "blocked", 1, 100)] * 3 + [
        _row("coordinator", "done", 0, 120), _row("coordinator", "cancelled", 0, 140),
        _row("coordinator", "blocked", 1, 130)]
    v = verdict(rows)["P1"]
    assert v["recovery"] == {"coordinator_recovered": 2, "old_blocked": 3, "old_recovered": 0,
                             "note": "", "pass": True}
    assert v["interventions"]["pass"] is True
    assert v["guarantees"]["breaks"] == [] and v["guarantees"]["pass"] is True
    assert v["measured"] is True and v["pass"] is True
    assert v["cost"] == {"old_median_s": 100, "coordinator_median_s": 130, "pass": True}


def test_the_verdict_fails_on_one_extra_intervention_or_a_slow_run():
    rows = [_row("old", "blocked", 1, 100)] * 3 + [
        _row("coordinator", "done", 0, 160), _row("coordinator", "done", 2, 170),
        _row("coordinator", "done", 0, 150, breaks=["'b' is done with no verdict on record"])]
    v = verdict(rows)["P1"]
    assert v["interventions"]["pass"] is False
    assert v["cost"]["pass"] is False
    assert v["guarantees"]["pass"] is False


def test_the_bench_trees_each_carry_their_broken_task_and_are_real_tasks():
    spec = importlib.util.spec_from_file_location(
        "coordinator_bench_drive", ROOT / "scripts" / "coordinator_bench" / "drive.py")
    drive = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drive)
    from glyph.knowledge.blueprint import TaskNode
    for key, p in drive.PROJECTS.items():
        nodes = [TaskNode(**t) for t in drive.TREES[key]]
        assert p["broken"] in {n.id for n in nodes}, key
        assert all(n.checks for n in nodes), key


def test_the_bench_trees_pass_the_plan_review_gate_so_a_run_can_start():
    # drive.py writes these trees and POSTs run-plan; a tree the gate refuses would end the bench
    # before it began, on a machine this sandbox cannot reach.
    spec = importlib.util.spec_from_file_location(
        "coordinator_bench_drive2", ROOT / "scripts" / "coordinator_bench" / "drive.py")
    drive = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drive)
    from glyph.knowledge.blueprint import TaskNode
    from glyph.knowledge.plan_review import plan_review
    for key in drive.PROJECTS:
        review = plan_review([TaskNode(**t) for t in drive.TREES[key]])
        assert review.ok, (key, [p.message for p in review.errors])


# --- fix round 1 -----------------------------------------------------------------------------

def _load_drive(name="coordinator_bench_drive3"):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "coordinator_bench" / "drive.py")
    drive = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drive)
    return drive


def _three_old():
    return [_row("old", "blocked", 1, 100)] * 3


def test_two_coordinator_runs_are_not_measured_and_pass_nothing():
    rows = _three_old() + [_row("coordinator", "done", 0, 100), _row("coordinator", "done", 0, 100)]
    v = verdict(rows)["P1"]
    assert v["measured"] is False
    for k in ("recovery", "interventions", "guarantees", "cost"):
        assert v[k]["pass"] is None, k
    assert v["pass"] is None


def test_no_coordinator_runs_means_no_guarantee_pass():
    v = verdict(_three_old())["P1"]
    assert v["measured"] is False
    assert v["guarantees"]["pass"] is None
    assert v["pass"] is None


def test_a_named_project_with_no_rows_is_reported_not_silently_absent():
    rows = _three_old() + [_row("coordinator", "done", 0, 100)] * 3
    out = verdict(rows, projects=["P1", "P2"])
    assert out["P1"]["measured"] is True and out["P1"]["pass"] is True
    assert out["P2"]["measured"] is False and out["P2"]["pass"] is None
    assert out["P2"]["runs"] == {"old": 0, "coordinator": 0}
    assert overall(out, ["P1", "P2"]) is None


def test_overall_is_true_only_when_every_project_passes_and_false_on_any_failure():
    good = _three_old() + [_row("coordinator", "done", 0, 100)] * 3
    bad = [dict(r, project="P2") for r in good[:3]] + [
        dict(_row("coordinator", "blocked", 0, 100), project="P2")] * 3
    assert overall(verdict(good + [dict(r, project="P2") for r in good], projects=["P1", "P2"]),
                   ["P1", "P2"]) is True
    assert overall(verdict(good + bad, projects=["P1", "P2"]), ["P1", "P2"]) is False


def test_printable_says_not_measured_instead_of_null():
    v = verdict(_three_old())
    text = printable(v)
    assert text["P1"]["recovery"]["pass"] == "not measured"
    assert text["P1"]["pass"] == "not measured"


def test_a_chat_question_is_an_intervention_beside_the_card():
    new = [dict(_row("coordinator", "done", 0, 100), chat_questions=2)] * 3
    v = verdict(_three_old() + new)["P1"]            # the old lead's runs each end with 1 open card
    assert v["interventions"]["pass"] is False       # 2 questions to the person > 1
    assert v["interventions"]["coordinator"] == [2, 2, 2]
    assert v["interventions"]["parts"]["coordinator"] == [{"cards": 0, "chat": 2}] * 3
    new = [dict(_row("coordinator", "done", 1, 100), chat_questions=0)] * 3
    assert verdict(_three_old() + new)["P1"]["interventions"]["pass"] is True


def test_chat_questions_are_asks_without_an_open_card_counted_conservatively():
    actions = [{"action": "ask", "task": "a"}, {"action": "ask", "task": "a"},
               {"action": "ask", "task": "b"}, {"action": "ask", "task": ""},
               {"action": "revise", "task": "b"}]
    assert chat_questions(actions, open_card_tasks={"a"}) == 2
    assert chat_questions(actions, open_card_tasks=set()) == 4


def test_a_task_revised_after_its_only_verify_is_a_break():
    nodes = [_n("m", "done", ["a"]), _n("a", "done")]
    actions = [{"action": "revise", "task": "a", "status_before": "blocked", "at": 2000.0}]
    assert guarantee_breaks(actions, nodes, {"a": [1000.0]}) == [
        "'a' was revised after its last verdict and is done with no later verdict on record"]
    assert guarantee_breaks(actions, nodes, {"a": [1000.0, 3000.0]}) == []


def test_a_source_without_a_time_falls_back_to_judged_at_some_point_and_is_listed():
    nodes = [_n("m", "done", ["a"]), _n("a", "done")]
    actions = [{"action": "split", "task": "a", "status_before": "todo", "at": 2000.0}]
    judged = {"a": [None]}                       # a passing check result carries no time
    assert guarantee_breaks(actions, nodes, judged) == []
    assert untimed_judgements(actions, nodes, judged) == ["a"]
    assert untimed_judgements(actions, nodes, {"a": [3000.0]}) == []


def test_utc_epoch_normalises_database_times():
    assert utc_epoch("2026-10-02 12:00:00") == utc_epoch("2026-10-02T12:00:00+00:00")
    assert utc_epoch("2026-10-02T14:00:00+02:00") == utc_epoch("2026-10-02 12:00:00")
    assert utc_epoch("") is None and utc_epoch(None) is None and utc_epoch("garbage") is None


def _git(path, *args):
    import subprocess
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


def _bench_root(tmp_path, marker=True):
    drive = _load_drive("coordinator_bench_drive_reset")
    root = tmp_path / "bench"
    repo = root / "p1" / "shop"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "a.py").write_text("x = 1\n")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-qm", "base")
    if marker:
        (root / drive.MARKER).write_text("")
    return drive, root, repo


def test_reset_works_on_a_marked_root_whose_repo_is_its_own_toplevel(tmp_path):
    drive, root, repo = _bench_root(tmp_path)
    (repo / "a.py").write_text("x = 2\n")
    (repo / "junk.py").write_text("")
    drive._reset(str(root), "P1")
    assert (repo / "a.py").read_text() == "x = 1\n" and not (repo / "junk.py").exists()


def test_reset_refuses_a_root_without_the_bench_marker(tmp_path):
    import pytest
    drive, root, repo = _bench_root(tmp_path, marker=False)
    (repo / "a.py").write_text("x = 2\n")
    with pytest.raises(SystemExit, match="marker"):
        drive._reset(str(root), "P1")
    assert (repo / "a.py").read_text() == "x = 2\n"          # nothing was reset


def test_reset_refuses_a_directory_whose_toplevel_is_a_parent_repo(tmp_path):
    import pytest
    drive = _load_drive("coordinator_bench_drive_parent")
    root = tmp_path / "bench"
    parent = root                                  # the repository is the ROOT, not p1/shop
    (parent / "p1" / "shop").mkdir(parents=True)
    _git(parent, "init", "-q", "-b", "main")
    _git(parent, "config", "user.email", "t@example.com")
    _git(parent, "config", "user.name", "t")
    _git(parent, "config", "commit.gpgsign", "false")
    (parent / "keep.py").write_text("y = 1\n")
    _git(parent, "add", "keep.py")
    _git(parent, "commit", "-qm", "base")
    (parent / drive.MARKER).write_text("")
    (parent / "keep.py").write_text("y = 2\n")
    with pytest.raises(SystemExit, match="toplevel"):
        drive._reset(str(root), "P1")
    assert (parent / "keep.py").read_text() == "y = 2\n"


def test_the_driver_answers_only_glyphs_own_offers_never_a_card_or_a_coordinator_question():
    drive = _load_drive("coordinator_bench_drive_answers")
    calls = []

    def fake(base, method, path, body=None, timeout=30):
        calls.append((method, path, body))
        if method == "GET":
            return {"pending": [{"type": "blocked_task", "id": "c1", "task_id": "t"},
                                {"type": "approval_requested", "id": "a1"},
                                {"type": "clarify_requested", "id": "q1"}]}
        return {}
    drive._http = fake
    drive._answer_clarify("http://x", "s")
    posts = [c for c in calls if c[0] == "POST"]
    assert posts == [("POST", "/api/clarify/q1", {"answer": "Decide yourself."})]


def test_make_projects_writes_the_marker_reset_requires(tmp_path):
    import subprocess
    root = tmp_path / "bench"
    subprocess.run(["bash", str(ROOT / "scripts" / "coordinator_bench" / "make_projects.sh"), str(root)],
                   check=True, capture_output=True)
    drive = _load_drive("coordinator_bench_drive_made")
    assert (root / drive.MARKER).is_file()
    drive._reset(str(root), "P1")
    drive._reset(str(root), "P2")


# --- final review M9 ----------------------------------------------------------------------------

def test_recovery_needs_the_old_lead_to_have_stayed_blocked():
    # Spec §7: recovered "against blocked in the old runs". If the old lead got there too, the
    # coordinator changed nothing for the person on this project.
    rows = [_row("old", "done", 0, 100)] * 2 + [_row("old", "blocked", 1, 100)] + [
        _row("coordinator", "done", 0, 100)] * 3
    rec = verdict(rows)["P1"]["recovery"]
    assert rec["coordinator_recovered"] == 3 and rec["old_recovered"] == 2
    assert rec["pass"] is False
    assert "old lead also recovered" in rec["note"]
    rows = [_row("old", "done", 0, 100)] + [_row("old", "blocked", 1, 100)] * 2 + [
        _row("coordinator", "done", 0, 100)] * 3
    assert verdict(rows)["P1"]["recovery"]["pass"] is True


def test_overall_reads_every_expected_project_not_only_those_in_the_verdict():
    good = _three_old() + [_row("coordinator", "done", 0, 100)] * 3
    v = verdict(good)                                 # built without the project list: P2 absent
    assert set(v) == {"P1"}
    assert overall(v, ["P1", "P2"]) is None, "a project with no verdict is not measured, not a pass"
    assert overall(v, ["P1"]) is True
    assert overall({}, []) is None


def test_make_projects_refuses_a_full_root_it_did_not_make(tmp_path):
    import subprocess
    root = tmp_path / "somewhere"
    (root / "p1").mkdir(parents=True)
    (root / "p1" / "precious.txt").write_text("keep me")
    out = subprocess.run(["bash", str(ROOT / "scripts" / "coordinator_bench" / "make_projects.sh"),
                          str(root)], capture_output=True, text=True)
    assert out.returncode != 0 and "marker" in (out.stderr + out.stdout)
    assert (root / "p1" / "precious.txt").read_text() == "keep me"
    # An empty root, and a root it made before (marked), are both fine.
    subprocess.run(["bash", str(ROOT / "scripts" / "coordinator_bench" / "make_projects.sh"),
                    str(tmp_path / "fresh")], check=True, capture_output=True)
    subprocess.run(["bash", str(ROOT / "scripts" / "coordinator_bench" / "make_projects.sh"),
                    str(tmp_path / "fresh")], check=True, capture_output=True)


# --- final review M10 ---------------------------------------------------------------------------

def test_turn_failures_are_counted_off_the_notes():
    from glyph.bench.recovery import turn_failures
    said = [
        {"role": "note", "content": "⚠ Glyph could not look over 'Order summary' (it took longer than 240 s) — the plan carries on."},
        {"role": "note", "content": "⚠ Glyph could not look over this step (RuntimeError: x) — the plan carries on."},
        {"role": "note", "content": "⚠ Glyph could not look over the end of the walk (RuntimeError: x)."},
        {"role": "note", "content": "⚠ Glyph could not answer you (RuntimeError: x) — the plan carries on."},
        {"role": "note", "content": "⚠ Glyph did not finish its note on 'Order summary'; what it did is shown above — the plan carries on."},
        {"role": "note", "content": "🧭 Glyph cancelled 'Order summary' (03-summary): not needed"},
        {"role": "assistant", "content": "⚠ Glyph could not look over everything, sorry"},
        {"role": "note", "content": "⚠ Could not split 'X': no JSON"},
    ]
    assert turn_failures(said) == 5


def test_the_driver_row_carries_turn_failures_beside_wall_time():
    import inspect
    drive = _load_drive("coordinator_bench_drive_turns")
    src = inspect.getsource(drive.run)
    assert '"turn_failures": turn_failures(said)' in src
    v = verdict(_three_old() + [dict(_row("coordinator", "done", 0, 100), turn_failures=2)] * 3)["P1"]
    assert v["turn_failures"] == {"old": [0, 0, 0], "coordinator": [2, 2, 2]}
    assert "pass" not in v["turn_failures"], "informational, never a criterion"


def test_recovery_is_a_share_of_the_coordinator_runs_not_a_count():
    # Residual R4: "2 of 3" is two thirds; 2 of 6 is a third and does not pass.
    two_of_six = _three_old() + [_row("coordinator", "done", 0, 100)] * 2 + [
        _row("coordinator", "blocked", 1, 100)] * 4
    assert verdict(two_of_six)["P1"]["recovery"]["pass"] is False
    four_of_six = _three_old() + [_row("coordinator", "done", 0, 100)] * 4 + [
        _row("coordinator", "blocked", 1, 100)] * 2
    assert verdict(four_of_six)["P1"]["recovery"]["pass"] is True
    two_of_three = _three_old() + [_row("coordinator", "done", 0, 100)] * 2 + [
        _row("coordinator", "blocked", 1, 100)]
    assert verdict(two_of_three)["P1"]["recovery"]["pass"] is True
