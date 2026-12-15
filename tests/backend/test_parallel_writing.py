"""Writing sub-agents run at the same time, each on its own branch in its own git worktree, and land
on the person's checkout in the order they were started (plan C2, Task 2; since 9/10 every `delegate`
starts its sub-agent in the background — docs/superpowers/specs/2026-10-09-background-sub-agents-design.md).

The loop half (fake runners, as in test_parallel_delegates.py): which calls branch, that every branch
call is handed its place in the run's landing order, and what each sub-agent's report says (it reaches
the model as a `[Glyph · subagent_report]` message, not as the delegate's result, which only says it
started). The engine half (a real git repository under tmp_path, the sub-agent a scripted model whose
`files` writes land where it was pointed): prepare → run → collect → wait its turn → land → discard,
and every way that can end.
"""
import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.agent.worktrees import take_landing_slot
from glyph.builtin.tools import DelegateArgs, DelegateTool
from glyph.model_servers import ModelServer
from glyph.tools.base import ToolRegistry


def _server(parallel):
    return ModelServer("test-parallel", "Test", "http://test-parallel.invalid", "", parallel)


class _SeqLLM:
    def __init__(self, turns, parallel=None):
        self.turns = list(turns)
        if parallel is not None:
            self.server = _server(parallel)

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        return self.turns.pop(0) if self.turns else AssistantTurn(content="Done.", tool_calls=[])


def _delegate(cid, task, playbook="implement"):
    args = {"task": task}
    if playbook is not None:
        args["playbook"] = playbook
    return ToolCall(cid, "delegate", json.dumps(args))


def _registry(runner, branching=True):
    d = DelegateTool()
    d.runner = runner
    if branching is not None:
        d.branching = (lambda: branching)
    return ToolRegistry([d])


def _tool_results(messages):
    return [(m["tool_call_id"], json.loads(m["content"])) for m in messages if m.get("role") == "tool"]


REPORT_TAG = "[Glyph · subagent_report]\n"


def _reports(messages) -> dict[str, dict]:
    """What the model was told as each background sub-agent ended, by the first line of its task:
    {"status": "finished" | "failed" | "stopped", "text": its report, and "branch" when the report
    ends "(branch: X)" — the line the delegate's `branch` field became (added only when the text
    does not already name it)}."""
    out = {}
    for m in messages:
        c = m.get("content")
        if m.get("role") == "user" and isinstance(c, str) and c.startswith(REPORT_TAG):
            lines = c[len(REPORT_TAG):].splitlines()
            task = lines[0].removeprefix("Sub-agent finished: ")
            assert task not in out, f"two reports for {task!r}"
            body = lines[2:-1]                                  # the last line: "Still running: …"
            rep = {"status": lines[1].removeprefix("Status: ")}
            if body and body[-1].startswith("(branch: ") and body[-1].endswith(")"):
                rep["branch"] = body.pop()[len("(branch: "):-1]
            rep["text"] = "\n".join(body)
            out[task] = rep
    return out


# ── which calls may branch ────────────────────────────────────────────────────────────────────


def test_concurrency_by_playbook():
    d = DelegateTool()
    assert d.concurrency(DelegateArgs(task="t", playbook="research")) == "read"
    for pb in ("implement", "design", " Implement "):
        assert d.concurrency(DelegateArgs(task="t", playbook=pb)) is None     # branching not set
    d.branching = lambda: True
    for pb in ("implement", "design", " Design "):
        assert d.concurrency(DelegateArgs(task="t", playbook=pb)) == "branch"
    for pb in (None, "nonsense"):
        assert d.concurrency(DelegateArgs(task="t", playbook=pb)) is None
    # review runs beside reads and reviews; the loop keeps it in order beside a writer (26/9)
    assert d.concurrency(DelegateArgs(task="t", playbook="review")) == "review"
    assert d.concurrency(DelegateArgs(task="t", playbook="research")) == "read"
    d.branching = lambda: False                                    # e.g. the tree became dirty
    assert d.concurrency(DelegateArgs(task="t", playbook="implement")) is None
    # the read-only question C1 asks is unchanged
    assert d.is_read_only(DelegateArgs(task="t", playbook="research"))
    assert not d.is_read_only(DelegateArgs(task="t", playbook="implement"))


# ── the loop: branch calls overlap and are handed their landing order ─────────────────────────


async def test_two_implement_calls_overlap_and_land_in_ask_order():
    arrived, landed = [], []
    all_in = asyncio.Event()

    async def runner(task, playbook=None):
        slot = take_landing_slot()
        assert slot is not None, "a branch call is handed its landing slot"
        arrived.append(task)
        if len(arrived) == 2:
            all_in.set()
        await asyncio.wait_for(all_in.wait(), timeout=2)          # both run at once
        await asyncio.sleep({"a": 0.08, "b": 0.0}[task])            # b finishes first
        await slot.my_turn()
        landed.append(task)
        slot.done()
        return f"did {task}"

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), _delegate("c2", "b")])], parallel=3)
    messages = await run_agent("go", llm, _registry(runner), lambda e: None,
                               verify_before_done=False)
    assert landed == ["a", "b"]
    assert [cid for cid, _ in _tool_results(messages)] == ["c1", "c2"]


async def test_a_research_call_beside_implement_runs_without_a_slot():
    slots = {}
    all_in = asyncio.Event()

    async def runner(task, playbook=None):
        slots[task] = take_landing_slot()
        if len(slots) == 2:
            all_in.set()
        await asyncio.wait_for(all_in.wait(), timeout=2)
        if slots[task] is not None:
            slots[task].done()
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "r", "research"), _delegate("c2", "w", "implement")])], parallel=2)
    await run_agent("go", llm, _registry(runner), lambda e: None, verify_before_done=False)
    assert slots["r"] is None and slots["w"] is not None and slots["w"].index == 0


async def test_a_branch_whose_runner_ignores_its_slot_does_not_hold_up_the_next():
    """The loop resolves a slot the runner never took (a runner that failed before it got there):
    a later branch must not wait for ever."""
    async def runner(task, playbook=None):
        if task == "a":
            raise RuntimeError("boom")
        slot = take_landing_slot()
        await asyncio.wait_for(slot.my_turn(), timeout=2)
        slot.done()
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), _delegate("c2", "b")])], parallel=2)
    messages = await asyncio.wait_for(run_agent("go", llm, _registry(runner), lambda e: None,
                                                verify_before_done=False), timeout=5)
    said = _reports(messages)
    assert said["a"]["status"] == "failed" and "boom" in said["a"]["text"]
    assert said["b"] == {"status": "finished", "text": "b"}


async def test_a_review_beside_implement_waits_for_the_writer():
    """A review runs the tests, so it must see what the writer started before it did: it waits
    (`waiting`) and runs only once the writer has ended. The writer still gets its branch."""
    now, peak, order, slots = [0], [0], [], {}

    async def runner(task, playbook=None):
        slots[task] = take_landing_slot()
        now[0] += 1
        peak[0] = max(peak[0], now[0])
        order.append(f"{task} began")
        await asyncio.sleep(0.02)
        order.append(f"{task} ended")
        now[0] -= 1
        if slots[task] is not None:
            slots[task].done()
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), _delegate("c2", "b", "review")])], parallel=2)
    messages = await run_agent("go", llm, _registry(runner), lambda e: None,
                               verify_before_done=False)
    res = dict(_tool_results(messages))
    assert res["c1"]["status"] == "started" and res["c2"]["status"] == "waiting"
    assert peak[0] == 1 and order == ["a began", "a ended", "b began", "b ended"]
    assert slots["a"] is not None and slots["b"] is None
    assert {t: r["status"] for t, r in _reports(messages).items()} == {"a": "finished",
                                                                       "b": "finished"}


@pytest.mark.parametrize("branching", [None, False])
async def test_implement_calls_without_branching_write_in_the_checkout(branching):
    """Without branching an implement call is a plain writer: no landing slot, no branch, and the
    model is told it writes in the same checkout (the spec's "all at once": it is not held back)."""
    slots = {}

    async def runner(task, playbook=None):
        slots[task] = take_landing_slot()
        await asyncio.sleep(0.02)
        return task

    llm = _SeqLLM([AssistantTurn(content="", tool_calls=[
        _delegate("c1", "a"), _delegate("c2", "b")])], parallel=2)
    messages = await run_agent("go", llm, _registry(runner, branching), lambda e: None,
                               verify_before_done=False)
    assert slots == {"a": None, "b": None}
    for _, res in _tool_results(messages):
        assert res["background"] is True and "same checkout" in res["note"]
    assert _reports(messages) == {"a": {"status": "finished", "text": "a"},
                                  "b": {"status": "finished", "text": "b"}}


# ── the engine: real git, real worktrees ──────────────────────────────────────────────────────

from glyph import config                                                      # noqa: E402
from glyph.agent.engine import Engine, WorkItem                               # noqa: E402
from glyph.agent.locks import RepoLocks                                       # noqa: E402
from glyph.builtin.tools import FilesTool                                     # noqa: E402
from glyph.persistence.db import Database                                     # noqa: E402
from glyph.tools.base import Tool                                             # noqa: E402
from pydantic import BaseModel                                                # noqa: E402


def _git(*argv, cwd):
    return subprocess.run(["git", *argv], cwd=str(cwd), check=True, capture_output=True,
                          text=True).stdout.strip()


def _repo(path):
    path.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "-b", "master", cwd=path)
    _git("config", "user.email", "t@t", cwd=path)
    _git("config", "user.name", "t", cwd=path)
    _git("config", "commit.gpgsign", "false", cwd=path)
    (path / "README").write_text("r\n")
    (path / ".gitignore").write_text(".glyph/\n")
    _git("add", "-A", cwd=path)
    _git("commit", "-qm", "base", cwd=path)
    return path


def _branches(repo):
    return [b.strip() for b in _git("branch", "--list", "glyph/sub/*", "--format=%(refname:short)",
                                    cwd=repo).splitlines() if b.strip()]


def _worktree_dirs():
    root = Path(config.GLYPH_HOME) / "worktrees"
    return [p for p in root.glob("*/*")] if root.exists() else []


class _NullStore:
    def render_context(self, disabled=None): return ""
    def list_skills(self): return []
    def read_memory(self): return {"global": [], "project": []}
    def context_facts(self, disabled=None): return [], 0


class _StubArgs(BaseModel):
    text: str = ""


class _Named(Tool):
    description = "stand-in"
    args_model = _StubArgs

    def __init__(self, name):
        self.name = name
        self.read_only = False

    async def run(self, args):
        return {"ok": True}


def _first_user(messages) -> str:
    for m in messages:
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            return m["content"]
    return ""


class _Writers:
    """The orchestrator asks for `calls` once, then answers. A sub-agent handed "write <path>=<text>"
    writes that with `files` (a relative path lands where it was pointed), waits until `barrier`
    sub-agents have written, sleeps its `delays` entry, and reports. `hang` sub-agents never report
    (Stop's test); `on_all_in` runs once when the barrier is met."""

    def __init__(self, calls, parallel, barrier=0, delays=None, hang=False, on_all_in=None,
                 fail=()):
        self.calls = calls
        self.fail = set(fail)
        self.model = "m0"
        self.server = _server(parallel)
        self.barrier = barrier
        self.delays = delays or {}
        self.hang = hang
        self.on_all_in = on_all_in
        self.wrote: list[str] = []
        self.all_in = asyncio.Event()
        self.asked = False
        self.results: dict[str, dict] = {}
        self.told: list[dict] = []      # what the orchestrator was shown last: every report it heard

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        first = _first_user(messages)
        if first.startswith("noop"):
            return AssistantTurn(content="nothing needed", tool_calls=[])
        if first.startswith("write "):
            path, _, text = first.removeprefix("write ").partition("=")
            tool_msgs = [m for m in messages if m.get("role") == "tool"]
            if not tool_msgs:
                return AssistantTurn(content="", tool_calls=[ToolCall(
                    f"w{len(self.wrote)}{abs(hash(path)) % 1000}", "files",
                    json.dumps({"action": "write", "path": path, "content": text}))])
            self.results[path] = json.loads(tool_msgs[-1]["content"])
            self.wrote.append(path)
            if len(self.wrote) >= self.barrier and not self.all_in.is_set():
                self.all_in.set()
                if self.on_all_in:
                    self.on_all_in()
            if self.barrier:
                # Not asyncio.wait_for: on Python 3.11 it swallows a cancel that arrives while its
                # inner wait is completing (CPython gh-86296) — exactly when the barrier opens and
                # a Stop cancels both branches at once. The branch then slept `hang`'s 30 s on and
                # the run timed out (1 in ~150 stopped runs under -n 4).
                async with asyncio.timeout(5):
                    await self.all_in.wait()
            if self.hang:
                await asyncio.sleep(30)
            if path in self.fail:
                raise RuntimeError("the model server went away")
            await asyncio.sleep(self.delays.get(path, 0))
            return AssistantTurn(content=f"wrote {path}", tool_calls=[])
        self.told = [dict(m) for m in messages]
        if not self.asked:
            self.asked = True
            return AssistantTurn(content="", tool_calls=self.calls)
        return AssistantTurn(content="Done.", tool_calls=[])


async def _engine_run(llm, work_dir, *, parts=(), box=None, under_git_lock=False, approvals=None):
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "S", kind="execution")
    await d.set_session_working_dir("s1", str(work_dir))
    for i, root in enumerate(parts):
        await d.create_part("p1", f"part{i}", str(root))
    events, registries = [], []

    def _factory(store, disabled):
        made = {"delegate": DelegateTool, "files": FilesTool}
        reg = ToolRegistry([made[n]() if n in made else _Named(n)
                            for n in ("delegate", "files", "shell", "python", "code_search")
                            if n not in (disabled or set())])
        registries.append(reg)
        return reg

    eng = Engine.__new__(Engine)
    if box is not None:
        box["e"] = eng
    eng.db = d
    eng.broadcast = lambda data: events.append(data)
    eng.store_factory = lambda pid, eid=None: _NullStore()
    eng.registry_factory = _factory
    eng.llm_factory = lambda model: llm
    eng.model_resolver = lambda session: ("m0", "")
    eng.embedder = None
    eng.process_manager = None
    eng.approvals = approvals
    eng.approval_required = None
    eng.context_limit = 8192
    eng.context_resolver = None
    eng.prompt_router = None
    eng.step_limit = None
    eng.max_steps = 8
    eng.verify_enabled = None
    eng.reflect_enabled = None
    eng.repo_locks = RepoLocks()

    async def _no_history(*a, **k):
        return []
    eng._build_history = _no_history

    async def _no_persist(*a, **k):
        return None
    eng._persist = _no_persist
    eng._stop_sessions = set()
    eng._auto_approve = set()
    eng._global_loaded = True
    eng._global_in = 0
    eng._global_out = 0
    eng._checkpoints = {}
    eng._llm_settings = {}

    async def _go():
        if under_git_lock:              # as the queue worker runs every item: the whole run holds it
            async with eng.repo_locks.for_roots([str(work_dir), *map(str, parts)]):
                await eng._run(WorkItem("s1", "p1", "Build", think=False))
        else:
            await eng._run(WorkItem("s1", "p1", "Build", think=False))
    await asyncio.wait_for(_go(), timeout=30)
    return d, events, registries


def _results(events):
    """The orchestrator's delegate results, by call id. A delegate returns at once, so these only
    say each sub-agent started; what it did is in its report (`_said`) or, when the run was stopped
    before the model heard it, on its row and its `delegation_complete` (`_completed`)."""
    return {e["id"]: e.get("result") or {} for e in events
            if e.get("type") == "tool_call_result" and e.get("id", "").startswith("c")
            and not e.get("delegation_id")}


def _said(llm) -> dict[str, dict]:
    """Each sub-agent's report as the orchestrator heard it, by its task's first line."""
    return _reports(llm.told)


def _completed(events) -> dict[str, dict]:
    """Each sub-agent's own end as the person sees it, by delegation id."""
    return {e["id"]: e for e in events if e.get("type") == "delegation_complete"}


async def test_two_writers_land_in_ask_order_and_name_their_commits(tmp_path):
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    llm = _Writers(calls, parallel=3, barrier=2, delays={"a.txt": 0.3})   # b finishes first
    d, events, _ = await _engine_run(llm, repo)

    assert llm.all_in.is_set()                                  # both were writing at once
    log = _git("log", "--format=%s", f"{base}..HEAD", cwd=repo).splitlines()
    assert log == ["write b.txt=B", "write a.txt=A"]           # newest first: a landed first
    assert (repo / "a.txt").read_text() == "A\n" and (repo / "b.txt").read_text() == "B\n"
    assert _git("status", "--porcelain", cwd=repo) == ""
    body = _git("log", "-1", "--format=%B", cwd=repo)
    assert "Glyph-Subagent: " in body
    # the checkout's branch never moved off master; each worktree and its branch are gone
    assert _git("symbolic-ref", "--short", "HEAD", cwd=repo) == "master"
    assert _branches(repo) == [] and _worktree_dirs() == []
    # each sub-agent wrote in its own worktree, never in the checkout
    for path in ("a.txt", "b.txt"):
        assert llm.results[path]["ok"], llm.results[path]
    assert {r["status"] for r in _results(events).values()} == {"started"}
    said = _said(llm)
    new = _git("rev-list", "--reverse", f"{base}..HEAD", cwd=repo).split()
    assert f"Landed on master: 1 commit(s) {new[0][:8]}" in said["write a.txt=A"]["text"]
    assert f"Landed on master: 1 commit(s) {new[1][:8]}" in said["write b.txt=B"]["text"]
    rows = {r["task"]: r for r in await d.list_delegations("s1")}
    # a landed branch is deleted, so the report names none; the branch lives on the sub-agent's line
    assert "branch" not in said["write a.txt=A"] and "branch" not in said["write b.txt=B"]
    started = {e["id"]: e for e in events if e.get("type") == "delegation_started"}
    for task in ("write a.txt=A\n", "write b.txt=B\n"):
        row = rows[task]
        assert row["status"] == "done"
        assert "Landed on master" in row["result"]
        assert started[row["id"]]["branch"] == f"glyph/sub/{row['id']}"


async def test_a_review_beside_implement_starts_only_once_the_writer_has_landed(tmp_path):
    """The implement call writes on its own branch; the review (it runs the tests) waits for it, so
    the work it checks is already on the checkout when it begins. The review has no branch."""
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    seen_by_review = []

    class _Watching(_Writers):
        async def complete(self, messages, tools, **kw):
            if _first_user(messages).startswith("write b.txt") and not seen_by_review:
                seen_by_review.append(_git("log", "--format=%s", f"{base}..HEAD", cwd=repo))
            return await super().complete(messages, tools, **kw)

    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n", "review")]
    llm = _Watching(calls, parallel=2)
    d, events, _ = await _engine_run(llm, repo)
    res = _results(events)
    # the model was told the review waits; its row's one result comes when the review begins
    said = {m["tool_call_id"]: json.loads(m["content"]) for m in llm.told if m.get("role") == "tool"}
    assert said["c1"]["status"] == "started" and said["c2"]["status"] == "waiting"
    assert res["c1"]["status"] == "started" and res["c2"]["status"] == "started"
    assert seen_by_review == ["write a.txt=A"]          # landed before the review was first asked
    rows = {r["task"]: r for r in await d.list_delegations("s1")}
    started = {e["id"]: e for e in events if e.get("type") == "delegation_started"}
    writer = rows["write a.txt=A\n"]["id"]
    assert started[writer]["branch"] == f"glyph/sub/{writer}"
    assert started[rows["write b.txt=B\n"]["id"]].get("branch") is None
    assert "Landed on master" in _said(llm)["write a.txt=A"]["text"]
    assert _branches(repo) == [] and _worktree_dirs() == []


async def test_a_dirty_tree_gives_no_worktree(tmp_path):
    repo = _repo(tmp_path / "repo")
    (repo / "scratch.txt").write_text("unsaved\n")
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    _, events, _ = await _engine_run(_Writers(calls, parallel=2), repo)
    assert not (Path(config.GLYPH_HOME) / "worktrees").exists()
    assert (repo / "a.txt").exists() and (repo / "b.txt").exists()
    assert all(e.get("branch") is None for e in events if e.get("type") == "delegation_started")


async def test_two_parts_give_no_worktree(tmp_path):
    repo = _repo(tmp_path / "repo")
    other = _repo(tmp_path / "other")
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    await _engine_run(_Writers(calls, parallel=2), repo, parts=(repo, other))
    assert not (Path(config.GLYPH_HOME) / "worktrees").exists()
    assert (repo / "a.txt").exists() and (repo / "b.txt").exists()


async def test_a_same_file_conflict_lands_the_first_and_keeps_the_second_on_its_branch(tmp_path):
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    calls = [_delegate("c1", "write a.txt=first\n"), _delegate("c2", "write a.txt=second\n")]
    llm = _Writers(calls, parallel=3, barrier=2)
    await _engine_run(llm, repo)

    assert (repo / "a.txt").read_text() == "first\n"
    assert len(_git("rev-list", f"{base}..HEAD", cwd=repo).split()) == 1
    assert _git("status", "--porcelain", cwd=repo) == ""
    said = _said(llm)
    assert said["write a.txt=first"]["status"] == "finished"
    assert "Landed on master" in said["write a.txt=first"]["text"]
    second = said["write a.txt=second"]["text"]
    assert "Did not land — it conflicts with earlier work in a.txt; the work is on branch glyph/sub/" \
        in second
    kept = _branches(repo)
    assert len(kept) == 1 and kept[0] in second
    assert _git("show", f"{kept[0]}:a.txt", cwd=repo) == "second"
    assert _worktree_dirs() == []


async def test_stop_lands_nothing_removes_every_worktree_and_records_stopped(tmp_path):
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    box = {}
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    llm = _Writers(calls, parallel=3, barrier=2, hang=True,
                   on_all_in=lambda: box["e"]._stop_sessions.add("s1"))
    d, events, _ = await _engine_run(llm, repo, box=box)

    assert _git("rev-parse", "HEAD", cwd=repo) == base              # nothing landed
    assert _git("status", "--porcelain", cwd=repo) == ""
    assert _worktree_dirs() == []
    assert _git("worktree", "list", "--porcelain", cwd=repo).count("worktree ") == 1
    rows = await d.list_delegations("s1")
    assert len(rows) == 2 and all(r["status"] == "stopped" for r in rows), rows
    # each had written its file: that work is kept on its branch, and the row says where
    kept = _branches(repo)
    assert sorted(kept) == sorted(f"glyph/sub/{r['id']}" for r in rows)
    for r in rows:
        assert f"glyph/sub/{r['id']}" in r["result"]


async def test_a_sub_agent_is_refused_a_path_outside_its_worktree(tmp_path):
    """Confinement points at the worktree: the person's checkout is OUTSIDE it."""
    repo = _repo(tmp_path / "repo")
    target = repo / "leak.txt"
    calls = [_delegate("c1", f"write {target}=leak\n"), _delegate("c2", "write b.txt=B\n")]
    llm = _Writers(calls, parallel=2, barrier=2)
    await _engine_run(llm, repo)
    assert llm.results[str(target)]["ok"] is False
    assert "outside the project directory" in llm.results[str(target)]["error"]
    assert (repo / "b.txt").read_text() == "B\n"                  # the other one landed
    assert not target.exists()


async def test_a_run_that_holds_the_git_lock_still_lands_its_branches(tmp_path):
    """The queue worker holds `git_lock` for the whole of a run. A branch is another task, so it
    could never take that lock — landing under it would wait for ever on its own parent."""
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    await _engine_run(_Writers(calls, parallel=3, barrier=2), repo, under_git_lock=True)
    assert _git("log", "--format=%s", f"{base}..HEAD", cwd=repo).splitlines() == [
        "write b.txt=B", "write a.txt=A"]


async def test_a_landing_waits_for_the_git_lock_another_task_holds(tmp_path):
    """Held by someone else (an autopilot delivery), the lock is waited for: nothing lands until
    it is released."""
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    box = {}
    held, release = asyncio.Event(), asyncio.Event()
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    llm = _Writers(calls, parallel=3, barrier=2)

    async def other_holder():
        while "e" not in box:
            await asyncio.sleep(0.005)
        async with box["e"].repo_locks.for_root(str(repo)):
            held.set()
            await release.wait()

    holder = asyncio.create_task(other_holder())

    heads_while_held: list[str] = []

    def _all_in():
        async def watch_then_release():
            # Recorded, and asserted after the run: an assert in a fire-and-forget task is only
            # logged. Watched for 2 s — long enough for an unblocked landing to happen (it did,
            # with the lock keyed on the wrong repository, in the C4 final review's mutant).
            for _ in range(40):
                await asyncio.sleep(0.05)
                heads_while_held.append(_git("rev-parse", "HEAD", cwd=repo))
            release.set()
        asyncio.get_running_loop().create_task(watch_then_release())
    llm.on_all_in = _all_in
    await _engine_run(llm, repo, box=box)
    await holder
    assert held.is_set()
    assert heads_while_held and set(heads_while_held) == {base}, (
        "a branch landed while another task held the repository's lock")
    assert len(_git("rev-list", f"{base}..HEAD", cwd=repo).split()) == 2


async def test_a_failed_branch_lands_nothing_keeps_its_work_and_the_next_still_lands(tmp_path):
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    calls = [_delegate("c1", "write a.txt=A\n"), _delegate("c2", "write b.txt=B\n")]
    llm = _Writers(calls, parallel=2, barrier=2, fail={"a.txt"})
    await _engine_run(llm, repo)
    assert _git("log", "--format=%s", f"{base}..HEAD", cwd=repo).splitlines() == ["write b.txt=B"]
    assert not (repo / "a.txt").exists()
    said = _said(llm)
    first = said["write a.txt=A"]["text"]
    kept = _branches(repo)
    assert len(kept) == 1 and f"the work is on branch {kept[0]}" in first
    assert "Did not land" in first
    assert "Landed on master" in said["write b.txt=B"]["text"]
    assert _worktree_dirs() == []


async def test_a_branch_that_changed_nothing_says_so_and_leaves_no_branch(tmp_path):
    repo = _repo(tmp_path / "repo")
    calls = [_delegate("c1", "noop"), _delegate("c2", "write b.txt=B\n")]
    llm = _Writers(calls, parallel=2)
    await _engine_run(llm, repo)
    said = _said(llm)
    assert said["noop"]["text"].endswith("No changes")
    assert "Landed on master" in said["write b.txt=B"]["text"]
    assert _branches(repo) == [] and _worktree_dirs() == []
