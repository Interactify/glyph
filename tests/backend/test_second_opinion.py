"""A plan gets a second opinion, and the second opinion's own citations are checked.

Two models planned the same multi-repository change: each found what the other missed, and one
made a plausible false claim (docs/harness.md, law 10). The person usually runs ONE model, so the
honest second opinion is most often the same model with a fresh context and read-only tools — and
it says so. Its reply is held to the same evidence rule as the answer it reviews.
"""
import asyncio
import json
import tempfile
import unittest.mock
import uuid
from pathlib import Path

import pytest

from glyph.agent import second_opinion as so
from glyph.agent.citations import Checked, Citation
from glyph.agent.llm import AssistantTurn, ToolCall


# ---- the rule -------------------------------------------------------------------------------------

FIVE = "See `a/b.py:1`, `a/c.py:2`, `a/d.py:3`, `a/e.py:4` and `a/f.py:5`."
FOUR = "See `a/b.py:1`, `a/c.py:2`, `a/d.py:3` and `a/e.py:4`."


@pytest.mark.parametrize("answer,wrote_tree,want", [
    (FIVE, False, True),            # an answer that argues from the code at length
    (FOUR, False, False),           # below the bar
    ("", True, True),               # a task tree written or replaced
    ("Done — the plan is in the Plan tab.", True, True),
    ("Hello! How can I help?", False, False),
    ("", False, False),
])
def test_wants_second_opinion(answer, wrote_tree, want):
    assert so.wants_second_opinion(answer, wrote_tree) is want


def test_a_report_of_finished_work_is_not_reviewed_for_its_citations():
    """Citing the files it just changed is a report of done work — the verifier's, not this."""
    assert so.wants_second_opinion(FIVE, False, changed_files=True) is False
    assert so.wants_second_opinion(FIVE, True, changed_files=True) is True     # an offered plan is


@pytest.mark.parametrize("kw,want", [
    ({}, True),
    ({"force_skill": "project-build"}, True),
    ({"kind": "review"}, False),
    ({"kind": "explore"}, False),
    ({"kind": "findings"}, False),
    ({"kind": "diagnose"}, False),
    ({"force_skill": "plan-task"}, False),
    ({"run_mode": "execute_plan"}, False),
    ({"deep_research": True}, False),
    # nobody reads the conversation while the review holds the queue
    ({"kind": "usertest"}, False),
    ({"kind": "github"}, False),
    ({"kind": "scheduled"}, False),
    ({"proposal": True}, False),          # an Improve fix/build run (autopilot's too)
    ({"unattended": True}, False),        # autopilot
])
def test_which_runs_are_eligible(kw, want):
    args = {"kind": "normal", "force_skill": "", "run_mode": "normal", "deep_research": False}
    args.update(kw)
    assert so.eligible_run(**args) is want


@pytest.mark.parametrize("reviewer,run,want", [
    ("qwen", "qwen", "same model, fresh context"),
    ("judge", "qwen", "model judge"),
    ("", "qwen", "same model, fresh context"),
    (None, None, "same model, fresh context"),
])
def test_the_label_is_honest(reviewer, run, want):
    assert so.review_label(reviewer, run) == want


def test_the_instruction_is_short_and_asks_for_evidence():
    text = so.INSTRUCTION
    # 200 before the verdict line was asked for; that one sentence is what the conversation's
    # verdict is read from, and it is the only growth allowed here.
    assert len(text.split()) <= 230
    for must in ("file:line", "agree", "300 words", "restate", "language"):
        assert must in text, must


def test_the_instruction_asks_the_reviewer_to_try_to_disprove_the_plans_claims():
    """A model told to "find what is wrong" reads that as permission to agree. It must instead try
    to disprove the claims the plan leans on — by searching the code — before it may agree."""
    text = so.INSTRUCTION
    for must in ("five claims", "disprove", "code_search", "confirmed", "refuted", "unverified",
                "order of work"):
        assert must.lower() in text.lower(), must


def test_the_instruction_names_only_the_tools_the_reviewer_has():
    """The reviewer has no shell (READS keeps only readers), so an instruction that says "or grep"
    sends a small model looking for a tool it was never given. It searches with code_search and
    reads with files — those two, and nothing it cannot call."""
    text = so.INSTRUCTION
    assert "code_search" in text and "files" in text
    for absent in ("grep", "shell", "python"):
        assert absent not in text.lower(), absent
    assert {"code_search", "files"} <= so.READS and "shell" not in so.READS


def test_the_message_is_labelled_plain_and_carries_the_note():
    """It is shown as a note, which renders plain text: no markdown marks to show literally."""
    assert so.message("same model, fresh context", "Looks **right** in `a.py:1`.", None) == (
        "Second opinion (same model, fresh context):\n\nLooks right in a.py:1.")
    assert so.message("model judge", "No.", "Checked 1 file reference: `x.py:9` …").endswith(
        "No.\n\nChecked 1 file reference: x.py:9 …")


def test_the_instruction_asks_for_a_verdict_line_the_code_can_read():
    text = so.INSTRUCTION
    for v in so.REVIEW_VERDICTS:
        assert f"`VERDICT: {v}`" in text, v
    assert "last line" in text and "English" in text


@pytest.mark.parametrize("reply, verdict, rest", [
    ("All five hold.\nVERDICT: holds", "holds", "All five hold."),
    ("Two are refuted.\n\n**Verdict:** Problems.\n\n", "problems", "Two are refuted."),
    ("x\n`VERDICT: unsure`", "unsure", "x"),
    ("x\nverdict - holds", "holds", "x"),
    # a parenthetical can say anything — "but … is refuted" — so none is accepted
    ("x\nVERDICT: holds (but src/a.py:3 is refuted)", "",
     "x\nVERDICT: holds (but src/a.py:3 is refuted)"),
    ("x\nverdict - holds (all five confirmed)", "", "x\nverdict - holds (all five confirmed)"),
    # nothing to read: no line, a word that is not a verdict, two of them, a negation
    ("All five hold.", "", "All five hold."),
    ("x\nVERDICT: holder", "", "x\nVERDICT: holder"),
    ("x\nVERDICT: holds | problems | unsure", "", "x\nVERDICT: holds | problems | unsure"),
    ("x\nVERDICT: does not hold", "", "x\nVERDICT: does not hold"),
    ("x\nVERDICT: not holds", "", "x\nVERDICT: not holds"),
    # only the bare word (a parenthetical or a period may follow): a trailing contradiction is
    # not a pass
    ("x\nVERDICT: holds, except src/a.py:3 is refuted", "",
     "x\nVERDICT: holds, except src/a.py:3 is refuted"),
    ("x\nVERDICT: mostly holds", "", "x\nVERDICT: mostly holds"),
    ("x\nVERDICT: holds - mostly", "", "x\nVERDICT: holds - mostly"),
    ("x\nVERDICT: Holds.", "holds", "x"),
    # only the LAST line is the verdict; one said mid-review is prose
    ("VERDICT: holds\nBut src/a.py:3 is refuted.", "", "VERDICT: holds\nBut src/a.py:3 is refuted."),
    ("", "", ""),
])
def test_the_verdict_is_read_leniently_and_never_guessed(reply, verdict, rest):
    assert so.parse_review_verdict(reply) == (verdict, rest)


def test_a_holds_resting_on_an_unconfirmed_citation_is_not_a_pass():
    note = "Checked 1 file reference in this review: 1 could not be confirmed — `x.py:9` (gone)."
    out = so.review_outcome("same model, fresh context", "Fine in `x.py:9`.\nVERDICT: holds", note)
    assert out == {"verdict": "", "label": "same model, fresh context", "review": "Fine in x.py:9.",
                   "warning": "Checked 1 file reference in this review: 1 could not be confirmed — "
                              "x.py:9 (gone)."}
    # problems stands, and keeps its warning
    out = so.review_outcome("l", "Broken.\nVERDICT: problems", note)
    assert out["verdict"] == "problems" and out["warning"].startswith("Checked 1 file reference")
    assert so.review_outcome("l", "Fine.\nVERDICT: holds", None) == {
        "verdict": "holds", "label": "l", "review": "Fine.", "warning": ""}


def test_a_holds_whose_citations_were_never_checked_is_not_a_pass():
    note = so.unchecked_note(3)
    assert note == "The review's 3 file references could not be checked against the code."
    assert so.unchecked_note(1) == "The review's 1 file reference could not be checked against the code."
    out = so.review_outcome("l", "Fine in `x.py:9`.\nVERDICT: holds", note)
    assert out["verdict"] == "" and out["warning"] == note


def test_the_answer_a_review_checked_is_named_by_a_digest_of_its_exact_text():
    # The same vector is pinned in frontend/src/lib/secondOpinion.test.ts: the conversation finds
    # the report by this digest, so the two must agree byte for byte (UTF-8, not code points).
    assert so.answer_digest("Change `src/m1.py:3` — then ✓") == (
        "3d34b33e646f9d2ebfcf110cbd4747f357a21fb1652a1d41932e0960b466641d")


def test_the_review_is_not_flagged_for_quoting_the_answers_unconfirmed_citation():
    ghost = Citation(raw="src/ghost.py:12", path="src/ghost.py", start=12, end=12)
    mine = Citation(raw="src/new.py:3", path="src/new.py", start=3, end=3)
    answer_checked = [Checked(citation=ghost, status="no_such_file")]
    assert so.not_the_reviewers([ghost, mine], answer_checked) == [mine]
    assert so.not_the_reviewers([ghost], []) == [ghost]


def test_the_citation_results_are_handed_over():
    c = Citation(raw="a/b.py:9", path="a/b.py", start=9, end=9)
    text = so.render_checked([Checked(citation=c, status="line_out_of_range", resolved="/x/a/b.py",
                                      lines=4),
                              Checked(citation=Citation(raw="ok.py:1", path="ok.py", start=1, end=1),
                                      status="ok", resolved="/x/ok.py", lines=3)])
    assert "`a/b.py:9`" in text and "the file has 4 lines" in text
    assert "`ok.py:1`" in text and "confirmed" in text


# ---- through a real run ---------------------------------------------------------------------------

class _LLM:
    """A model that answers with `reply` every time, and remembers what it was shown."""

    def __init__(self, model, reply="", boom=None, sleep=0.0, on_call=None):
        self.model = model
        self.on_call = on_call
        self.reply = reply
        self.boom = boom
        self.sleep = sleep
        self.seen: list = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.seen.append((messages, [t.get("function", t).get("name") for t in (tools or [])]))
        if self.on_call:
            self.on_call()
        if self.sleep:
            await asyncio.sleep(self.sleep)
        if self.boom:
            raise self.boom
        return AssistantTurn(self.reply, [])


def _parts(tmp_path: Path) -> list[tuple[str, str]]:
    api, web = tmp_path / "api", tmp_path / "web"
    (api / "src").mkdir(parents=True)
    (web / "lib").mkdir(parents=True)
    for i in range(1, 6):
        (api / "src" / f"m{i}.py").write_text("".join(f"l{j}\n" for j in range(1, 21)))   # 20 lines
    (web / "lib" / "view.js").write_text("a\nb\nc\n")
    return [("api", str(api)), ("web", str(web))]


PLAN = ("Change `src/m1.py:3`, then `src/m2.py:4`, move `src/m3.py:5-9`, rename in `src/m4.py:1` "
        "and finish in `src/m5.py:20`.")
REVIEW = ("The order breaks `src/m2.py:4` before `src/m1.py:3` lands; the plan misses "
          "`lib/view.js:2`, and `src/ghost.py:12` still reads the old name.")


class _Approvals:
    """A person at the keyboard: every question they are asked gets `answer`."""

    def __init__(self, answer="Not yet"):
        self.answer = answer
        self.asked = 0

    async def request(self, _id, timeout=None):
        self.asked += 1
        return self.answer


def _clarify():
    from glyph.builtin.tools import ClarifyTool
    return ClarifyTool()


async def _run_once(tmp_path, *, answer, reviewer, settings=None, writes_tree=False, kind="normal",
                    runs=1, force_skill=None, before=None, tools=None, approvals="default",
                    tree_ok=True, during=None, working_dir="", parts=True, proposal=False):
    """One real `_run` whose own model is faked at `run_task`, and whose second opinion is a real
    `run_agent` over `reviewer`. By default a person is there to be asked (a `clarify` tool and an
    approvals channel answering "Not yet"), so a written plan is OFFERED, not started. Returns a
    snapshot: messages, delegations, notifications, session, broadcasts, plan starts."""
    import glyph.agent.engine as engine_mod
    from glyph.agent.engine import Engine
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
    from glyph.knowledge.store import KnowledgeStore
    from glyph.persistence.db import Database
    from glyph.tools.base import ToolRegistry

    roots = _parts(tmp_path)
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p_p1"))
    tools = [_clarify()] if tools is None else tools
    if approvals == "default":
        approvals = _Approvals()
    box: dict = {}

    answers = list(answer) if isinstance(answer, list) else None

    async def answering(task, llm, registry, store_, emit, **kw):
        nonlocal answer
        if answers:
            answer = answers.pop(0)          # one per run
        if during is not None:
            await during(box["e"], emit)
        if writes_tree:
            bp = BlueprintStore(resolve_blueprint_base("", str(store_.project_dir), "s1"))
            bp.write_node("s1", TaskNode(id="root", title="Split the renderer", children=["t1"]))
            bp.write_node("s1", TaskNode(id="t1", title="Move the queue into its own module",
                                         parent="root", acceptance="the queue test passes"))
            emit(engine_mod.ev.ToolCallResult(id=f"c{uuid.uuid4().hex}", tool="task_write",
                                              ok=tree_ok, summary="ok", result={"ok": tree_ok}))
        emit(engine_mod.ev.AssistantMessageComplete(content=answer))
        return [{"role": "user", "content": task}, {"role": "assistant", "content": answer}]

    db = await Database.connect(str(tmp_path / "t.db"))
    try:
        await db.create_project("p1", "P")
        if parts:
            for name, root in roots:
                await db.create_part("p1", name, root)
        await db.create_session("s1", "p1", "S", kind=kind,
                                proposal_id="prop1" if proposal else None)
        if working_dir:
            await db.set_session_working_dir("s1", working_dir)
        seen: list = []

        def factory(model=None):
            return reviewer if (model or "main") == reviewer.model else _LLM(model or "main")

        with unittest.mock.patch.object(engine_mod, "run_task", answering):
            e = Engine(db=db, llm_factory=factory,
                       registry_factory=lambda store=None, disabled=None: ToolRegistry(
                           [t for t in tools if t.name not in (disabled or set())]),
                       store_factory=lambda pid: store,
                       broadcast=seen.append, reflect_enabled=lambda: False,
                       verify_enabled=lambda: False,
                       model_resolver=lambda s: ("main", "main"),
                       llm_settings=settings or {}, approvals=approvals)
            box["e"] = e
            real_enqueue = e.enqueue
            started: list = []

            async def enqueue(*a, **kw):
                if kw.get("run_mode") == "execute_plan":      # the plan starting: recorded, not run
                    started.append(a)
                    return None
                return await real_enqueue(*a, **kw)
            e.enqueue = enqueue
            if before is not None:
                await before(e, db)
            e.start()
            for _ in range(runs):
                await e.enqueue("s1", "p1", "Plan the renderer split across both parts.",
                                force_skill=force_skill)
                await e.resume(); await e.queue_idle()
        return {
            "messages": await db.get_messages("s1"),
            "delegations": await db.list_delegations("s1"),
            "session": await db.get_session("s1"),
            "seen": seen,
            "engine": e,
            "history": await e._build_history("s1", None, 100_000, "main"),
            "notifications": await db.list_notifications(),
            "started": started,
            "timeline": await db.get_timeline("s1"),
        }
    finally:
        await db.close()


def _rows(got):
    return [d for d in got["delegations"] if (d.get("title") or "").startswith("Second opinion")]


def _review_notes(got):
    return [m for m in got["messages"]
            if m["role"] == "note" and m["content"].startswith("Second opinion (")]


async def test_a_plan_like_answer_gets_a_labelled_second_opinion_whose_citations_are_checked():
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", reply=REVIEW)
        got = await _run_once(Path(td), answer=PLAN, reviewer=reviewer)

        rows = _rows(got)
        assert len(rows) == 1, got["delegations"]
        # what a client labels the sub-agent with
        assert [x.get("playbook") for x in got["seen"] if x.get("type") == "delegation_started"
                and x.get("id") == rows[0]["id"]] == ["second-opinion"]
        # NO assistant row of its own: a stamped assistant row after the answer was taken for the
        # answer by readers of "the last assistant row" (an initiative's summary)
        assert not [m for m in got["messages"] if m["role"] == "assistant" and m.get("delegation_id")]
        notes = _review_notes(got)
        # Stamped with the second opinion's own row: the conversation folds it onto the report it
        # checked by that id, not by its words. Still a note — never in the orchestrator's history.
        assert len(notes) == 1 and notes[0].get("delegation_id") == rows[0]["id"]
        text = notes[0]["content"]
        assert text.startswith("Second opinion (same model, fresh context):\n\n" + so.plain(REVIEW))
        # its own invented citation is flagged, in plain words; the two real ones are not
        assert "in this review" in text
        assert "src/ghost.py:12 (no such file in this project)" in text
        assert "lib/view.js:2" not in text.split("in this review", 1)[1]
        assert "`" not in text and "**" not in text
        # the row carries the same report; the note went out live too
        assert rows[0]["result"] == text and rows[0]["status"] == "done"
        assert [x for x in got["seen"] if x.get("type") == "notice" and x.get("message") == text
                and x.get("delegation_id") == rows[0]["id"]]
        # what the report's line is built from: no verdict line in REVIEW, so no verdict — and the
        # warning about its own invented citation, on its own, beside it
        review = json.loads(rows[0]["review_json"])
        assert review["verdict"] == "" and review["label"] == "same model, fresh context"
        assert review["warning"].startswith("Checked ") and "src/ghost.py:12" in review["warning"]
        assert review["review"] == so.plain(REVIEW)
        done = [x for x in got["seen"] if x.get("type") == "delegation_complete"
                and x.get("id") == rows[0]["id"]]
        assert [d.get("review") for d in done] == [review]
        # the reviewer was shown the request, the answer and the citation results
        prompt = "\n".join(m.get("content") or "" for m in reviewer.seen[0][0])
        assert "Plan the renderer split" in prompt and "src/m5.py:20" in prompt
        assert "confirmed" in prompt
        assert so.INSTRUCTION.split("\n")[0] in prompt
        # never back into the orchestrator's context
        assert not any("ghost" in (h.get("content") or "") for h in got["history"])
        assert got["session"]["status"] == "done"
        assert not [x for x in got["seen"] if x.get("type") == "notice"
                    and "could not run" in x.get("message", "")]


GOOD = ("All five hold: `src/m1.py:3`, `src/m2.py:4`, `src/m3.py:5`, `src/m4.py:1` and "
        "`src/m5.py:20` say what the plan says.")


@pytest.mark.parametrize("reply, verdict", [
    (GOOD + "\nVERDICT: holds", "holds"),
    (REVIEW + "\nVERDICT: problems", "problems"),
    (GOOD + "\nVERDICT: unsure", "unsure"),
    (GOOD, ""),                                           # no verdict line: none, never "holds"
    (REVIEW + "\nVERDICT: holds", ""),                   # a pass resting on an invented citation
])
async def test_the_verdict_on_the_report_is_the_reviewers_own_and_survives_a_reload(reply, verdict):
    with tempfile.TemporaryDirectory() as td:
        got = await _run_once(Path(td), answer=PLAN, reviewer=_LLM("main", reply=reply))
        row = _rows(got)[0]
        assert row["status"] == "done"
        assert json.loads(row["review_json"])["verdict"] == verdict
        # A reopened session is rebuilt from the timeline: the row carries its playbook, status and
        # outcome; the note names the row it belongs to; the report it checked is the run's answer.
        tl = got["timeline"]
        items = [i for i in tl if i.get("kind") == "delegation" and i.get("id") == row["id"]]
        assert len(items) == 1 and items[0]["playbook"] == "second-opinion"
        assert json.loads(items[0]["review_json"])["verdict"] == verdict
        notes = [i for i in tl if i.get("kind") == "message" and i.get("role") == "note"
                 and i.get("delegation_id") == row["id"]]
        assert len(notes) == 1 and notes[0]["content"] == row["result"]
        answers = [i for i in tl if i.get("kind") == "message" and i.get("role") == "assistant"]
        assert [a["content"] for a in answers] == [PLAN]
        # the warning about its own citations is kept, whatever the verdict
        if "ghost" in reply:
            assert "src/ghost.py:12" in json.loads(row["review_json"])["warning"]
        assert not any("VERDICT" in (h.get("content") or "") for h in got["history"])


# ---- which answer it checked (C1) ----------------------------------------------------------------
# A run's own messages are written when the run ENDS, after its review; what the person sends is
# written at once. So position says nothing about which answer a review checked: the review names
# the answer itself, by a digest of the exact text it was handed, from the moment its row opens.

OTHER = PLAN.replace("finish in", "end in")


class _FollowingReviewer:
    """A reviewer during whose first review the person sends a follow-up; with `tools`, it reads a
    file before it answers (so its row is positioned at that step, not at its opening)."""

    def __init__(self, box, tools: bool):
        self.model = "main"
        self.box, self.tools, self.calls = box, tools, 0
        self.followed = False

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls += 1
        if not self.followed:
            self.followed = True
            await self.box["e"].enqueue("s1", "p1", "And one more thing.")
        if self.tools and (messages[-1].get("role") != "tool"):
            return AssistantTurn("", [ToolCall(id=f"r{self.calls}", name="files",
                                               arguments='{"action": "read", "path": "src/m1.py"}')])
        return AssistantTurn(GOOD + "\nVERDICT: holds", [])


@pytest.mark.parametrize("uses_tools", [True, False])
async def test_each_review_names_the_answer_it_checked_whatever_the_stored_order(uses_tools):
    from glyph.builtin.tools import FilesTool
    box: dict = {}

    async def keep(e, db):
        box["e"] = e

    with tempfile.TemporaryDirectory() as td:
        got = await _run_once(Path(td), answer=[PLAN, OTHER], before=keep,
                              reviewer=_FollowingReviewer(box, uses_tools),
                              tools=[FilesTool(), _clarify()])
        rows = _rows(got)                                   # in the order they were opened
        assert [json.loads(r["review_json"])["answer"] for r in rows] == [
            so.answer_digest(PLAN), so.answer_digest(OTHER)]
        tl = got["timeline"]
        # the follow-up was written before the first run's answer: position cannot say which is which
        kinds = [(i["kind"], i.get("role") or i.get("playbook")) for i in tl
                 if i.get("role") != "note" and i.get("playbook") != "verify"]
        first_answer = kinds.index(("message", "assistant"))
        assert [k for k in kinds[:first_answer] if k == ("message", "user")] == [
            ("message", "user"), ("message", "user")]
        # each anchor is exactly one answer the conversation holds, and the one that was reviewed
        answers = [i["content"] for i in tl if i["kind"] == "message" and i["role"] == "assistant"]
        assert answers == [PLAN, OTHER]
        for r, said in zip(rows, (PLAN, OTHER)):
            item = next(i for i in tl if i["kind"] == "delegation" and i["id"] == r["id"])
            want = json.loads(item["review_json"])["answer"]
            assert [a for a in answers if so.answer_digest(a) == want] == [said]
        # live: the row is opened already naming its answer
        started = [x for x in got["seen"] if x.get("type") == "delegation_started"
                   and x.get("playbook") == "second-opinion"]
        assert [x["answer_digest"] for x in started] == [so.answer_digest(PLAN),
                                                          so.answer_digest(OTHER)]


async def test_a_failed_review_still_names_the_answer_it_was_checking():
    with tempfile.TemporaryDirectory() as td:
        got = await _run_once(Path(td), answer=PLAN,
                              reviewer=_LLM("main", boom=RuntimeError("the model server went away")))
        row = _rows(got)[0]
        assert row["status"] == "error"
        assert json.loads(row["review_json"]) == {"answer": so.answer_digest(PLAN)}


# ---- citations nobody could check (I3) -----------------------------------------------------------

async def test_a_holds_whose_citation_check_ran_out_of_time_is_not_a_pass(monkeypatch):
    import time as _time
    import glyph.agent.citations as cit
    import glyph.agent.engine as engine_mod
    real, calls = cit.check_citations, []

    def slow_for_the_review(cites, roots):
        calls.append(len(cites))
        if len(calls) > 1:                 # the answer's check is first; the review's is second
            _time.sleep(1.0)
        return real(cites, roots)
    monkeypatch.setattr(cit, "check_citations", slow_for_the_review)
    monkeypatch.setattr(engine_mod, "CITATION_CHECK_TIMEOUT_S", 0.3)
    with tempfile.TemporaryDirectory() as td:
        got = await _run_once(Path(td), answer=PLAN,
                              reviewer=_LLM("main", reply=GOOD + "\nVERDICT: holds"))
        row = _rows(got)[0]
        out = json.loads(row["review_json"])
        assert out["verdict"] == "" and out["warning"] == so.unchecked_note(5)
        assert so.unchecked_note(5) in row["result"]      # the CLI's copy says so too


async def test_a_holds_with_nowhere_to_check_its_citations_is_not_a_pass():
    with tempfile.TemporaryDirectory() as td:
        got = await _run_once(Path(td), answer=PLAN, parts=False,
                              reviewer=_LLM("main", reply=GOOD + "\nVERDICT: holds"))
        out = json.loads(_rows(got)[0]["review_json"])
        assert out["verdict"] == "" and out["warning"] == so.unchecked_note(5)


async def test_the_stored_text_has_no_raw_verdict_line():
    """The note and the row's result are what the terminal client prints: the verdict line is the
    code's to read, not a line for the person — the web view leaves it out too."""
    with tempfile.TemporaryDirectory() as td:
        got = await _run_once(Path(td), answer=PLAN,
                              reviewer=_LLM("main", reply=GOOD + "\nVERDICT: holds"))
        row = _rows(got)[0]
        assert "VERDICT" not in row["result"] and GOOD.split(":")[0] in row["result"]
        assert json.loads(row["review_json"])["verdict"] == "holds"


async def test_a_different_verification_model_is_named():
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("judge", reply="I agree with the plan.")
        got = await _run_once(Path(td), answer=PLAN, reviewer=reviewer,
                              settings={"verification_model": "judge"})
        assert [m["content"] for m in _review_notes(got)] == [
            "Second opinion (model judge):\n\nI agree with the plan."]


async def test_a_plan_offered_to_a_person_is_reviewed_first():
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", reply="I agree.")
        approvals = _Approvals("Not yet")
        got = await _run_once(Path(td), answer="The plan is written.", reviewer=reviewer,
                              writes_tree=True, approvals=approvals)
        assert _rows(got)
        prompt = "\n".join(m.get("content") or "" for m in reviewer.seen[0][0])
        assert "Move the queue into its own module" in prompt
        assert "the queue test passes" in prompt
        assert approvals.asked == 1 and got["started"] == []     # asked, after the review


async def test_a_plan_that_starts_because_nobody_can_be_asked_gets_none():
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", reply="should not run")
        got = await _run_once(Path(td), answer="The plan is written.", reviewer=reviewer,
                              writes_tree=True, approvals=None)
        assert reviewer.seen == [] and not _rows(got)
        assert got["started"], "it still starts, as before"


async def test_a_plan_whose_start_was_approved_gets_none():
    async def approve_during_the_run(e, emit):
        e.approve_plan_start("s1")               # a yes given in the conversation, mid-run
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", reply="should not run")
        got = await _run_once(Path(td), answer="The plan is written.", reviewer=reviewer,
                              writes_tree=True, during=approve_during_the_run)
        assert reviewer.seen == [] and not _rows(got)
        assert got["started"]


async def test_a_failed_task_write_is_no_tree():
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", reply="should not run")
        got = await _run_once(Path(td), answer="The plan is written.", reviewer=reviewer,
                              writes_tree=True, tree_ok=False)
        assert reviewer.seen == [] and not _rows(got)


async def test_an_answer_citing_files_it_changed_gets_none():
    import glyph.agent.engine as engine_mod

    async def edits(e, emit):
        emit(engine_mod.ev.ToolCallStart(id=f"w{uuid.uuid4().hex}", tool="files",
                                         args_raw='{"action": "edit", "path": "src/m1.py"}'))
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", reply="should not run")
        got = await _run_once(Path(td), answer=PLAN, reviewer=reviewer, during=edits)
        assert reviewer.seen == [] and not _rows(got)


@pytest.mark.parametrize("kw", [{"kind": "usertest"}, {"kind": "github"},
                                {"kind": "scheduled"}, {"kind": "review"}, {"proposal": True}])
async def test_runs_nobody_reads_get_none(kw):
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", reply="should not run")
        got = await _run_once(Path(td), answer=PLAN, reviewer=reviewer, **kw)
        assert reviewer.seen == [] and not _rows(got)


async def test_an_unattended_run_gets_none():
    async def unattended(e, db):
        await e.set_unattended("s1", True)
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", reply="should not run")
        got = await _run_once(Path(td), answer=PLAN, reviewer=reviewer, before=unattended)
        assert reviewer.seen == [] and not _rows(got)


async def test_a_short_answer_gets_none():
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", reply="should not run")
        got = await _run_once(Path(td), answer=FOUR, reviewer=reviewer)
        assert reviewer.seen == []
        assert not _rows(got)


async def test_never_twice_for_the_same_answer():
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", reply="I agree.")
        got = await _run_once(Path(td), answer=PLAN, reviewer=reviewer, runs=2)
        assert len(_rows(got)) == 1


async def test_the_memory_of_reviewed_answers_is_bounded(monkeypatch):
    monkeypatch.setattr(so, "REMEMBERED_ANSWERS", 1)
    other = PLAN.replace("finish in", "end in")
    with tempfile.TemporaryDirectory() as td:
        got = await _run_once(Path(td), answer=[PLAN, other, PLAN], runs=3,
                              reviewer=_LLM("main", reply="I agree."))
        assert len(_rows(got)) == 3                  # PLAN was forgotten when `other` came in
        assert len(got["engine"]._second_opinions) == 1


async def test_a_crash_leaves_the_run_done_with_one_note():
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", boom=RuntimeError("the model server went away"))
        got = await _run_once(Path(td), answer=PLAN, reviewer=reviewer)
        assert got["session"]["status"] == "done"
        notes = [m["content"] for m in got["messages"] if m["role"] == "note"]
        about = [n for n in notes if "second opinion" in n.lower()]
        assert len(about) == 1, notes
        assert about[0].startswith("The second opinion could not run: ")
        assert "went away" in about[0]
        # the note is composed from the row's own reason, exactly: the web folds it by that
        # (frontend/src/lib/secondOpinion.ts pins the same text)
        assert about[0] == so.failed_notice(_rows(got)[0]["result"])
        assert so.failed_notice("x") == "The second opinion could not run: x"
        assert [r["status"] for r in _rows(got)] == ["error"]    # the row does not read "working…"
        # the note is the second opinion's own: the report's line says "could not run" from its row
        rows = _rows(got)
        note = [m for m in got["messages"] if m["role"] == "note" and m["content"] == about[0]]
        assert note[0]["delegation_id"] == rows[0]["id"]
        assert "went away" in rows[0]["result"]
        assert "verdict" not in json.loads(rows[0]["review_json"])     # no outcome, only its answer
        # the run is done: no "Run failed" in the inbox for the reviewer's crash
        assert not [n for n in got["notifications"] if n.get("title") == "Run failed"], \
            got["notifications"]


async def test_a_reviewer_that_runs_too_long_is_cut_off(monkeypatch):
    monkeypatch.setattr(so, "SECOND_OPINION_TIMEOUT_S", 0.2)
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", reply="late", sleep=5)
        got = await _run_once(Path(td), answer=PLAN, reviewer=reviewer)
        assert got["session"]["status"] == "done"
        about = [m["content"] for m in got["messages"]
                 if m["role"] == "note" and "second opinion" in m["content"].lower()]
        assert len(about) == 1 and about[0].startswith("The second opinion could not run: ")
        assert "took longer than" in about[0]


async def test_a_slow_check_of_the_review_keeps_the_review(monkeypatch):
    """The review's own citation recheck running out of time is not the review timing out."""
    import time as _time
    import glyph.agent.citations as cit
    import glyph.agent.engine as engine_mod
    real = cit.check_citations

    def slow_for_the_review(cites, roots):
        if any("ghost" in c.path for c in cites):
            _time.sleep(1.0)
        return real(cites, roots)
    monkeypatch.setattr(cit, "check_citations", slow_for_the_review)
    monkeypatch.setattr(engine_mod, "CITATION_CHECK_TIMEOUT_S", 0.3)
    with tempfile.TemporaryDirectory() as td:
        got = await _run_once(Path(td), answer=PLAN, reviewer=_LLM("main", reply=REVIEW))
        notes = _review_notes(got)
        assert len(notes) == 1 and "in this review" not in notes[0]["content"]
        assert not [m for m in got["messages"] if "could not run" in (m["content"] or "")]
        assert [r["status"] for r in _rows(got)] == ["done"]


async def test_a_short_review_with_one_invented_reference_is_flagged():
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", reply="The plan misses the caller in `src/nowhere.py:12`.")
        got = await _run_once(Path(td), answer=PLAN, reviewer=reviewer)
        notes = _review_notes(got)
        assert len(notes) == 1
        assert ("Checked 1 file reference in this review: 1 could not be confirmed — "
                "src/nowhere.py:12 (no such file in this project).") in notes[0]["content"]


async def test_quoting_the_answers_invented_citation_is_not_the_reviewers_fault():
    answer = PLAN + " The caller is in `src/ghost.py:12`."
    with tempfile.TemporaryDirectory() as td:
        reviewer = _LLM("main", reply="`src/ghost.py:12` does not exist; the rest holds.")
        got = await _run_once(Path(td), answer=answer, reviewer=reviewer)
        notes = _review_notes(got)
        assert len(notes) == 1 and "Checked" not in notes[0]["content"]


async def test_a_folder_without_parts_is_where_citations_are_checked():
    """No parts, but a working folder: the answer's citations (and the review's) are read there."""
    with tempfile.TemporaryDirectory() as td:
        folder = Path(td) / "api"             # _parts made it; the project records no parts
        answer = PLAN + " And `src/m1.py:400`."
        got = await _run_once(Path(td), answer=answer, reviewer=_LLM("main", reply=REVIEW),
                              parts=False, working_dir=str(folder))
        notes = [m["content"] for m in got["messages"] if m["role"] == "note"]
        assert any(n.startswith("Checked 6 file references in this answer: 1 could not be "
                                "confirmed — `src/m1.py:400` (the file has 20 lines)") for n in notes), notes
        assert any("in this review" in n and "src/ghost.py:12" in n for n in notes)


class _Preview:
    """Stands in for the app-preview tool: its name is what plan mode denies."""
    def __new__(cls):
        from pydantic import BaseModel
        from glyph.tools.base import Tool

        class _A(BaseModel):
            action: str = "status"

        class _P(Tool):
            name = "preview"
            description = "look at the app"
            args_model = _A

            async def run(self, args):
                return {"ok": True}
        return _P()


async def _reviewer_tools(td, *, plan_mode: bool) -> set:
    from glyph.agent.engine import Engine
    names: list = []
    real = Engine._second_opinion_registry

    def spy(self, store, disabled_tools, project_id):
        reg = real(self, store, disabled_tools, project_id)
        names.extend(reg.names())
        return reg

    async def before(e, db):
        if plan_mode:
            await db.set_plan_mode("s1", True)

    from glyph.builtin.tools import FilesTool
    with unittest.mock.patch.object(Engine, "_second_opinion_registry", spy):
        await _run_once(Path(td), answer=PLAN, reviewer=_LLM("main", reply="I agree."),
                        before=before, tools=[_Preview(), FilesTool(), _clarify()])
    return set(names)


async def test_a_plan_mode_reviewer_cannot_start_the_app():
    with tempfile.TemporaryDirectory() as td:
        assert "preview" in await _reviewer_tools(td, plan_mode=False)     # the control
    with tempfile.TemporaryDirectory() as td:
        got = await _reviewer_tools(td, plan_mode=True)
        assert got and "preview" not in got


async def _project_build(td, *, accepted: bool):
    """A project-build tree attempt. The phase resolver is the deterministic plan review: before the
    run the phase is "tree"; after it, "ready" when the review accepted the tree."""
    from glyph.agent.engine import Engine

    async def phase(self, item, store, *, advance=False):
        from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
        has = BlueprintStore(resolve_blueprint_base("", str(store.project_dir), "s1")).has_nodes("s1")
        if has and accepted:
            return "ready", "", False
        return "tree", ("- requirement R1 is not covered" if has else ""), False

    reviewer = _LLM("main", reply="I agree.")
    with unittest.mock.patch.object(Engine, "_project_build_phase", phase):
        got = await _run_once(Path(td), answer="The tree is written.", reviewer=reviewer,
                              writes_tree=True, force_skill="project-build")
    return got, reviewer


async def test_a_rejected_project_build_tree_gets_none():
    with tempfile.TemporaryDirectory() as td:
        got, reviewer = await _project_build(td, accepted=False)
        assert reviewer.seen == []
        assert not _rows(got)


async def test_the_accepted_project_build_tree_gets_one():
    with tempfile.TemporaryDirectory() as td:
        got, reviewer = await _project_build(td, accepted=True)
        assert len(_rows(got)) == 1
        prompt = "\n".join(m.get("content") or "" for m in reviewer.seen[0][0])
        assert "Move the queue into its own module" in prompt


async def test_a_stop_during_the_review_publishes_nothing_and_does_not_start_the_plan():
    box: dict = {}

    async def keep(e, db):
        box["e"] = e

    reviewer = _LLM("main", reply="Everything is wrong in `src/m1.py:3`.",
                    on_call=lambda: box["e"]._stop_sessions.add("s1"))
    with tempfile.TemporaryDirectory() as td:
        got = await _run_once(Path(td), answer="The plan is written.", writes_tree=True,
                              reviewer=reviewer, before=keep, approvals=_Approvals("Yes, start now"))
        notes = [m["content"] for m in got["messages"] if m["role"] == "note"]
        assert notes.count(so.STOPPED_NOTICE) == 1, notes
        rows = _rows(got)
        assert [r["status"] for r in rows] == ["stopped"] and rows[0]["result"] == so.STOPPED_NOTICE
        assert [m["delegation_id"] for m in got["messages"]
                if m["role"] == "note" and m["content"] == so.STOPPED_NOTICE] == [rows[0]["id"]]
        assert not [n for n in notes if "could not run" in n]
        assert not _review_notes(got)
        assert got["started"] == []


# ---- the run's own answer, for whoever reads it back ---------------------------------------------

async def test_an_initiatives_summary_is_the_runs_answer(tmp_path):
    from glyph.improve.finalize import _last_assistant_summary
    from glyph.persistence.db import Database
    db = await Database.connect(str(tmp_path / "f.db"))
    try:
        await db.create_project("p1", "P")
        await db.create_session("s1", "p1", "S")
        await db.add_message("m1", "s1", "assistant", "Built the export.", seq=1)
        await db.add_message("m2", "s1", "assistant", "A sub-agent's report.", seq=2,
                             delegation_id="d1")
        assert await _last_assistant_summary(db, "s1") == "Built the export."
    finally:
        await db.close()


def test_the_own_answer_helper():
    from glyph.persistence.answers import is_own_answer, last_own_answer
    rows = [{"role": "assistant", "content": "a", "seq": 1},
            {"role": "assistant", "content": "b", "seq": 2, "delegation_id": "d"},
            {"role": "note", "content": "c", "seq": 3},
            {"role": "assistant", "content": "", "seq": 4}]
    assert last_own_answer(rows)["content"] == "a"
    assert last_own_answer(rows, nonempty=False)["seq"] == 4
    assert last_own_answer(rows, after_seq=1) is None
    assert not is_own_answer(rows[1]) and not is_own_answer(rows[2])


# ---- the reviewer cannot write --------------------------------------------------------------------

def test_the_reviewers_registry_has_no_writing_tool(tmp_path):
    """Built from every builtin, the shell, the checklist and an MCP-style tool nobody named: what
    is left can read, and nothing else. Absent, not hidden — `find_tool` cannot fetch it back."""
    from glyph.agent.engine import Engine
    from glyph.builtin import builtin_tools
    from glyph.tools.base import Tool, ToolRegistry
    from glyph.tools.checklist import ChecklistTool
    from glyph.tools.shell import ShellTool

    from pydantic import BaseModel

    class _Args(BaseModel):
        path: str = ""

    class _McpWrite(Tool):
        name = "someserver__write_file"
        description = "writes"
        args_model = _Args

        async def run(self, args):
            return {"ok": True}

    def factory(store=None, disabled=None):
        tools = [ShellTool(), ChecklistTool(), _McpWrite()] + [f() for _m, f in builtin_tools()]
        return ToolRegistry([t for t in tools if t.name not in (disabled or set())])

    e = Engine.__new__(Engine)
    e.registry_factory = factory
    reg = e._second_opinion_registry(None, set(), "p1")
    names = set(reg.names())
    for writer in ("shell", "python", "task_write", "task_decompose", "component_write", "delegate",
                   "clarify", "checklist", "escalate", "brief", "scope_set", "req_add",
                   "plan_project", "someserver__write_file"):
        assert writer not in names, writer
    assert {"files", "code_search", "find_tool"} <= names
    assert reg.get("files").read_only is True
    assert names <= so.READS


def test_removing_a_tool_changes_the_revision_shown_or_hidden():
    """find_tool lists the hidden tools, so taking a hidden one out changes what the run is told."""
    from glyph.tools.base import ToolRegistry
    from glyph.tools.checklist import ChecklistTool
    from glyph.tools.shell import ShellTool
    reg = ToolRegistry([ShellTool(), ChecklistTool()], core={"shell"})
    before = reg.revision
    reg.remove("checklist")                          # hidden
    assert reg.revision == before + 1 and reg.get("checklist") is None and reg.hidden() == []
    reg.remove("shell")                              # shown
    assert reg.revision == before + 2 and reg.names() == []
    reg.remove("shell")                              # already gone: nothing changed
    assert reg.revision == before + 2


# ---- a review that reaches its deadline -----------------------------------------------------------
# Seen 2026-10-15 (session 853dc2c5): 55 read-only calls over ten minutes, checking far more than the
# five claims it was asked for, then cut off at the bound with nothing written — the person got only
# "it took longer than 600 seconds". Shortly before the bound it is now told to stop and write what
# it has, in one turn with no tools, and that partial verdict is labelled as exactly that.

class _Investigator:
    """A reviewer that keeps reading while it has tools, and answers `final` in a turn with none."""

    def __init__(self, final="", final_boom=None, step_s=0.1, final_tool=False):
        self.model = "main"
        self.final = final
        self.final_boom = final_boom
        self.final_tool = final_tool
        self.step_s = step_s
        self.seen: list = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        names = [t.get("function", t).get("name") for t in (tools or [])]
        self.seen.append((messages, names))
        if not tools:
            if self.final_boom:
                raise self.final_boom
            if self.final_tool:
                return AssistantTurn("", [ToolCall("late", "files", '{"action": "list", "path": "."}')])
            return AssistantTurn(self.final, [])
        await asyncio.sleep(self.step_s)
        n = len(self.seen)
        return AssistantTurn("", [ToolCall(f"c{n}", "files", json.dumps(
            {"action": "read", "path": f"src/m{n % 5 + 1}.py", "start_line": n}))])


PARTIAL = ("Claim 1 holds: `src/m1.py:3`. Claim 2 holds: `src/m2.py:4`. I did not reach the "
           "other three.\nCHECKED: 2 of 5\nVERDICT: holds")


async def _deadline_run(td, reviewer, monkeypatch, bound=1.5):
    from glyph.builtin.tools import FilesTool
    monkeypatch.setattr(so, "SECOND_OPINION_TIMEOUT_S", bound)
    return await _run_once(Path(td), answer=PLAN, reviewer=reviewer,
                           tools=[FilesTool(), _clarify()])


def test_the_checked_line_is_read_and_taken_out():
    assert so.parse_checked("a\nCHECKED: 2 of 5\nVERDICT: holds") == (2, "a\nVERDICT: holds")
    assert so.parse_checked("a\n**Checked:** 3 of 5\nVERDICT: problems") == (3, "a\nVERDICT: problems")
    assert so.parse_checked("a\nVERDICT: holds") == (None, "a\nVERDICT: holds")
    assert so.parse_checked("CHECKED: 9 of 5") == (None, "CHECKED: 9 of 5")     # not a count of five


def test_the_partial_note_says_what_was_checked_and_that_it_is_not_a_full_review():
    note = so.partial_note(2)
    assert "2 of the 5 claims" in note and "time limit" in note and "not a full review" in note
    assert "not a full review" in so.partial_note(None) and "of the 5" not in so.partial_note(None)


async def test_a_review_near_its_deadline_writes_a_labelled_partial_verdict(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        reviewer = _Investigator(final=PARTIAL)
        got = await _deadline_run(td, reviewer, monkeypatch)
        # it investigated with tools, and then answered in ONE turn with none, told to stop
        assert "files" in reviewer.seen[0][1]
        assert reviewer.seen[-1][1] == []
        assert [names for _m, names in reviewer.seen].count([]) == 1
        assert so.WRAP_UP in (reviewer.seen[-1][0][-1].get("content") or "")
        rows = _rows(got)
        assert [r["status"] for r in rows] == ["done"]
        notes = _review_notes(got)
        assert len(notes) == 1 and notes[0]["delegation_id"] == rows[0]["id"]
        text = notes[0]["content"]
        assert so.partial_note(2) in text
        assert "CHECKED" not in text and "Stopped by user" not in text
        assert "Claim 2 holds" in text
        # never read as a full review: its `holds` is not a pass, and the label stands beside it
        review = json.loads(rows[0]["review_json"])
        assert review["verdict"] == ""
        assert so.partial_note(2) in review["warning"]
        assert not [m for m in got["messages"] if "could not run" in (m["content"] or "")]
        assert got["session"]["status"] == "done"


async def test_a_partial_review_that_found_problems_says_so(monkeypatch):
    final = "Claim 1 is refuted: `src/m1.py:3` reads otherwise.\nCHECKED: 1 of 5\nVERDICT: problems"
    with tempfile.TemporaryDirectory() as td:
        got = await _deadline_run(td, _Investigator(final=final), monkeypatch)
        review = json.loads(_rows(got)[0]["review_json"])
        assert review["verdict"] == "problems"
        assert so.partial_note(1) in review["warning"]


async def test_a_partial_review_that_gives_no_count_is_still_labelled(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        got = await _deadline_run(td, _Investigator(final="Claim 1 holds: `src/m1.py:3`.\nVERDICT: unsure"),
                                  monkeypatch)
        text = _review_notes(got)[0]["content"]
        assert so.partial_note(None) in text


@pytest.mark.parametrize("kw", [{"final_boom": RuntimeError("the model server went away")},
                                {"final_tool": True},
                                {"final": ""}])
async def test_a_final_turn_that_fails_keeps_todays_notice(monkeypatch, kw):
    with tempfile.TemporaryDirectory() as td:
        got = await _deadline_run(td, _Investigator(**kw), monkeypatch)
        about = [m["content"] for m in got["messages"]
                 if m["role"] == "note" and "second opinion" in m["content"].lower()]
        assert about == [so.failed_notice("it took longer than 1.5 seconds")], about
        assert [r["status"] for r in _rows(got)] == ["error"]
        assert not _review_notes(got)
