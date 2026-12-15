"""Running a benchmark: clone, ask, answer prompts by a fixed policy, wait, collect from the DB.

The Glyph API is an in-process fake (httpx.MockTransport) whose handler scripts the session's status
and its pending prompts in a real scratch-schema database; `Scratch` is a fake with the same methods.
Git runs on throwaway repositories under tmp_path.
"""
import asyncio
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import httpx
import pytest

from glyph.bench import run as runmod
from glyph.bench.definition import Benchmark
from glyph.bench.run import Condition, Setup, prepare_work, run_benchmark, run_once
from glyph.bench.source import SourcePart, SourceProject
from tests.backend.bench_fixtures import SENTINEL, build_source_db, git, make_repo

PROMPT = "Explain the thing. Change nothing."


def _bench(tmp_path, **kw) -> Benchmark:
    base = dict(id="b1", title="Test bench", source="repo", prompt=PROMPT,
                clarify_answer="Decide yourself.", n=3, max_minutes=45, think=True, verify=True,
                sheet_file=None, sheet_sections=(), path=tmp_path / "b.toml")
    base.update(kw)
    return Benchmark(**base)


# ---- the fakes -----------------------------------------------------------------------------------

class FakeScratch:
    """Same surface as glyph.bench.scratch.Scratch; the schema is the real one."""
    made: list = []

    def __init__(self, spec, on_stop=None):
        self.spec = spec
        self.on_stop = on_stop
        self.stopped = 0
        self.prepared = None
        FakeScratch.made.append(self)

    @property
    def db_path(self) -> Path:
        return Path(self.spec.root) / "glyph.db"

    @property
    def base_url(self) -> str:
        return "http://scratch.invalid"

    async def prepare(self, model_rows, timeout=90, effort_calibration=None):
        from glyph.persistence.db import Database
        Path(self.spec.root).mkdir(parents=True, exist_ok=True)
        db = await Database.connect(str(self.db_path))
        await db.close()
        self.prepared = dict(model_rows)
        self.effort_calibration = dict(effort_calibration or {})

    async def stop(self, timeout=30):
        self.stopped += 1
        if self.on_stop:
            self.on_stop(self)


class FakeGlyph:
    """The scratch's HTTP API. Each GET /pending applies the next scripted step to the database:
    {"status": str, "queue": bool, "open": [prompt…], "close": [ids], "messages": [(role, text)]}."""

    def __init__(self, steps, scratches, before_task_messages=()):
        self.steps = list(steps)
        self.i = 0
        self.calls: list[tuple[str, str, dict | None]] = []
        self.open: dict[str, dict] = {}
        self.scratches = scratches
        self.sid = "sess" + uuid.uuid4().hex[:6]
        self.before = list(before_task_messages)
        self.seq = 0

    def _db(self):
        return sqlite3.connect(self.scratches[-1].db_path)

    def _msg(self, con, role, content, delegation_id=None):
        self.seq += 1
        con.execute("INSERT INTO messages (id, session_id, role, content, seq, delegation_id) "
                    "VALUES (?,?,?,?,?,?)",
                    (uuid.uuid4().hex, self.sid, role, content, self.seq, delegation_id))

    def _apply(self, step):
        con = self._db()
        try:
            if step.get("status"):
                con.execute("UPDATE sessions SET status=? WHERE id=?", (step["status"], self.sid))
            if step.get("queue") is False:
                con.execute("DELETE FROM queue_item WHERE session_id=?", (self.sid,))
            for role, content in step.get("messages", ()):
                self._msg(con, role, content)
            for role, content in step.get("sub_messages", ()):
                self._msg(con, role, content, delegation_id="d1")
            con.commit()
        finally:
            con.close()
        for p in step.get("open", ()):
            self.open[p["id"]] = {**p, "session_id": self.sid}
        for pid in step.get("close", ()):
            self.open.pop(pid, None)

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        path = request.url.path
        self.calls.append((request.method, path, body))
        if request.method == "POST" and path == "/api/projects":
            return httpx.Response(200, json={"id": "proj1", **body})
        if request.method == "PATCH" and path.startswith("/api/projects/"):
            return httpx.Response(200, json={"ok": True})
        if request.method == "POST" and path == "/api/projects/proj1/parts":
            return httpx.Response(200, json={"ok": True, "part": {"id": "part-" + body["name"]}})
        if request.method == "POST" and path == "/api/projects/proj1/sessions":
            con = self._db()
            try:
                con.execute("INSERT INTO sessions (id, project_id, title, status) VALUES (?,?,?,?)",
                            (self.sid, "proj1", body["title"], "idle"))
                for role, content in self.before:
                    self._msg(con, role, content)
                con.commit()
            finally:
                con.close()
            return httpx.Response(200, json={"id": self.sid})
        if request.method == "POST" and path == f"/api/sessions/{self.sid}/tasks":
            con = self._db()
            try:
                con.execute("UPDATE sessions SET status='queued' WHERE id=?", (self.sid,))
                con.execute("INSERT INTO queue_item (session_id, project_id, position) "
                            "VALUES (?, 'proj1', 1)", (self.sid,))
                self._msg(con, "user", body["text"])
                con.commit()
            finally:
                con.close()
            return httpx.Response(200, json={"ok": True})
        if request.method == "GET" and path == f"/api/sessions/{self.sid}/pending":
            if self.i < len(self.steps):
                self._apply(self.steps[self.i])
                self.i += 1
            return httpx.Response(200, json={"pending": list(self.open.values())})
        if request.method == "POST" and path.split("/")[2] in (
                "clarify", "approvals", "passwords", "escalations", "blocked-tasks"):
            return httpx.Response(200, json={"ok": True})
        if request.method == "POST" and path == f"/api/sessions/{self.sid}/stop":
            con = self._db()
            try:
                con.execute("UPDATE sessions SET status='stopped' WHERE id=?", (self.sid,))
                con.commit()
            finally:
                con.close()
            return httpx.Response(200, json={"ok": True})
        raise AssertionError(f"the runner asked the API for something it must not: "
                             f"{request.method} {path}")


def _world(tmp_path, steps, *, before=(), on_stop=None, bench=None, repo_files=None):
    """A repo project, a fake scratch factory and a fake API, wired together."""
    code = make_repo(tmp_path / "code", {"backend/glyph/x.py": "x = 1\n"})
    repo = make_repo(tmp_path / "src-repo", repo_files or {"index.html": "<h1>hi</h1>\n"})
    project = SourceProject(name="site", root_dir=str(repo), parts=[])
    scratches: list[FakeScratch] = []

    def factory(spec):
        s = FakeScratch(spec, on_stop=on_stop)
        scratches.append(s)
        return s
    fake = FakeGlyph(steps, scratches, before)
    http = httpx.AsyncClient(transport=httpx.MockTransport(fake.handler),
                             base_url="http://scratch.invalid")
    setup = Setup(project=project, model_rows={"llm_model": "m", "llm_utility_model": "u",
                                               "llm_model_servers": json.dumps(
                                                   [{"id": "primary", "name": "P"}])},
                  python=Path(sys.executable), port=8799, scratch_factory=factory)
    return dict(bench=bench or _bench(tmp_path), cond=Condition("c1", code), setup=setup,
                http=http, fake=fake, scratches=scratches, out=tmp_path / "out", repo=repo)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    async def sleep(self, s):
        self.t += s


async def _run(w, **kw):
    clock = Clock()
    return await run_once(w["bench"], w["cond"], 0, out=w["out"], setup=w["setup"], http=w["http"],
                          clock=clock, sleep=clock.sleep, **kw)


def _posts(fake, prefix):
    return [(p, b) for m, p, b in fake.calls if m == "POST" and p.startswith(prefix)]


# ---- prompts -------------------------------------------------------------------------------------

async def test_clarify_is_answered_with_the_configured_answer_once(tmp_path):
    clarify = {"id": "c1", "type": "clarify_requested", "question": "Which repo?", "options": []}
    w = _world(tmp_path, [
        {"status": "running", "open": [clarify]},
        {},                                  # still listed on the next poll: answered only once
        {"close": ["c1"], "messages": [("assistant", "the answer")]},
        {"status": "done", "queue": False},
    ])
    rec = await _run(w)
    assert _posts(w["fake"], "/api/clarify/") == [("/api/clarify/c1", {"answer": "Decide yourself."})]
    assert rec.prompts == [{"type": "clarify_requested", "answered_with": {"answer": "Decide yourself."},
                            "question": "Which repo?"}]
    assert rec.status == "done" and rec.timed_out is False
    assert w["scratches"][-1].stopped >= 1


async def test_other_prompts_get_the_fixed_policy_and_are_recorded(tmp_path):
    w = _world(tmp_path, [
        {"status": "running", "open": [
            {"id": "a1", "type": "approval_requested", "command": "rm -rf x"},
            {"id": "p1", "type": "password_requested", "prompt": "sudo password"},
            {"id": "e1", "type": "verify_escalation", "reason": "failed twice"},
            {"id": "b1", "type": "blocked_task", "task_id": "t1", "reason": "stuck"},
            {"id": "x1", "type": "something_new", "text": "?"}]},
        {"close": ["a1", "p1", "e1", "b1", "x1"], "status": "done", "queue": False},
    ])
    rec = await _run(w)
    fake = w["fake"]
    assert _posts(fake, "/api/approvals/") == [("/api/approvals/a1", {"approved": False})]
    assert _posts(fake, "/api/passwords/") == [("/api/passwords/p1", {"password": ""})]
    assert _posts(fake, "/api/escalations/") == [("/api/escalations/e1", {"decision": "stop"})]
    assert _posts(fake, "/api/blocked-tasks/") == [("/api/blocked-tasks/b1", {"action": "skip"})]
    assert rec.prompts == [
        {"type": "approval_requested", "answered_with": {"approved": False}},
        {"type": "password_requested", "answered_with": {"password": ""}},
        {"type": "verify_escalation", "answered_with": {"decision": "stop"}},
        {"type": "blocked_task", "answered_with": {"action": "skip"}},
        {"type": "something_new", "answered_with": None},
    ]
    assert "rm -rf" not in json.dumps(rec.prompts)


async def test_a_run_that_never_ends_is_stopped_at_max_minutes_and_says_so(tmp_path):
    w = _world(tmp_path, [{"status": "running"}], bench=_bench(tmp_path, max_minutes=1))
    rec = await _run(w)
    assert rec.timed_out is True
    assert (f"/api/sessions/{w['fake'].sid}/stop", None) in _posts(w["fake"], "/api/sessions/")
    polls = [c for c in w["fake"].calls if c[0] == "GET"]
    assert 10 <= len(polls) <= 14, "every 5 s for one minute, then stopped"
    assert rec.status == "stopped"


async def test_a_run_faster_than_one_poll_still_ends(tmp_path):
    """Queued → running → done between two polls: the session never reads as active, but it has
    left `idle` and no queue row remains — it is finished, not waited on for 45 minutes."""
    w = _world(tmp_path, [{"status": "done", "queue": False, "messages": [("assistant", "ok")]}])
    rec = await _run(w)
    assert rec.timed_out is False and rec.status == "done"


# ---- collection ----------------------------------------------------------------------------------

async def test_the_answer_is_the_longest_assistant_or_thought_row_after_the_task_and_says_so(tmp_path):
    w = _world(tmp_path, [
        {"status": "running", "messages": [("assistant", "short"), ("thought", "the long answer " * 5),
                                           ("tool", "x" * 500), ("note", "y" * 400),
                                           ("assistant", "")]},
        {"status": "done", "queue": False},
    ], before=[("assistant", "z" * 900)])
    rec = await _run(w)
    assert rec.answer == "the long answer " * 5
    assert rec.answer_role == "thought"
    assert [(c["role"], c["chars"]) for c in rec.answer_candidates] == [
        ("assistant", 5), ("thought", 80)]
    assert "longest" in rec.answer_pick and "after the task" in rec.answer_pick


async def test_a_sub_agents_report_is_never_the_answer(tmp_path):
    """Sub-agents write into the SAME session, told apart by `delegation_id`. A per-repository
    report longer than the orchestrator's synthesis was picked as the run's answer (review I1).
    UI-only rows (note, learned, lead, summary, behaviour) never are either."""
    final = "The orchestrator's answer: " + "x" * 104
    w = _world(tmp_path, [
        {"status": "running",
         "sub_messages": [("assistant", "per-repo report " * 42), ("thought", "sub thinking " * 44)],
         "messages": [("note", "n" * 900), ("learned", "l" * 900), ("lead", "d" * 900),
                      ("summary", "s" * 900), ("behaviour", "b" * 900), ("assistant", final)]},
        {"status": "done", "queue": False},
    ])
    rec = await _run(w)
    assert rec.answer == final
    assert rec.answer_role == "assistant"
    assert [c["role"] for c in rec.answer_candidates] == ["assistant"]
    assert rec.answer_excluded_sub_agent_rows == 2
    assert "sub-agent" in rec.answer_pick


async def test_a_cancelled_run_still_stops_its_scratch(tmp_path):
    """Ctrl-C (or the runner's SIGTERM handler) cancels the run mid-poll; the scratch must be
    stopped all the same (review M6)."""
    w = _world(tmp_path, [{"status": "running"}] * 50)
    polls = 0

    async def sleep(_s):
        nonlocal polls
        polls += 1
        if polls == 3:
            raise asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await run_once(w["bench"], w["cond"], 0, out=w["out"], setup=w["setup"], http=w["http"],
                       sleep=sleep)
    assert w["scratches"][-1].stopped == 1


async def test_the_scratch_is_given_a_deadline_of_its_own(tmp_path):
    import time as _t
    w = _world(tmp_path, [{"status": "done", "queue": False, "messages": [("assistant", "a")]}],
               bench=_bench(tmp_path, max_minutes=10))
    before = _t.time()
    await _run(w)
    spec = w["scratches"][-1].spec
    assert before + 600 < spec.deadline <= _t.time() + 600 + runmod.DEADLINE_MARGIN_S + 1
    assert spec.allow_docker is False


def test_reading_a_source_never_writes_its_index(tmp_path):
    """`git status` refreshes the index opportunistically — a write, under index.lock, in a
    checkout the runner promises only to read (review M1)."""
    import os as _os
    import time as _t
    src = make_repo(tmp_path / "src")
    index = src / ".git" / "index"
    old = _t.time() - 3600
    _os.utime(src / "README.md", (old, old))     # stat info the index no longer matches
    before = (index.read_bytes(), index.stat().st_mtime_ns)
    prepare_work(SourceProject(name="p", root_dir=str(src)), tmp_path / "work")
    runmod.commit_state(src)
    assert (index.read_bytes(), index.stat().st_mtime_ns) == before


async def test_collection_reads_the_db_after_the_stop_not_a_file(tmp_path):
    """The final rows are written as the server shuts down; an answer read before the stop, or from
    anything but the database, would miss them."""
    def flush_at_stop(scratch):
        con = sqlite3.connect(scratch.db_path)
        try:
            sid = con.execute("SELECT id FROM sessions").fetchone()[0]
            con.execute("INSERT INTO messages (id, session_id, role, content, seq) "
                        "VALUES ('last', ?, 'assistant', ?, 999)", (sid, "the final answer " * 10))
            con.execute("INSERT INTO turn_metric (id, session_id, delegation_id) VALUES ('t1', ?, NULL)",
                        (sid,))
            con.execute("INSERT INTO turn_metric (id, session_id, delegation_id) VALUES ('t2', ?, 'd')",
                        (sid,))
            con.execute("INSERT INTO tool_events (id, session_id, tool) VALUES ('e1', ?, 'shell')", (sid,))
            con.execute("INSERT INTO delegation (id, session_id, task) VALUES ('d', ?, 'look')", (sid,))
            con.commit()
        finally:
            con.close()
    w = _world(tmp_path, [{"status": "running", "messages": [("assistant", "partial")]},
                          {"status": "done", "queue": False}], on_stop=flush_at_stop)
    rec = await _run(w)
    assert rec.answer == "the final answer " * 10
    assert (rec.turns, rec.calls, rec.sub_agents) == (1, 1, 1)


async def test_the_record_says_what_ran_and_on_what(tmp_path):
    w = _world(tmp_path, [{"status": "done", "queue": False, "messages": [("assistant", "a")]}])
    rec = await _run(w)
    assert rec.code_commit == git(w["cond"].code, "rev-parse", "HEAD")
    assert rec.code_dirty is False
    assert rec.model_summary == {"model": "m", "utility_model": "u", "servers": ["primary"]}
    assert rec.parts[0]["source_commit"] == git(w["repo"], "rev-parse", "HEAD")
    assert rec.parts[0]["source_dirty"] is False
    assert rec.condition == "c1" and rec.index == 0 and rec.benchmark == "b1"
    assert w["scratches"][-1].prepared["llm_model"] == "m"


async def test_the_scratch_is_stopped_when_the_api_fails(tmp_path):
    w = _world(tmp_path, [])

    def broken(request):
        return httpx.Response(500, json={"error": "boom"})
    w["http"] = httpx.AsyncClient(transport=httpx.MockTransport(broken), base_url="http://x")
    with pytest.raises(Exception):
        await _run(w)
    assert w["scratches"][-1].stopped >= 1


# ---- the work copies -----------------------------------------------------------------------------

def test_clones_cannot_push_back(tmp_path):
    bare = tmp_path / "origin.git"
    bare.mkdir()
    git(bare, "init", "-q", "--bare", "-b", "main")
    src = make_repo(tmp_path / "src", origin=str(bare))
    git(src, "push", "-q", "origin", "main")
    before_src = git(src, "for-each-ref")
    before_bare = git(bare, "for-each-ref")
    copies = prepare_work(SourceProject(name="p", root_dir=str(src)), tmp_path / "work")
    clone = Path(copies[0].dest)
    assert git(clone, "remote", "get-url", "origin") == str(bare)
    (clone / "new.txt").write_text("x")
    git(clone, "add", "-A")
    git(clone, "-c", "user.name=t", "-c", "user.email=t@x", "commit", "-q", "-m", "change")
    for args in (("push",), ("push", "origin", "main"), ("push", "origin", "HEAD:refs/heads/other")):
        r = subprocess.run(["git", *args], cwd=clone, capture_output=True)
        assert r.returncode != 0, args
    assert git(src, "for-each-ref") == before_src
    assert git(bare, "for-each-ref") == before_bare


def test_a_clone_without_an_origin_has_none(tmp_path):
    src = make_repo(tmp_path / "src")
    copies = prepare_work(SourceProject(name="p", root_dir=str(src)), tmp_path / "work")
    r = subprocess.run(["git", "remote", "get-url", "origin"], cwd=copies[0].dest,
                                     capture_output=True)
    assert r.returncode != 0, "a source without an origin gives a clone without one"
    assert subprocess.run(["git", "push"], cwd=copies[0].dest, capture_output=True).returncode != 0


def test_a_dirty_source_is_recorded_not_hidden(tmp_path):
    src = make_repo(tmp_path / "src")
    (src / "README.md").write_text("changed but not committed\n")
    copies = prepare_work(SourceProject(name="p", root_dir=str(src)), tmp_path / "work")
    assert copies[0].source_dirty is True
    assert copies[0].source_commit == git(src, "rev-parse", "HEAD")
    assert (Path(copies[0].dest) / "README.md").read_text() == "hello\n", "the clone is the commit"


def test_a_part_that_is_not_a_repository_is_refused_with_the_reason(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(runmod.WorkError, match="not a git repository"):
        prepare_work(SourceProject(name="p", root_dir=str(tmp_path),
                                   parts=[SourcePart("plain", str(plain))]), tmp_path / "work")


def test_parts_keep_their_place_under_the_project_root(tmp_path):
    root = tmp_path / "solution"
    api = make_repo(root / "api")
    web = make_repo(root / "sub" / "web")
    other = make_repo(tmp_path / "elsewhere" / "tools")
    project = SourceProject(name="p", root_dir=str(root), parts=[
        SourcePart("api", str(api), is_default=True), SourcePart("web", str(web)),
        SourcePart("tools", str(other))])
    copies = prepare_work(project, tmp_path / "work")
    assert [Path(c.dest).relative_to(tmp_path / "work").as_posix() for c in copies] == [
        "api", "sub/web", "tools"]
    assert [c.is_default for c in copies] == [True, False, False]


# ---- many runs -----------------------------------------------------------------------------------

def _fake_run(calls):
    async def fake(bench, cond, index, *, out, setup, **kw):
        calls.append((cond.name, str(cond.code), index))
        return runmod.RunRecord(run_id=uuid.uuid4().hex[:12], benchmark=bench.id,
                                condition=cond.name, index=index)
    return fake


async def test_resume_skips_finished_runs(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "runs.jsonl").write_text(json.dumps({"run_id": "r0", "benchmark": "b1",
                                                "condition": "a", "index": 0}) + "\n")
    calls = []
    conds = [Condition("a", tmp_path / "ca"), Condition("b", tmp_path / "cb")]
    await run_benchmark(_bench(tmp_path), conds, 2, out, setup=None, run=_fake_run(calls))
    assert [(c, i) for c, _, i in calls] == [("b", 0), ("a", 1), ("b", 1)]
    lines = [json.loads(x) for x in (out / "runs.jsonl").read_text().splitlines()]
    assert [(r["condition"], r["index"]) for r in lines] == [("a", 0), ("b", 0), ("a", 1), ("b", 1)]
    calls.clear()
    await run_benchmark(_bench(tmp_path), conds, 2, out, setup=None, run=_fake_run(calls))
    assert calls == []


async def test_a_resume_of_another_benchmark_is_refused(tmp_path):
    out = tmp_path / "out"
    calls = []
    await run_benchmark(_bench(tmp_path), [Condition("a", tmp_path)], 1, out, setup=None,
                        run=_fake_run(calls))
    with pytest.raises(runmod.RunError, match="b1"):
        await run_benchmark(_bench(tmp_path, id="other"), [Condition("a", tmp_path)], 1, out,
                            setup=None, run=_fake_run(calls))


async def test_calibrate_runs_one_code_as_two_blind_conditions(tmp_path):
    calls = []
    code = tmp_path / "code"
    await run_benchmark(_bench(tmp_path), [Condition("master", code)], 3, tmp_path / "out",
                        calibrate=True, setup=None, run=_fake_run(calls))
    assert sorted(calls) == sorted([(n, str(code), i) for n in ("A", "A′") for i in range(3)])
    meta = json.loads((tmp_path / "out" / "benchmark.json").read_text())
    assert meta["calibrate"] is True
    assert meta["conditions"] == [{"name": "A", "code": str(code), "from": "master"},
                                  {"name": "A′", "code": str(code), "from": "master"}]
    with pytest.raises(runmod.RunError, match="exactly one"):
        await run_benchmark(_bench(tmp_path), [Condition("a", code), Condition("b", code)], 1,
                            tmp_path / "out2", calibrate=True, setup=None, run=_fake_run(calls))


async def test_work_paths_carry_no_condition_or_run_id(tmp_path):
    recs = []
    for name in ("master-cond", "feat-x-cond"):
        w = _world(tmp_path / name, [{"status": "done", "queue": False,
                                      "messages": [("assistant", "a")]}])
        w["cond"] = Condition(name, w["cond"].code)
        recs.append(await _run(w))
    for rec in recs:
        for path in (rec.work_root, rec.scratch_root):
            tail = Path(path).name
            assert len(tail) == 8 and all(c in "0123456789abcdef" for c in tail)
            assert rec.condition not in path.split("/out/")[-1]
            assert rec.run_id not in path and rec.session_id not in path
        assert Path(rec.work_root).parent.name == "work"
    assert recs[0].work_root != recs[1].work_root


# ---- the command line ----------------------------------------------------------------------------

def _cli_world(tmp_path):
    src_db = tmp_path / "source.db"
    build_source_db(src_db)
    repo = make_repo(tmp_path / "repo")
    code = make_repo(tmp_path / "code", {"backend/glyph/__init__.py": ""})
    (tmp_path / "b.md").write_text("# B\n\n## Scoring sheet\n\nscore it\n\n## Results\n")
    toml = tmp_path / "b.toml"
    toml.write_text('id = "b"\ntitle = "B"\nsource = "repo"\nprompt = "p"\nclarify_answer = "c"\n'
                    'sheet_file = "b.md"\nsheet_sections = ["Scoring sheet"]\n')
    return src_db, repo, code, toml


def test_missing_keys_are_refused_by_id_unless_allowed(tmp_path, monkeypatch, capsys):
    from glyph.bench import __main__ as cli
    src_db, repo, code, toml = _cli_world(tmp_path)
    started = []

    async def fake_run_benchmark(bench, conditions, n, out, calibrate=False, *, setup, **kw):
        started.append((bench.id, [c.name for c in conditions], n, setup.port))
        for value in setup.model_rows.values():
            assert SENTINEL not in value
        return []
    monkeypatch.setattr(cli, "run_benchmark", fake_run_benchmark)
    argv = ["run", str(toml), "--condition", f"x={code}", "--repo", str(repo),
            "--source-db", str(src_db), "--out", str(tmp_path / "out"), "--port", "8799"]

    monkeypatch.setenv("GLYPH_API_KEYS", json.dumps({"primary": "k"}))
    assert cli.main(argv) == 2
    err = capsys.readouterr().err
    assert "mac" in err and SENTINEL not in err
    assert started == []

    assert cli.main(argv + ["--allow-missing-keys"]) == 0
    assert started == [("b", ["x"], 3, 8799)]

    monkeypatch.setenv("GLYPH_API_KEYS", json.dumps({"primary": "k", "mac": "k2"}))
    assert cli.main(argv) == 0

    monkeypatch.delenv("GLYPH_API_KEYS")
    assert cli.main(argv) == 2
    err = capsys.readouterr().err
    assert "primary" in err and "mac" in err


def test_the_cli_refuses_the_persons_port_and_a_missing_source_db(tmp_path, monkeypatch, capsys):
    from glyph.bench import __main__ as cli
    src_db, repo, code, toml = _cli_world(tmp_path)
    monkeypatch.setattr(cli, "run_benchmark", lambda *a, **k: pytest.fail("must not run"))
    base = ["run", str(toml), "--condition", f"x={code}", "--repo", str(repo),
            "--out", str(tmp_path / "out"), "--allow-missing-keys"]
    with pytest.raises(SystemExit):
        cli.main(base + ["--port", "8799"])              # --source-db is required
    assert cli.main(base + ["--source-db", str(src_db), "--port", "8765"]) == 2
    assert "8765" in capsys.readouterr().err
    assert cli.main(base + ["--source-db", str(tmp_path / "nope.db"), "--port", "8799"]) == 2


# ---- end to end: a real scratch Glyph, a stub model ----------------------------------------------

@pytest.mark.slow
def test_a_real_run_on_a_scratch_glyph_with_a_stub_model(tmp_path, monkeypatch):
    """The whole command against the code in this worktree: a scratch boots, the task reaches the
    (stub) model with the key from GLYPH_API_KEYS, the answer is collected from the scratch
    database — and no secret of the source database appears anywhere the runner wrote."""
    from glyph.bench import __main__ as cli
    from tests.backend.bench_fixtures import StubModelServer
    from tests.backend.test_bench_scratch import WORKTREE, free_port

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    answer = "STUB ANSWER: the site promises nothing the code does not keep."
    with StubModelServer(reply=lambda req: answer) as stub:
        src_db = tmp_path / "source.db"
        build_source_db(src_db, base_url=stub.base_url, model="stub-model")
        repo = make_repo(tmp_path / "site", {"index.html": "<h1>hi</h1>\n"})
        (tmp_path / "b.md").write_text("# B\n\n## Scoring sheet\n\nscore it\n\n## Results\n")
        toml = tmp_path / "b.toml"
        toml.write_text('id = "e2e"\ntitle = "End to end"\nsource = "repo"\n'
                        f'prompt = "{PROMPT}"\nclarify_answer = "c"\nmax_minutes = 1.5\n'
                        'sheet_file = "b.md"\nsheet_sections = ["Scoring sheet"]\n')
        monkeypatch.setenv("GLYPH_API_KEYS", json.dumps({"primary": "STUBKEY-1", "mac": "k2"}))
        out = tmp_path / "out"
        rc = cli.main(["run", str(toml), "--condition", f"here={WORKTREE}", "--repo", str(repo),
                       "--source-db", str(src_db), "--out", str(out), "--n", "1",
                       "--port", str(free_port())])
        assert rc == 0
        chats = [r for r in stub.requests if r["path"].endswith("/chat/completions")]
    assert chats, "the scratch called the stub model"
    assert {r["auth"] for r in chats} == {"Bearer STUBKEY-1"}
    recs = [json.loads(x) for x in (out / "runs.jsonl").read_text().splitlines()]
    assert len(recs) == 1
    rec = recs[0]
    assert rec["timed_out"] is False, rec
    assert rec["answer"] == answer
    assert rec["answer_role"] in ("assistant", "thought")
    assert rec["status"] == "done"
    assert rec["turns"] and rec["turns"] >= 1
    hits = [str(p) for p in out.rglob("*") if p.is_file() and not p.is_symlink()
            and (SENTINEL.encode() in p.read_bytes() or b"STUBKEY-1" in p.read_bytes())]
    assert hits == []


@pytest.mark.slow
def test_a_real_clarify_is_answered_through_the_real_endpoint(tmp_path, monkeypatch):
    """The stub model asks a question with the real `clarify` tool; the runner answers it through
    the scratch's real /api/clarify endpoint, and the model's next turn sees that answer."""
    from glyph.bench import __main__ as cli
    from tests.backend.bench_fixtures import StubModelServer
    from tests.backend.test_bench_scratch import WORKTREE, free_port

    monkeypatch.setenv("HOME", str(tmp_path))
    clarify_answer = "Decide yourself; assume the default."

    def reply(req):
        names = [t.get("function", {}).get("name") for t in req.get("tools") or []]
        tool_msgs = [m for m in req["messages"] if m.get("role") == "tool"]
        if tool_msgs:
            return "FINAL, having been told: " + str(tool_msgs[-1].get("content"))
        if "clarify" in names:
            return ("clarify", {"question": "Which page matters most?"})
        return "plain"
    with StubModelServer(reply=reply) as stub:
        src_db = tmp_path / "source.db"
        build_source_db(src_db, base_url=stub.base_url, model="stub-model")
        repo = make_repo(tmp_path / "site")
        (tmp_path / "b.md").write_text("# B\n\n## Scoring sheet\n\nscore it\n")
        toml = tmp_path / "b.toml"
        toml.write_text('id = "e2e"\ntitle = "End to end"\nsource = "repo"\n'
                        f'prompt = "{PROMPT}"\nclarify_answer = "{clarify_answer}"\n'
                        'max_minutes = 1.5\nsheet_file = "b.md"\nsheet_sections = ["Scoring sheet"]\n')
        monkeypatch.delenv("GLYPH_API_KEYS", raising=False)
        out = tmp_path / "out"
        assert cli.main(["run", str(toml), "--condition", f"here={WORKTREE}", "--repo", str(repo),
                         "--source-db", str(src_db), "--out", str(out), "--n", "1",
                         "--port", str(free_port()), "--allow-missing-keys"]) == 0
    rec = json.loads((out / "runs.jsonl").read_text().splitlines()[0])
    assert rec["prompts"] == [{"type": "clarify_requested",
                               "answered_with": {"answer": clarify_answer},
                               "question": "Which page matters most?"}], rec
    assert clarify_answer in rec["answer"]
    assert rec["timed_out"] is False


# ---- what the agent's own commands can see (review C1, M3, the env allowlist) --------------------

@pytest.mark.slow
def test_the_agents_shell_sees_no_key_no_credential_and_no_code_path(tmp_path, monkeypatch):
    """The stub model runs `env` through the real shell tool of a real scratch. The key from
    GLYPH_API_KEYS authenticated the model calls, yet appears nowhere the agent can read, and
    neither do the runner's tokens or the path of the code under test (a condition's identity)."""
    from glyph.bench import __main__ as cli
    from tests.backend.bench_fixtures import StubModelServer
    from tests.backend.test_bench_scratch import WORKTREE, free_port

    key = "SENTINEL-ENV-KEY-c1"
    monkeypatch.setenv("GH_TOKEN", "SENTINEL-GH-TOKEN")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/SENTINEL-agent.sock")
    monkeypatch.setenv("OPENAI_API_KEY", "SENTINEL-OPENAI")

    def reply(req):
        names = [t.get("function", {}).get("name") for t in req.get("tools") or []]
        tool_msgs = [m for m in req["messages"] if m.get("role") == "tool"]
        if tool_msgs:
            return "ENV WAS: " + str(tool_msgs[-1].get("content"))
        if "shell" in names:
            return ("shell", {"command": "env"})
        return "plain"
    with StubModelServer(reply=reply) as stub:
        src_db = tmp_path / "source.db"
        build_source_db(src_db, base_url=stub.base_url, model="stub-model")
        repo = make_repo(tmp_path / "site")
        (tmp_path / "b.md").write_text("# B\n\n## Scoring sheet\n\nscore it\n")
        toml = tmp_path / "b.toml"
        toml.write_text('id = "e2e"\ntitle = "End to end"\nsource = "repo"\n'
                        f'prompt = "{PROMPT}"\nclarify_answer = "c"\nmax_minutes = 1.5\n'
                        'sheet_file = "b.md"\nsheet_sections = ["Scoring sheet"]\n')
        monkeypatch.setenv("GLYPH_API_KEYS", json.dumps({"primary": key, "mac": key}))
        out = tmp_path / "out"
        assert cli.main(["run", str(toml), "--condition", f"here={WORKTREE}", "--repo", str(repo),
                         "--source-db", str(src_db), "--out", str(out), "--n", "1",
                         "--port", str(free_port())]) == 0
        chats = [r for r in stub.requests if r["path"].endswith("/chat/completions")]
    assert {r["auth"] for r in chats} == {f"Bearer {key}"}, "the key did reach the model calls"
    rec = json.loads((out / "runs.jsonl").read_text().splitlines()[0])
    con = sqlite3.connect(Path(rec["scratch_root"]) / "glyph.db")
    try:
        results = [r[0] or "" for r in con.execute(
            "SELECT result_json FROM tool_events WHERE tool = 'shell'")]
    finally:
        con.close()
    assert results and "PATH=" in results[0], "the shell ran `env`"
    shown = results[0] + rec["answer"]
    for secret in (key, "SENTINEL-GH-TOKEN", "SENTINEL-agent", "SENTINEL-OPENAI",
                   "GLYPH_API_KEYS", "GLYPH_BENCH_CODE", "PYTHONPATH", str(WORKTREE)):
        assert secret not in shown, secret
    assert f"HOME={rec['scratch_root']}" in shown, "HOME is the scratch's own"
    hits = [str(p) for p in out.rglob("*") if p.is_file() and key.encode() in p.read_bytes()]
    assert hits == []


# ---- a runner that dies leaves no scratch behind (review I2) ---------------------------------------

def _scratch_pid(out: Path) -> int | None:
    logs = list((out / "scratch").glob("*/server.log")) if (out / "scratch").is_dir() else []
    for log in logs:
        text = log.read_text(errors="replace")
        pids = re.findall(r"Started server process \[(\d+)\]", text)
        if len(pids) >= 2 and "/tasks HTTP" in text:
            return int(pids[-1])
    return None


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
    return bool(out.strip()) and not out.strip().startswith("Z")


@pytest.mark.slow
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGKILL], ids=["SIGTERM", "SIGKILL"])
def test_a_killed_runner_leaves_no_scratch_running(tmp_path, sig):
    """SIGTERM: the runner cancels its run and the run's `finally` stops the scratch. SIGKILL: no
    code of the runner runs at all — the scratch's own watchdog sees its parent gone and stops."""
    import threading
    import time as _t
    from tests.backend.bench_fixtures import StubModelServer
    from tests.backend.test_bench_scratch import WORKTREE, free_port

    release = threading.Event()

    def reply(req):
        release.wait(90)                  # the model "thinks" until the test is over
        return "late"
    runner = None
    pid = None
    with StubModelServer(reply=reply) as stub:
        src_db = tmp_path / "source.db"
        build_source_db(src_db, base_url=stub.base_url, model="stub-model")
        repo = make_repo(tmp_path / "site")
        (tmp_path / "b.md").write_text("# B\n\n## Scoring sheet\n\nscore it\n")
        toml = tmp_path / "b.toml"
        toml.write_text('id = "e2e"\ntitle = "E"\nsource = "repo"\nprompt = "p"\n'
                        'clarify_answer = "c"\nmax_minutes = 30\n'
                        'sheet_file = "b.md"\nsheet_sections = ["Scoring sheet"]\n')
        out = tmp_path / "out"
        port = free_port()
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path),
               "PYTHONPATH": str(WORKTREE / "backend")}
        try:
            with open(tmp_path / "runner.log", "wb") as log:
                runner = subprocess.Popen(
                    [sys.executable, "-m", "glyph.bench", "run", str(toml), "--condition",
                     f"here={WORKTREE}", "--repo", str(repo), "--source-db", str(src_db),
                     "--out", str(out), "--n", "1", "--port", str(port), "--allow-missing-keys"],
                    cwd=tmp_path, env=env, stdout=log, stderr=log, start_new_session=True)
            end = _t.monotonic() + 60
            while _t.monotonic() < end and not (
                    pid := _scratch_pid(out)) or not any(
                    r["path"].endswith("/chat/completions") for r in stub.requests):
                assert runner.poll() is None, (tmp_path / "runner.log").read_text()
                _t.sleep(0.25)
            assert pid and _alive(pid), "the run was in progress"
            os.kill(runner.pid, sig)
            end = _t.monotonic() + 60
            while _t.monotonic() < end and _alive(pid):
                _t.sleep(0.25)
            assert not _alive(pid), "the scratch outlived its runner"
            end = _t.monotonic() + 5
            while _t.monotonic() < end and not _group_gone(pid):
                _t.sleep(0.1)
            members = subprocess.run(["ps", "-A", "-o", "pid=,pgid=,stat=,command="],
                                     capture_output=True, text=True).stdout
            assert _group_gone(pid), [ln for ln in members.splitlines()
                                      if ln.split()[1:2] == [str(pid)]]
            from glyph.portguard import port_is_free
            assert port_is_free(port)
            if sig == signal.SIGKILL:
                assert "runner is gone" in next((out / "scratch").glob("*/server.log")).read_text()
        finally:
            release.set()
            for p in (runner.pid if runner else None, pid):
                if p:
                    try:
                        os.killpg(p, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
            if runner:
                runner.wait(10)


def _group_gone(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


@pytest.mark.slow
def test_ssh_gh_and_their_kin_are_refused_in_the_agents_shell(tmp_path, monkeypatch):
    """OpenSSH reads ~/.ssh from the passwd entry, not $HOME: a scratch HOME alone does not keep the
    person's keys from `ssh` in the agent's shell. Refusing shims come first on the scratch's PATH
    and GIT_SSH_COMMAND names the ssh one, so no call reaches a real ssh, scp, sftp, rsync or gh."""
    from glyph.bench import __main__ as cli
    from tests.backend.bench_fixtures import StubModelServer
    from tests.backend.test_bench_scratch import WORKTREE, free_port

    script = ("command -v ssh scp sftp rsync gh; "
              "ssh -V; echo rc_ssh=$?; gh --version; echo rc_gh=$?; "
              "scp a b; echo rc_scp=$?; sftp x; echo rc_sftp=$?; rsync a b; echo rc_rsync=$?; "
              "git push git@github.invalid:o/r.git HEAD; echo rc_push=$?; "
              "git ls-remote git@github.invalid:o/r.git; echo rc_lsremote=$?")

    def reply(req):
        names = [t.get("function", {}).get("name") for t in req.get("tools") or []]
        tool_msgs = [m for m in req["messages"] if m.get("role") == "tool"]
        if tool_msgs:
            return "DONE: " + str(tool_msgs[-1].get("content"))
        if "shell" in names:
            return ("shell", {"command": script})
        return "plain"
    with StubModelServer(reply=reply) as stub:
        src_db = tmp_path / "source.db"
        build_source_db(src_db, base_url=stub.base_url, model="stub-model")
        repo = make_repo(tmp_path / "site")
        (tmp_path / "b.md").write_text("# B\n\n## Scoring sheet\n\nscore it\n")
        toml = tmp_path / "b.toml"
        toml.write_text('id = "e2e"\ntitle = "End to end"\nsource = "repo"\n'
                        f'prompt = "{PROMPT}"\nclarify_answer = "c"\nmax_minutes = 1.5\n'
                        'sheet_file = "b.md"\nsheet_sections = ["Scoring sheet"]\n')
        monkeypatch.delenv("GLYPH_API_KEYS", raising=False)
        # A short out dir: the shell tool serves an ssh askpass over a unix socket under GLYPH_HOME,
        # and pytest's tmp_path is longer than a socket path may be.
        import shutil
        out = Path("/tmp") / f"gbs-{os.getpid()}-{tmp_path.name[-8:]}"
        try:
            assert cli.main(["run", str(toml), "--condition", f"here={WORKTREE}", "--repo",
                             str(repo), "--source-db", str(src_db), "--out", str(out), "--n", "1",
                             "--port", str(free_port()), "--allow-missing-keys"]) == 0
            rec = json.loads((out / "runs.jsonl").read_text().splitlines()[0])
            con = sqlite3.connect(Path(rec["scratch_root"]) / "glyph.db")
            try:
                result = json.loads(con.execute(
                    "SELECT result_json FROM tool_events WHERE tool = 'shell'").fetchone()[0])
            finally:
                con.close()
        finally:
            shutil.rmtree(out, ignore_errors=True)
    said = (result.get("stdout") or "") + (result.get("stderr") or "")
    bin_dir = str(Path(rec["scratch_root"]) / "bin")
    resolved = [ln for ln in said.splitlines() if ln.startswith("/")][:5]
    assert resolved == [f"{bin_dir}/{n}" for n in ("ssh", "scp", "sftp", "rsync", "gh")], said
    for tool in ("ssh", "gh", "scp", "sftp", "rsync", "push", "lsremote"):
        assert f"rc_{tool}=0" not in said and f"rc_{tool}=" in said, (tool, said)
    assert said.count("not available in a benchmark scratch") >= 6, said   # ls-remote via GIT_SSH_COMMAND
    assert "OpenSSH" not in said and "gh version" not in said and "rsync  version" not in said


async def test_the_runners_effort_calibration_reaches_the_scratch_and_the_record(tmp_path):
    w = _world(tmp_path, [{"status": "done", "queue": False, "messages": [("assistant", "ok")]}])
    w["setup"].effort_calibration = {"http://r/v1|m": {"wire": {"low": ""}}}
    rec = await _run(w)
    assert w["scratches"][-1].effort_calibration == {"http://r/v1|m": {"wire": {"low": ""}}}
    assert rec.effort_calibration == ["http://r/v1|m"]
