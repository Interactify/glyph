"""Every plan task ends with one report shape (spec 2026-10-02 §1). The leaf writes four lines; code
reads them back leniently, never invents an outcome, and adds what changed, the checks and the
verdict itself."""
from glyph.agent.report import (REPORT_INSTRUCTION, UNREPORTED, claim_for_verifier, one_line,
                                orientation_line, parse_report, with_facts)
from glyph.knowledge.blueprint import BlueprintStore, TaskNode

GOOD = ("I added discounts.py and its tests.\n\n"
        "REPORT\n"
        "outcome: done\n"
        "validation: ran python3 -m unittest -q, 6 passed\n"
        "blockers: none\n"
        "follow-ups: summary.py still rounds half up")


def test_a_well_formed_report_is_read_back():
    assert parse_report(GOOD) == {"outcome": "done",
                                  "validation": "ran python3 -m unittest -q, 6 passed",
                                  "blockers": "none",
                                  "follow_ups": "summary.py still rounds half up"}


def test_markdown_dressing_and_wrapped_values_still_read():
    text = ("**REPORT**\n"
            "- **outcome:** partly done\n"
            "- validation: ran the suite:\n"
            "  4 passed, 1 skipped\n"
            "- Blockers: the API key is missing\n"
            "- Follow-ups: none")
    r = parse_report(text)
    assert r["outcome"] == "partly done"
    assert r["validation"] == "ran the suite: 4 passed, 1 skipped"
    assert r["blockers"] == "the API key is missing"
    assert r["follow_ups"] == "none"


def test_the_last_block_counts_not_a_quoted_example_before_it():
    text = ("The format is:\nREPORT\noutcome: blocked\n\nAnd mine:\n"
            "REPORT\noutcome: done\nvalidation: ran it\nblockers: none\nfollow-ups: none")
    assert parse_report(text)["outcome"] == "done"


def test_prose_after_the_block_is_not_read_into_it():
    text = GOOD + "\n\nLanded on main: 1 commit(s)"
    assert parse_report(text)["follow_ups"] == "summary.py still rounds half up"


def test_a_garbled_outcome_is_unreported_and_the_message_is_kept():
    text = "Did most of it.\nREPORT\noutcome: done | partly done | blocked\nvalidation: x"
    assert parse_report(text) == {"outcome": UNREPORTED, "raw": text, "raw_chars": len(text)}


def test_no_block_at_all_is_unreported_never_guessed():
    text = "All finished, tests pass."
    assert parse_report(text) == {"outcome": UNREPORTED, "raw": text, "raw_chars": len(text)}
    assert parse_report("")["outcome"] == UNREPORTED


def test_a_huge_unreported_message_is_capped_and_says_how_long_it_was():
    r = parse_report("x" * 20000)
    assert len(r["raw"]) == 8000 and r["raw_chars"] == 20000


def test_the_verifier_reads_the_report_first():
    long = ("blah " * 1000) + "\n" + GOOD.split("\n\n", 1)[1]
    claim = claim_for_verifier(long)
    assert claim.startswith("REPORT\noutcome: done\nvalidation: ran python3 -m unittest -q, 6 passed")
    assert "summary.py still rounds half up" in claim[:2000]


def test_the_verifier_reads_an_unreported_message_exactly_as_written():
    assert claim_for_verifier("I did it.") == "I did it."


def test_code_adds_what_changed_the_checks_and_the_verdict():
    r = with_facts(parse_report(GOOD), changes={"shop": ["discounts.py", "test_discounts.py"]},
                   checks=[{"name": "unittest", "type": "command", "passed": True, "output": "ok"}],
                   verdict="approved", reason="all checks passed")
    assert r["outcome"] == "done"
    assert r["changes"] == {"shop": ["discounts.py", "test_discounts.py"]}
    assert r["checks"] == [{"name": "unittest", "passed": True}]
    assert r["verdict"] == "approved" and r["reason"] == "all checks passed"


def test_the_row_line_says_only_what_the_report_says():
    assert one_line(parse_report(GOOD)) == (
        "reported done · checked: ran python3 -m unittest -q, 6 passed · "
        "follow-ups: summary.py still rounds half up")
    assert one_line(parse_report("no block")) == (
        "no report — the task's final message had no REPORT block")
    assert one_line({}) == ""


def test_the_row_line_is_the_workers_claim_and_the_verdict_beside_it():
    # Final review I2: a task the worker called done and the verifier rejected never reads "done".
    rejected = with_facts(parse_report(GOOD), changes=None, checks=[], verdict="rejected",
                          reason="REJECTED — lib/summary.py is missing")
    line = one_line(rejected)
    assert line.startswith("reported done · rejected: REJECTED — lib/summary.py is missing")
    assert not line.startswith("done")
    approved = with_facts(parse_report(GOOD), changes=None, checks=[], verdict="approved",
                          reason="all checks passed")
    assert one_line(approved).startswith("reported done · approved · checked: ")
    unjudged = with_facts(parse_report("no block"), changes=None, checks=[], verdict="unjudged",
                          reason="stopped before it could be judged")
    assert one_line(unjudged) == ("no report — the task's final message had no REPORT block · "
                                  "not judged: stopped before it could be judged")
    # The verdict survives the cap: it comes before the worker's longer lines.
    long = dict(rejected, validation="x" * 400)
    assert "rejected: REJECTED — lib/summary.py is missing" in one_line(long)


def test_later_tasks_hear_the_outcome_and_the_follow_ups_only():
    assert orientation_line(parse_report(GOOD)) == (
        "reported done; follow-ups: summary.py still rounds half up")
    assert orientation_line(parse_report("no block")) == ""


def test_the_report_is_stored_whole_on_the_node_and_absent_on_old_nodes(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    rep = with_facts(parse_report(GOOD), changes={"shop": ["a.py"]}, checks=[], verdict="approved",
                     reason="ok\nline two")
    s.write_node("s1", TaskNode(id="a", title="A", report=rep))
    assert s.get_node("s1", "a").report == rep
    s.write_node("s1", TaskNode(id="b", title="B"))
    f = tmp_path / "p" / "blueprints" / "s1" / "b.md"
    f.write_text(f.read_text().replace("report: {}\n", ""))     # a node from before reports
    assert s.get_node("s1", "b").report == {}


def test_the_next_task_is_told_the_outcome_and_follow_ups(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="Discounts", parent="root", status="done",
                                result="added discounts", report=parse_report(GOOD)))
    s.write_node("s1", TaskNode(id="b", title="Summary", parent="root"))
    brief = s.orientation_block("s1", "b", goal="Shop")
    assert "[reported done; follow-ups: summary.py still rounds half up]" in brief


def test_an_unreported_task_adds_nothing_to_the_brief(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="Discounts", parent="root", status="done",
                                result="added discounts", report=parse_report("I did stuff")))
    s.write_node("s1", TaskNode(id="b", title="Summary", parent="root"))
    assert "reported" not in s.orientation_block("s1", "b", goal="Shop")


def test_the_implement_playbook_asks_for_the_block():
    from glyph.agent.playbooks import playbook_text
    assert REPORT_INSTRUCTION in playbook_text("implement")
    assert "outcome: done | partly done | blocked" in REPORT_INSTRUCTION


# ── the engine, end to end ──────────────────────────────────────────────────────────────────────

async def _run_one(db, tmp_path, monkeypatch, *, reject: bool):
    from glyph.agent.engine import Engine
    from glyph.agent.llm import AssistantTurn
    from glyph.knowledge.blueprint import resolve_blueprint_base
    from glyph.knowledge.store import KnowledgeStore
    from glyph.server import LLM_SETTINGS, project_dir
    from glyph.tools.base import ToolRegistry

    work = tmp_path / "code"
    work.mkdir()
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))
    bp = BlueprintStore(resolve_blueprint_base(str(work), project_dir("p1"), "s1"))
    bp.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    bp.write_node("s1", TaskNode(id="a", title="Discounts", parent="root"))

    class _Leaf:
        model = "m"

        async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                           should_stop=None, response_schema=None, **kw):
            return AssistantTurn(content=GOOD, tool_calls=[], usage={})

        def use_profile(self, name):
            pass

    eng = Engine(db=db, llm_factory=lambda model=None: _Leaf(),
                 registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                 store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                 broadcast=lambda e: None, llm_settings=LLM_SETTINGS,
                 verify_enabled=(lambda: True) if reject else None)
    claims: list[str] = []
    if reject:
        async def verifier(history, *, task="", acceptance="", node_id="", **_):
            claims.append(history[0]["content"])
            return False, "REJECTED — the summary is missing"
        monkeypatch.setattr(eng, "_make_verifier", lambda *a, **k: verifier)
    eng.start()
    await eng.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await eng.queue_idle(timeout=60)
    return bp, claims


async def test_a_finished_task_keeps_its_report_with_the_verdict(db, tmp_path, monkeypatch):
    bp, _ = await _run_one(db, tmp_path, monkeypatch, reject=False)
    a = bp.get_node("s1", "a")
    assert a.status == "done"
    assert a.report["outcome"] == "done"
    assert a.report["follow_ups"] == "summary.py still rounds half up"
    assert a.report["verdict"] == "approved"
    assert "changes" in a.report        # read off git: None here, the folder is no repository


async def test_a_blocked_task_keeps_its_report_and_the_verifier_read_it_first(db, tmp_path,
                                                                             monkeypatch):
    bp, claims = await _run_one(db, tmp_path, monkeypatch, reject=True)
    a = bp.get_node("s1", "a")
    assert a.status == "blocked"
    assert a.report["verdict"] == "rejected"
    assert "the summary is missing" in a.report["reason"]
    assert claims and claims[0].startswith("REPORT\noutcome: done")


def test_the_blueprint_endpoint_serves_the_report_line(tmp_path, monkeypatch):
    import os
    from fastapi.testclient import TestClient
    from glyph import config
    from glyph.server import app

    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        store = BlueprintStore(os.path.join(config.GLYPH_HOME, "projects", pid))
        store.write_node(sid, TaskNode(id="a", title="A", status="done", report=parse_report(GOOD)))
        node = client.get(f"/api/sessions/{sid}/blueprint").json()["nodes"][0]
        assert node["report"]["outcome"] == "done"
        assert node["report_line"] == one_line(parse_report(GOOD))


# ── fix round 1: a stored verdict is only ever about the answer it judged ───────────────────────

def _git(work, *args):
    import subprocess
    subprocess.run(["git", *args], cwd=work, check=True, capture_output=True)


async def _run_scripted(db, tmp_path, monkeypatch, *, answers, verdicts=None, checks=None,
                        touched=None, repo=False, acceptance=""):
    """One task, a leaf that answers from `answers` in turn (the last one repeats), a verifier that
    answers from `verdicts` the same way. Returns (store, how many times the verifier was asked)."""
    from glyph.agent.engine import Engine
    from glyph.agent.llm import AssistantTurn
    from glyph.knowledge.blueprint import resolve_blueprint_base
    from glyph.knowledge.store import KnowledgeStore
    from glyph.server import LLM_SETTINGS, project_dir
    from glyph.tools.base import ToolRegistry

    work = tmp_path / "code"
    work.mkdir()
    if repo:
        _git(work, "init", "-q")
        _git(work, "config", "user.email", "t@t")
        _git(work, "config", "user.name", "t")
        (work / "a.py").write_text("x = 1\n")
        _git(work, "add", "a.py")
        _git(work, "commit", "-q", "-m", "init")
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))
    bp = BlueprintStore(resolve_blueprint_base(str(work), project_dir("p1"), "s1"))
    bp.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    bp.write_node("s1", TaskNode(id="a", title="Discounts", parent="root", checks=list(checks or []),
                                 touched=list(touched or []), acceptance=acceptance))
    turns = {"n": 0}

    class _Leaf:
        model = "m"

        async def complete(self, messages, tools, on_token=None, on_reasoning=None,
                           should_stop=None, response_schema=None, **kw):
            if response_schema is not None:
                return AssistantTurn(content='{"comment": "", "action": "note_only", "halt": false}',
                                     tool_calls=[], usage={})
            text = answers[min(turns["n"], len(answers) - 1)]
            turns["n"] += 1
            return AssistantTurn(content=text, tool_calls=[], usage={})

        def use_profile(self, name):
            pass

    eng = Engine(db=db, llm_factory=lambda model=None: _Leaf(),
                 registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                 store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                 broadcast=lambda e: None, llm_settings=LLM_SETTINGS,
                 verify_enabled=lambda: True)
    asked = {"n": 0}
    script = list(verdicts or [(True, "all good")])

    async def verifier(history, *, task="", acceptance="", node_id="", **_):
        v = script[min(asked["n"], len(script) - 1)]
        asked["n"] += 1
        return v
    monkeypatch.setattr(eng, "_make_verifier", lambda *a, **k: verifier)
    eng.start()
    await eng.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await eng.queue_idle(timeout=60)
    return bp, asked["n"]


_STUCK = "⟂STUCK⟂ I kept hitting the same wall"
_CHECK = [{"type": "command", "cmd": "true", "name": "build"}]


async def test_a_stuck_result_rescued_by_its_check_is_not_called_rejected(db, tmp_path, monkeypatch):
    bp, asked = await _run_scripted(db, tmp_path, monkeypatch, answers=[_STUCK], checks=_CHECK,
                                    verdicts=[(False, "REJECTED — nothing to see")])
    a = bp.get_node("s1", "a")
    assert a.status == "done" and asked == 0            # it was never judged
    assert a.report["verdict"] == "rescued"
    assert "rejected" not in a.report["reason"].lower()
    assert "before it could be judged" in a.report["reason"]
    assert a.report["outcome"] == "unreported"          # the STUCK text carries no REPORT block


async def test_a_rejection_is_not_pinned_on_a_later_stuck_run(db, tmp_path, monkeypatch):
    bp, asked = await _run_scripted(db, tmp_path, monkeypatch, answers=[GOOD, _STUCK],
                                    verdicts=[(False, "REJECTED — the summary is missing")])
    a = bp.get_node("s1", "a")
    assert a.status == "blocked" and asked == 1
    assert a.report["verdict"] != "rejected"
    assert a.report["reason"].startswith("stopped before it could be judged")
    assert "the summary is missing" not in a.report["reason"]
    assert a.report["outcome"] == "unreported"          # the first attempt's REPORT is not this run's


async def test_a_machine_rescue_of_a_judged_rejection_says_what_happened(db, tmp_path, monkeypatch):
    bp, _ = await _run_scripted(db, tmp_path, monkeypatch, answers=[""], checks=_CHECK)
    a = bp.get_node("s1", "a")
    assert a.status == "done"
    assert a.report["verdict"] == "rescued"
    # the judgement that stood (here the machine's: an answer with nothing in it) is what is quoted
    assert "after the run was rejected" in a.report["reason"]
    assert "did not give a response" in a.report["reason"]


async def test_the_one_repository_shortcut_records_what_changed(db, tmp_path, monkeypatch):
    bp, _ = await _run_scripted(db, tmp_path, monkeypatch, answers=[GOOD], repo=True,
                                touched=["a.py"])
    assert bp.get_node("s1", "a").report["changes"] == {"code": ["a.py"]}


async def test_a_report_that_cannot_be_written_does_not_stop_the_settle(db, tmp_path, monkeypatch):
    real = BlueprintStore.write_node

    def refuse_reports(self, slug, node):
        if node.report:
            raise OSError("disk full")
        return real(self, slug, node)
    monkeypatch.setattr(BlueprintStore, "write_node", refuse_reports)
    bp, _ = await _run_scripted(db, tmp_path, monkeypatch, answers=[GOOD], repo=True)
    a = bp.get_node("s1", "a")
    assert a.status == "done" and a.report == {}
    assert a.settled_at, "the ownership settle after the report still ran"


def test_a_task_that_starts_again_forgets_its_old_report(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="a", title="A", status="blocked", report=parse_report(GOOD)))
    s.set_status("s1", "a", "todo")
    assert s.get_node("s1", "a").report == {}
    s.write_node("s1", TaskNode(id="b", title="B", status="todo"))
    s.write_node("s1", TaskNode(id="b", title="B", status="todo", report=parse_report(GOOD)))
    s.set_status("s1", "b", "in_progress")
    assert s.get_node("s1", "b").report == {}
    s.write_node("s1", TaskNode(id="c", title="C", status="in_progress", report=parse_report(GOOD)))
    s.set_status("s1", "c", "done")
    assert s.get_node("s1", "c").report != {}           # finishing keeps what it reported
