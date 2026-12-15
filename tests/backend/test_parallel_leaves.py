"""Parallel C3, Task 3: a plan leaf on its own branch, in the engine.

A real `Engine._run` with `run_mode="execute_plan"` over a real git repository under tmp_path, the
sub-agents a scripted model whose `files` writes land where each was pointed. Two components (`ui`
owns `ui/`, `api` owns `api/`) and a tree `root → a (ui), b (api)` whose tasks say they wait for
nothing (`after=[]`): they run at the same time — each in its own worktree — and land on the
checkout one at a time, in the order they finish."""
import asyncio
import contextvars
import json
import re
import subprocess
from pathlib import Path

import pytest

from glyph import config
from glyph import model_servers as _ms
from glyph.agent.engine import Engine, WorkItem
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.locks import RepoLocks
from glyph.builtin.tools import DelegateTool, FilesTool
from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.knowledge.store import KnowledgeStore
from glyph.model_servers import ModelServer
from glyph.persistence.db import Database
from glyph.tools.base import Tool, ToolRegistry
from pydantic import BaseModel


def _git(*argv, cwd):
    return subprocess.run(["git", *argv], cwd=str(cwd), check=True, capture_output=True,
                          text=True).stdout.strip()


def _repo(path, components=True):
    path.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "-b", "master", cwd=path)
    _git("config", "user.email", "t@t", cwd=path)
    _git("config", "user.name", "t", cwd=path)
    _git("config", "commit.gpgsign", "false", cwd=path)
    (path / "README.md").write_text("r\n")
    (path / ".gitignore").write_text(".glyph/\n")
    for d in ("ui", "api"):
        (path / d).mkdir()
        (path / d / ".keep").write_text("")
    if components:
        m = path / "docs" / "components"
        m.mkdir(parents=True)
        (m / "manifest.json").write_text(json.dumps({"version": 1, "components": [
            {"id": "ui", "name": "UI", "paths": ["ui"]},
            {"id": "api", "name": "API", "paths": ["api"]}]}))
    _git("add", "-A", cwd=path)
    _git("commit", "-qm", "base", cwd=path)
    return path


def _tree(repo, leaves, after=()):
    """`leaves`: [(id, component, body)] under one root, in that order. Every leaf says
    `after=[]` (it may run beside the others) unless `after=None` leaves it unstated."""
    bp = BlueprintStore(str(repo / ".glyph"))
    bp.write_node("s1", TaskNode(id="root", title="Root", children=[i for i, _, _ in leaves]))
    for nid, comp, body in leaves:
        bp.write_node("s1", TaskNode(id=nid, title=f"Task {nid}", parent="root", body=body,
                                     components=[comp] if comp else [], acceptance="it is written",
                                     after=None if after is None else list(after)))
    return bp


def _branches(repo):
    return [b.strip() for b in _git("branch", "--list", "glyph/sub/*", "--format=%(refname:short)",
                                    cwd=repo).splitlines() if b.strip()]


def _worktree_dirs():
    root = Path(config.GLYPH_HOME) / "worktrees"
    return [p for p in root.glob("*/*")] if root.exists() else []


def _server(parallel, sid="test-leaves"):
    return ModelServer(sid, "Test", f"http://{sid}.invalid", "", parallel)


class _NullStore:
    def render_context(self, disabled=None): return ""
    def list_skills(self): return []
    def read_memory(self): return {"global": [], "project": []}
    def context_facts(self, disabled=None): return [], 0


class _StubArgs(BaseModel):
    text: str = ""


class _ShellArgs(BaseModel):
    command: str = ""
    workdir: str | None = None
    background: bool = False


class _Shell(Tool):
    """`shell`, standing in for any tool a component boundary cannot confine at the call site: it
    runs `command` with a real /bin/sh, wherever the engine pointed it (`cwd`) — no approvals."""
    name = "shell"
    description = "stand-in shell"
    args_model = _ShellArgs

    def __init__(self):
        self.read_only = False
        self.cwd = None

    async def run(self, args):
        cwd = args.workdir or self.cwd
        p = subprocess.run(args.command, shell=True, cwd=cwd, capture_output=True, text=True)
        return {"ok": p.returncode == 0, "exit_code": p.returncode, "output": p.stdout + p.stderr}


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


_DO = re.compile(r"^DO: (WRITE|SHELL) (\S+?)=(\S*)$", re.M)
#: Every directive of a leaf, in order: its own write (the first WRITE/SHELL) and any `DO: RUN <cmd>`.
_ANY = re.compile(r"^DO: (?:(WRITE|SHELL) (\S+?)=(\S*)|RUN (.+))$", re.M)


class _Leaves:
    """A leaf whose body says `DO: WRITE <path>=<text>` writes that with `files`, waits until
    `barrier` leaves are waiting together (`peak` records how many ever were), and reports. Anything
    else — the lead, a verifier — gets "Done."."""

    def __init__(self, parallel=4, barrier=0, hang=(), fail=(), server=None, on_wait=None,
                 seq=None, default="Done.", verdict=None):
        self.model = "m0"
        self.server = server or _server(parallel)
        self.barrier = barrier
        self.hang = set(hang)
        self.fail = set(fail)
        self.on_wait = on_wait
        self.waiting = 0
        self.peak = 0
        self.all_in = asyncio.Event()
        self.results: dict[str, dict] = {}
        self.reported: set = set()
        self.prompts: dict[str, str] = {}
        self.seq = {k: list(v) for k, v in (seq or {}).items()}   # path → the text of each attempt
        self.attempts: dict[str, list[str]] = {}
        self.system: dict[str, str] = {}
        self.default = default
        self.verdict = verdict or (lambda system, first: "GODKENDT")
        self.verifier_prompts: list[str] = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None,
                       **kw):
        first = _first_user(messages)
        system = "\n".join(str(x.get("content") or "") for x in messages if x.get("role") == "system")
        if "You are an independent verifier" in system:
            self.verifier_prompts.append(system)
            return AssistantTurn(content=self.verdict(system, first), tool_calls=[])
        m = _DO.search(first)
        if not m:
            return AssistantTurn(content=self.default, tool_calls=[])
        how, path, text = m.group(1), m.group(2), m.group(3)
        self.prompts[path] = first
        self.system[path] = "\n".join(str(x.get("content") or "") for x in messages
                                      if x.get("role") == "system")
        tool_msgs = [x for x in messages if x.get("role") == "tool"]
        if not tool_msgs:
            if path in self.fail:
                raise RuntimeError("the model server went away")
            if self.seq.get(path):
                text = self.seq[path].pop(0)
            self.attempts.setdefault(path, []).append(text)
            n = sum(len(v) for v in self.attempts.values())
            calls = []
            # the first DO line is the leaf's own (its attempts, its barrier); any more are written too
            own = False
            for i, x in enumerate(_ANY.finditer(first)):
                h, pth, txt, cmd = x.group(1), x.group(2), x.group(3), x.group(4)
                if h and not own:
                    own, txt = True, text          # the leaf's own write: this attempt's text
                cid = f"{'w' if h == 'WRITE' else 's'}{n}-{i}-{abs(hash((pth, txt, cmd))) % 100000}"
                if cmd:
                    calls.append(ToolCall(cid, "shell", json.dumps({"command": cmd})))
                elif h == "SHELL":
                    calls.append(ToolCall(cid, "shell", json.dumps({"command": (
                        f"mkdir -p \"$(dirname '{pth}')\" && printf '%s\\n' '{txt}' > '{pth}'")})))
                else:
                    calls.append(ToolCall(cid, "files", json.dumps(
                        {"action": "write", "path": pth, "content": txt + "\n"})))
            return AssistantTurn(content="", tool_calls=calls)
        text = self.attempts.get(path, [text])[-1]
        if (path, text) in self.reported:  # asked again after its report: nothing more to do
            return AssistantTurn(content=f"wrote {path}", tool_calls=[])
        self.reported.add((path, text))
        self.results[path] = json.loads(tool_msgs[-len(_ANY.findall(first))]["content"])
        self.waiting += 1
        self.peak = max(self.peak, self.waiting)
        try:
            if self.on_wait is not None:
                await self.on_wait(path)
            if self.barrier:
                if self.waiting >= self.barrier:
                    self.all_in.set()
                try:
                    async with asyncio.timeout(3):
                        await self.all_in.wait()
                except TimeoutError:
                    pass
            if path in self.hang:
                await asyncio.sleep(30)
        finally:
            self.waiting -= 1
        return AssistantTurn(content=f"wrote {path}", tool_calls=[])


class _Approvals:
    """Someone to ask: a blocked task raises its card (approvals=None skips it silently)."""
    def deny_session(self, session_id):
        pass


async def _plan_run(llm, work_dir, *, box=None, llm_factory=None, db=None, events=None,
                    registries=None, until=None, load=None, approvals=None, verify_enabled=None,
                    run_mode="execute_plan", context_limit=8192):
    d = db or await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "S", kind="execution")
    await d.set_session_working_dir("s1", str(work_dir))
    events = events if events is not None else []
    registries = registries if registries is not None else []

    def _factory(store, disabled):
        made = {"delegate": DelegateTool, "files": FilesTool, "shell": _Shell}
        reg = ToolRegistry([made[n]() if n in made else _Named(n)
                            for n in ("delegate", "files", "shell", "python", "code_search",
                                      "preview", "delegation_read")
                            if n not in (disabled or set())])
        registries.append(reg)
        return reg

    kroot = Path(str(work_dir) + "-knowledge")
    eng = Engine(db=d, llm_factory=llm_factory or (lambda model=None: llm),
                 registry_factory=_factory,
                 store_factory=lambda pid, eid=None: KnowledgeStore(str(kroot / "g"), str(kroot / "p")),
                 broadcast=lambda data: events.append(data), approvals=approvals,
                 reflect_enabled=lambda: False, verify_enabled=verify_enabled, max_steps=8,
                 context_limit=context_limit)
    if box is not None:
        box["e"] = eng
    eng.repo_locks = RepoLocks()

    async def _go():
        tok = _ms.SERVER_LOAD.register_run()        # as the queue worker counts every run
        try:
            async with eng.repo_locks.for_roots([str(work_dir)]):   # and holds its repository
                await eng._run(WorkItem("s1", "p1", "Run the plan", think=False,
                                        run_mode=run_mode))
            if load is not None:
                load["branches_after"] = dict(_ms.SERVER_LOAD._runs[tok].branches)
        finally:
            _ms.SERVER_LOAD.release(tok)
    task = asyncio.create_task(_go())
    if until is not None:
        await until(task, eng)
    async with asyncio.timeout(40):
        try:
            await task
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
    return d, events, registries


def _new_commits(repo, base):
    return _git("rev-list", "--reverse", f"{base}..HEAD", cwd=repo).split()


async def test_two_independent_leaves_overlap_and_both_land(tmp_path):
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    bp = _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    llm = _Leaves(barrier=2)
    d, events, _ = await _plan_run(llm, repo)

    assert llm.peak == 2                                        # both in flight at once
    new = _new_commits(repo, base)
    assert len(new) == 2
    msgs = [_git("log", "-1", "--format=%B", s, cwd=repo) for s in new]
    # They land in the order they finish, which the barrier leaves open: both, once each.
    assert sorted(m.splitlines()[0][:6] for m in msgs) == ["Task a", "Task b"]
    assert all("Glyph-Subagent: " in m for m in msgs)
    assert (repo / "ui" / "x").read_text() == "X\n" and (repo / "api" / "y").read_text() == "Y\n"
    assert bp.get_node("s1", "a").status == "done" and bp.get_node("s1", "b").status == "done"
    assert _git("status", "--porcelain", cwd=repo) == ""
    assert _worktree_dirs() == [] and _branches(repo) == []
    rows = {r["node_id"]: r for r in await d.list_delegations("s1")}
    assert rows["a"]["status"] == "done" and "Landed on master" in rows["a"]["result"]
    started = [e for e in events if e.get("type") == "delegation_started"]
    assert all((e.get("branch") or "").startswith("glyph/sub/") for e in started)


async def test_unstated_after_is_todays_sequential_run(tmp_path):
    repo = _repo(tmp_path / "repo")
    _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")], after=None)
    llm = _Leaves(barrier=2)
    _, events, _ = await _plan_run(llm, repo)
    assert llm.peak == 1
    assert not (Path(config.GLYPH_HOME) / "worktrees").exists()
    assert all(e.get("branch") is None for e in events if e.get("type") == "delegation_started")
    status = _git("status", "--porcelain", cwd=repo)          # uncommitted in the checkout, as today
    assert "ui/x" in status and "api/y" in status


async def test_a_dirty_checkout_is_sequential(tmp_path):
    repo = _repo(tmp_path / "repo")
    (repo / "scratch.txt").write_text("unsaved\n")
    _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    llm = _Leaves(barrier=2)
    await _plan_run(llm, repo)
    assert llm.peak == 1
    assert not (Path(config.GLYPH_HOME) / "worktrees").exists()


async def test_a_fennara_run_is_sequential(tmp_path, monkeypatch):
    from glyph.agent import engine_detect
    monkeypatch.setattr(engine_detect, "is_godot_fennara", lambda *a, **k: True)
    repo = _repo(tmp_path / "repo")
    _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    llm = _Leaves(barrier=2)
    await _plan_run(llm, repo)
    assert llm.peak == 1
    assert not (Path(config.GLYPH_HOME) / "worktrees").exists()


async def test_width_comes_from_the_execution_server(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    main = _Leaves(barrier=2, server=_server(4, "orch"))
    execu = _Leaves(barrier=2, server=_server(1, "exec"))
    monkeypatch.setattr(config, "EXECUTION_MODEL", "exec-model")
    await _plan_run(main, repo, llm_factory=lambda m: execu if m == "exec-model" else main)
    assert execu.peak == 1 and main.peak == 0
    assert not (Path(config.GLYPH_HOME) / "worktrees").exists()


async def test_a_conflicting_leaf_is_blocked_with_its_branch_named_and_one_card(tmp_path):
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    bp = _tree(repo, [("a", "ui", "DO: WRITE README.md=one"), ("b", "api", "DO: WRITE README.md=two")])
    llm = _Leaves(barrier=2)
    d, events, _ = await _plan_run(llm, repo, approvals=_Approvals())

    assert llm.peak == 2
    # They land in the order they finish, which the barrier leaves open: the first lands, the
    # second conflicts with it.
    first, second = ("a", "b") if bp.get_node("s1", "a").status == "done" else ("b", "a")
    assert (repo / "README.md").read_text() == {"a": "one\n", "b": "two\n"}[first]
    assert len(_new_commits(repo, base)) == 1
    assert bp.get_node("s1", first).status == "done"
    assert bp.get_node("s1", second).status == "blocked"
    kept = _branches(repo)
    assert len(kept) == 1
    row_b = next(r for r in await d.list_delegations("s1") if r["node_id"] == second)
    assert kept[0] == f"glyph/sub/{row_b['id']}"
    assert kept[0] in row_b["result"]
    blocked = [e for e in events if e.get("type") == "blocked_task"]
    assert len(blocked) == 1 and blocked[0]["task_id"] == second
    assert kept[0] in blocked[0]["feedback"]
    assert not [e for e in events if e.get("type") == "branch_conflict"]
    assert _git("status", "--porcelain", cwd=repo) == ""
    assert _worktree_dirs() == []


async def test_stop_mid_wave_leaves_no_running_row_no_worktree_and_names_kept_branches(tmp_path):
    repo = _repo(tmp_path / "repo")
    bp = _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    box: dict = {}
    llm = _Leaves(hang={"ui/x", "api/y"})
    head = _git("rev-parse", "HEAD", cwd=repo)

    async def until(task, eng):
        async with asyncio.timeout(10):
            while len(llm.results) < 2:
                await asyncio.sleep(0.02)
        await asyncio.sleep(0.1)
        eng.request_stop("s1")

    d, events, _ = await _plan_run(llm, repo, box=box, until=until)
    rows = await d.list_delegations("s1")
    assert rows and all(r["status"] == "stopped" for r in rows), [(r["status"], r["result"]) for r in rows]
    kept = _branches(repo)
    assert len(kept) == 2
    for r in rows:
        assert f"glyph/sub/{r['id']}" in r["result"]
    assert bp.get_node("s1", "a").status == "todo" and bp.get_node("s1", "b").status == "todo"
    assert _git("rev-parse", "HEAD", cwd=repo) == head
    assert _worktree_dirs() == []


async def test_each_leaf_is_wired_with_its_own_component_scope(tmp_path):
    repo = _repo(tmp_path / "repo")
    _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    registries: list = []
    llm = _Leaves(barrier=2)
    await _plan_run(llm, repo, registries=registries)
    scopes = []
    for reg in registries:
        fl = reg.get("files")
        sc = getattr(fl, "component_scope", None) if fl is not None else None
        if sc:
            scopes.append(tuple(sc["ids"]))
    assert sorted(scopes) == [("api",), ("ui",)]
    assert llm.results["ui/x"]["ok"] and llm.results["api/y"]["ok"]


async def test_a_branch_leaf_is_not_offered_preview(tmp_path):
    repo = _repo(tmp_path / "repo")
    _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    registries: list = []
    await _plan_run(_Leaves(barrier=2), repo, registries=registries)
    leaf_regs = [r for r in registries if getattr(r.get("files"), "component_scope", None)]
    assert len(leaf_regs) == 2
    assert all(r.get("preview") is None for r in leaf_regs)
    assert all(r.get("delegation_read") is not None for r in leaf_regs)


async def test_other_runs_see_a_waves_leaves_on_the_server(tmp_path):
    repo = _repo(tmp_path / "repo")
    _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y"),
                 ("c", "db", "DO: WRITE db/z=Z")])
    (repo / "db").mkdir()
    (repo / "db" / ".keep").write_text("")
    m = repo / "docs" / "components" / "manifest.json"
    data = json.loads(m.read_text())
    data["components"].append({"id": "db", "name": "DB", "paths": ["db"]})
    m.write_text(json.dumps(data))
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", "db", cwd=repo)
    S = _server(8, "shared")
    seen: dict = {}

    async def on_wait(path):
        if llm.waiting < 3 or "others" in seen:     # measured once all three leaves are in flight
            return
        async def other_run():
            tok = _ms.SERVER_LOAD.register_run(S)
            try:
                seen["others"] = _ms.SERVER_LOAD.others(S)
            finally:
                _ms.SERVER_LOAD.release(tok)
        await asyncio.get_running_loop().create_task(other_run(), context=__import__("contextvars").Context())

    llm = _Leaves(barrier=3, server=S, on_wait=on_wait)
    load: dict = {}
    await _plan_run(llm, repo, load=load)
    assert llm.peak == 3
    assert seen["others"] >= 3 + 1                  # three leaves and the plan run's orchestrator
    assert load["branches_after"] == {}             # every leaf's registration ended with it


async def test_a_crashing_leaf_releases_its_registration(tmp_path):
    repo = _repo(tmp_path / "repo")
    _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    S = _server(4, "crashy")
    llm = _Leaves(server=S, fail={"ui/x"})
    load: dict = {}
    await _plan_run(llm, repo, load=load)
    assert load["branches_after"] == {}


def _gated_writes(d):
    """Every ENDING write of a delegation row (status not `running`) waits for `gate`; `writing`
    is set when the first one starts."""
    gate, writing = asyncio.Event(), asyncio.Event()
    orig = d.set_delegation_result

    async def slow(did, status, result, *a, **k):
        if status != "running":
            writing.set()
            await gate.wait()
        return await orig(did, status, result, *a, **k)
    d.set_delegation_result = slow
    return gate, writing


async def _cancel_twice_during_the_write(task, writing, gate, ready):
    async with asyncio.timeout(10):
        await ready()
    task.cancel()                                    # the Stop's cancel …
    async with asyncio.timeout(10):
        await writing.wait()
    await asyncio.sleep(0.05)
    task.cancel()                                    # … and the run's own, as it leaves
    await asyncio.sleep(0.05)
    gate.set()


async def test_a_second_cancel_during_the_leaf_row_write_still_ends_the_row(tmp_path):
    repo = _repo(tmp_path / "repo", components=False)          # a sequential plan leaf
    _tree(repo, [("a", "", "DO: WRITE ui/x=X")])
    d = await Database.connect(":memory:")
    gate, writing = _gated_writes(d)
    llm = _Leaves(hang={"ui/x"})

    async def ready():
        while "ui/x" not in llm.results:
            await asyncio.sleep(0.02)

    async def until(task, eng):
        await _cancel_twice_during_the_write(task, writing, gate, ready)

    await _plan_run(llm, repo, db=d, until=until)
    rows = await d.list_delegations("s1")
    assert rows and all(r["status"] != "running" for r in rows), [r["status"] for r in rows]


class _Delegator(_Leaves):
    """The orchestrator asks for one plain (non-branch) delegate, then answers."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.asked = False

    async def complete(self, messages, tools, **kw):
        if _DO.search(_first_user(messages)):
            return await super().complete(messages, tools, **kw)
        if not self.asked:
            self.asked = True
            return AssistantTurn(content="", tool_calls=[ToolCall(
                "c1", "delegate", json.dumps({"task": "DO: WRITE ui/x=X"}))])
        return AssistantTurn(content="Done.", tool_calls=[])


async def test_a_second_cancel_during_a_delegate_result_write_still_ends_the_row(tmp_path):
    repo = _repo(tmp_path / "repo", components=False)
    d = await Database.connect(":memory:")
    gate, writing = _gated_writes(d)
    llm = _Delegator()

    async def ready():
        while "ui/x" not in llm.results:
            await asyncio.sleep(0.02)

    async def until(task, eng):
        await _cancel_twice_during_the_write(task, writing, gate, ready)

    await _plan_run(llm, repo, db=d, until=until, run_mode="normal")
    rows = await d.list_delegations("s1")
    assert rows and all(r["status"] != "running" for r in rows), [r["status"] for r in rows]


async def test_what_the_brief_calls_done_is_in_the_worktree(tmp_path, monkeypatch):
    """Width 2, three leaves: the third starts once the first has finished and settled. What its
    brief says about each sibling must match the commit its worktree was made from, whenever that
    landing happens."""
    from glyph.agent import worktrees as wtmod
    repo = _repo(tmp_path / "repo")
    (repo / "db").mkdir()
    (repo / "db" / ".keep").write_text("")
    m = repo / "docs" / "components" / "manifest.json"
    data = json.loads(m.read_text())
    data["components"].append({"id": "db", "name": "DB", "paths": ["db"]})
    m.write_text(json.dumps(data))
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", "db", cwd=repo)
    bp = _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y"),
                      ("c", "db", "DO: WRITE db/z=Z")])

    landed_a = asyncio.Event()
    prepares: list[str] = []
    real_prepare, real_land = wtmod.prepare, wtmod._commit_landing

    async def prepare(repo_, key, data_dir, **kw):
        prepares.append(key)
        if len(prepares) == 3:
            # the third leaf's worktree: give the first leaf's landing every chance to slip in
            # between this leaf's brief and its worktree
            try:
                async with asyncio.timeout(3):
                    await landed_a.wait()
            except TimeoutError:
                pass
        return await real_prepare(repo_, key, data_dir, **kw)

    async def land_(*a, **k):
        out = await real_land(*a, **k)
        landed_a.set()
        return out

    monkeypatch.setattr(wtmod, "prepare", prepare)
    monkeypatch.setattr(wtmod, "_commit_landing", land_)

    c_seen: dict = {}
    c_done = asyncio.Event()

    async def on_wait(path):
        if path == "api/y":                        # b runs until c has looked
            try:
                async with asyncio.timeout(10):
                    await c_done.wait()
            except TimeoutError:
                pass
        if path == "db/z":
            wt = re.search(r"fresh git worktree at (\S+?), on the branch", llm.system[path]).group(1)
            brief = llm.prompts[path]
            c_seen["brief"] = brief
            c_seen["ui/x"] = (Path(wt) / "ui" / "x").exists()
            c_seen["api/y"] = (Path(wt) / "api" / "y").exists()
            c_done.set()

    llm = _Leaves(parallel=2, on_wait=on_wait)
    await _plan_run(llm, repo)
    assert landed_a.is_set()                           # a landing really happened meanwhile
    brief = c_seen["brief"]
    lines = brief.splitlines()
    a_in = any(ln.startswith("  ✓ Task a") for ln in lines) or any(
        ln.startswith("In your checkout, not yet checked:") and "Task a" in ln for ln in lines)
    a_running = any(ln.startswith("Running at the same time") and "Task a" in ln for ln in lines)
    assert not (a_in and a_running), brief
    assert c_seen["ui/x"] == a_in                  # what the brief says of a is what the worktree holds
    assert c_seen["api/y"] is False                # a running sibling's work is never there
    assert not any(ln.startswith("  ✓ Task b") for ln in lines)
    assert all(bp.get_node("s1", i).status == "done" for i in "abc")


async def test_a_wave_names_every_leaf_running_at_once(tmp_path):
    repo = _repo(tmp_path / "repo")
    _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    llm = _Leaves(barrier=2)
    _, events, _ = await _plan_run(llm, repo)
    phases = [e for e in events if e.get("type") == "activity_phase" and e.get("phase") == "execute"]
    assert any(e["title"] == "Task b" and e["running"] == ["Task a"] for e in phases), phases
    assert all(isinstance(e.get("running"), list) for e in phases)


async def test_a_task_that_waits_for_a_blocked_one_is_named_in_one_notice(tmp_path):
    repo = _repo(tmp_path / "repo")
    bp = BlueprintStore(str(repo / ".glyph"))
    bp.write_node("s1", TaskNode(id="root", title="Root", children=["a", "b"]))
    bp.write_node("s1", TaskNode(id="a", title="Task a", parent="root", body="DO: WRITE ui/x=X",
                                 acceptance="it is written", after=[]))
    bp.write_node("s1", TaskNode(id="b", title="Task b", parent="root", body="DO: WRITE api/y=Y",
                                 acceptance="it is written", after=["a"]))
    llm = _Leaves(verdict=lambda system, first: "Nothing was written.\nAFVIST")
    _, events, _ = await _plan_run(llm, repo, verify_enabled=lambda: True)
    assert bp.get_node("s1", "a").status == "blocked"
    assert bp.get_node("s1", "b").status == "todo"
    assert "api/y" not in llm.attempts                  # b never started
    waits = [e.get("message", "") for e in events if e.get("type") == "notice"
             and "can never start" in e.get("message", "")]
    assert waits == ["These tasks can never start, because what they wait for did not finish: "
                     "b waits for a"]
