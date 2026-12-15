"""A finished task is judged where its work is, not in the session's folder.

Measured on a project of four sibling repositories (Acme): the session sat in one of them, and
- task 05's acceptance ("node monitor-queue.js starts without a ReferenceError") became a synthesized
  `file_exists:monitor-queue.js`, checked in the session's repository, where that file never lived;
  the task blocked four times while the fix sat committed in the sibling that holds the file;
- task 08's verifier was told to verify "this workspace", searched only the session's repository and
  rejected work committed in a sibling.

Real git repositories under tmp_path, real engine plan runs. Repository names here are the test's
own; nothing in the code knows any of them.
"""
import subprocess
from pathlib import Path

import pytest_asyncio

from glyph.agent import accept_runner as ar
from glyph.agent import dev_env
from glyph.agent.deliverable import deliverable_census
from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn
from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    (root / "README.md").write_text("x\n")
    _git(root, "add", "README.md")
    _git(root, "commit", "-qm", "base")
    return root


def _commit(root: Path, rel: str, body: str = "// fixed\n"):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    _git(root, "add", rel)
    _git(root, "commit", "-qm", f"add {rel}")


# ═══ the pieces ════════════════════════════════════════════════════════════════════════════════

async def _never():
    raise AssertionError("asked where else to look although the session folder held the path")


def _runner(log, home=None):
    """The engine's `run_command`: the session folder unless told `cwd`."""
    async def run_command(cmd, cwd=None):
        log.append((cmd, cwd))
        return await _sh(cmd, cwd or home)
    return run_command


async def _sh(cmd, cwd):
    p = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


async def _no_http(url):
    return None


async def test_a_synthesized_file_found_in_a_repository_the_task_changed_passes_and_says_where(tmp_path):
    api, render = tmp_path / "api", tmp_path / "render"
    api.mkdir(); render.mkdir()
    (render / "monitor-queue.js").write_text("// fixed\n")

    async def elsewhere():
        return [("render", str(render))], [("api", str(api)), ("render", str(render))]

    out = await ar.run_synthesized_checks(
        [ar.extract_path_check("node monitor-queue.js starter uden ReferenceError")], str(api),
        elsewhere=elsewhere, run_command=_runner([]), http_get=_no_http)
    r = out["results"][0]
    assert r["passed"] is True and r["found_in"] == "render"
    assert ar.format_results(out) == "✓ file_exists:monitor-queue.js — found in render"


async def test_a_synthesized_file_that_exists_nowhere_still_fails(tmp_path):
    api, render = tmp_path / "api", tmp_path / "render"
    api.mkdir(); render.mkdir()

    async def elsewhere():
        return [("render", str(render))], [("render", str(render))]

    out = await ar.run_synthesized_checks(
        [{"type": "file_exists", "path": "monitor-queue.js", "name": "file_exists:monitor-queue.js"}],
        str(api), elsewhere=elsewhere, run_command=_runner([]), http_get=_no_http)
    r = out["results"][0]
    assert r["passed"] is False and "found_in" not in r
    assert r["output"] == "missing: monitor-queue.js (not in api, render)"


async def test_the_session_folder_is_asked_first_and_alone_when_it_holds_the_path(tmp_path):
    api = tmp_path / "api"
    api.mkdir()
    (api / "monitor-queue.js").write_text("x")
    log = []
    out = await ar.run_synthesized_checks(
        [{"type": "file_exists", "path": "monitor-queue.js", "name": "f"},
         {"type": "command", "command": "sh -c 'test -f monitor-queue.js'", "name": "c"}],
        str(api), elsewhere=_never, run_command=_runner(log, str(api)), http_get=_no_http)
    assert [r["passed"] for r in out["results"]] == [True, True]
    assert all("found_in" not in r for r in out["results"])
    assert log == [("sh -c 'test -f monitor-queue.js'", None)]       # exactly as run_checks runs it


async def test_one_repository_collapses_to_exactly_run_checks(tmp_path):
    """Nowhere else to look — or only the repository that holds the session folder itself."""
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    (repo / "other.js").write_text("x")             # at the repository's top, not in the session folder
    checks = [{"type": "file_exists", "path": "other.js", "name": "file_exists:other.js"},
              {"type": "command", "command": "node missing.js", "name": "acceptance: node missing.js"}]

    async def elsewhere():
        return [("repo", str(repo))], [("repo", str(repo))]

    log_a, log_b = [], []
    got = await ar.run_synthesized_checks(checks, str(repo / "sub"), elsewhere=elsewhere,
                                          run_command=_runner(log_a), http_get=_no_http)
    want = await ar.run_checks(checks, str(repo / "sub"), run_command=_runner(log_b), http_get=_no_http)
    assert got == want and log_a == log_b == [("node missing.js", None)]


async def test_a_synthesized_command_runs_in_the_repository_that_holds_its_file(tmp_path):
    api, render = tmp_path / "api", tmp_path / "render"
    api.mkdir(); render.mkdir()
    (render / "tool.sh").write_text("pwd\n")

    async def elsewhere():
        return [("render", str(render))], [("api", str(api)), ("render", str(render))]

    log = []
    out = await ar.run_synthesized_checks(
        [ar.extract_command_check("Run `sh tool.sh` from the project root; exit code is 0.")], str(api),
        elsewhere=elsewhere, run_command=_runner(log), http_get=_no_http)
    r = out["results"][0]
    assert log == [("sh tool.sh", str(render))]
    assert r["passed"] is True and r["found_in"] == "render" and r["cwd"] == str(render)
    assert str(render.resolve()) in r["output"] or str(render) in r["output"]
    assert ar.format_results(out) == "✓ acceptance: sh tool.sh — ran in render"


async def test_a_command_that_moves_itself_is_run_as_written(tmp_path):
    """`cd api && test -f y.txt` was written from the session folder; its path is relative to the
    `cd`. Moved to the repository that holds y.txt, it would `cd api` from inside api and fail."""
    proj = tmp_path / "proj"
    (proj / "api").mkdir(parents=True)
    (proj / "api" / "y.txt").write_text("B")
    log = []
    out = await ar.run_synthesized_checks(
        [{"type": "command", "command": "cd api && test -f y.txt", "name": "c"}], str(proj),
        elsewhere=_never, run_command=_runner(log, str(proj)), http_get=_no_http)
    assert log == [("cd api && test -f y.txt", None)] and out["results"][0]["passed"] is True


async def test_a_command_whose_file_is_nowhere_is_not_judged_rather_than_failed(tmp_path):
    api, render = tmp_path / "api", tmp_path / "render"
    api.mkdir(); render.mkdir()

    async def elsewhere():
        return [("render", str(render))], [("render", str(render))]

    log = []
    out = await ar.run_synthesized_checks(
        [{"type": "command", "command": "node monitor-queue.js", "name": "acceptance: node monitor-queue.js"}],
        str(api), elsewhere=elsewhere, run_command=_runner(log), http_get=_no_http)
    r = out["results"][0]
    assert log == []                                         # never run in a guessed place
    assert r["passed"] is None and r["unjudged"] is True
    assert "monitor-queue.js" in r["broken"]
    # the session folder is named as a folder, the others as places looked in — never all of them
    # as "repositories", which a plain parent folder is not (round 3)
    assert "the session folder (api)" in r["broken"] and "(render)" in r["broken"], r["broken"]
    assert "repositories (" not in r["broken"]
    assert ar.format_results(out).startswith("⚠ acceptance: node monitor-queue.js could not be judged — ")


async def test_a_command_naming_no_file_follows_the_one_repository_the_task_changed(tmp_path):
    api, render, socket = tmp_path / "api", tmp_path / "render", tmp_path / "socket"
    for d in (api, render, socket):
        d.mkdir()
    parts = [("api", str(api)), ("render", str(render)), ("socket", str(socket))]
    check = {"type": "command", "command": "true", "name": "acceptance: true"}

    async def only_render():
        return [("render", str(render))], parts

    async def session_too():
        return [("api", str(api)), ("render", str(render))], parts

    async def two_others():
        return [("render", str(render)), ("socket", str(socket))], parts

    log = []
    await ar.run_synthesized_checks([check], str(api), elsewhere=only_render,
                                    run_command=_runner(log), http_get=_no_http)
    await ar.run_synthesized_checks([check], str(api), elsewhere=session_too,
                                    run_command=_runner(log), http_get=_no_http)
    assert log == [("true", str(render)), ("true", None)]
    out = await ar.run_synthesized_checks([check], str(api), elsewhere=two_others,
                                          run_command=_runner(log), http_get=_no_http)
    assert len(log) == 2 and out["results"][0]["unjudged"] is True
    assert "render, socket" in out["results"][0]["broken"]


def test_the_verifier_is_told_a_check_was_not_judged_not_that_it_failed():
    text = ar.acceptance_with_broken_checks("it starts", [
        {"name": "c", "command": "node x.js", "broken": "nothing says where", "unjudged": True}])
    assert ar.UNJUDGED_CHECKS_HEADER in text and ar.BROKEN_CHECKS_HEADER not in text
    assert "points at the check itself" not in text and "- nothing says where" in text


async def test_which_repositories_a_task_changed_session_first(tmp_path):
    api, render, socket = _repo(tmp_path / "api"), _repo(tmp_path / "render"), _repo(tmp_path / "socket")
    tops = await dev_env.project_repositories([str(render), str(api), str(socket)])
    assert dev_env.repositories_holding(["../render/a.js"], tops, str(api)) == [str(render)]
    assert dev_env.repositories_holding(["../render/a.js", "x.php"], tops, str(api)) == [str(api), str(render)]
    assert dev_env.repositories_holding([], tops, str(api)) == []


def test_the_census_finds_a_promised_file_in_the_repository_the_task_changed(tmp_path):
    api, render = tmp_path / "api", tmp_path / "render"
    api.mkdir(); render.mkdir()
    (api / "app.php").write_text("<?php\n")
    (render / "monitor-queue.js").write_text("// fixed\n")
    node = TaskNode(id="05", title="Fix", status="done",
                    acceptance="node monitor-queue.js starter uden ReferenceError",
                    touched=["../render/monitor-queue.js"])
    kw = dict(baseline_owned=False, extract_path_check=ar.extract_path_check)
    assert deliverable_census([node], str(api), **kw).missing == ["monitor-queue.js"]   # as before
    got = deliverable_census([node], str(api), elsewhere=lambda n: [str(render)], **kw)
    assert got.ok and got.missing == []
    truly = deliverable_census([node], str(api), elsewhere=lambda n: [str(api)], **kw)
    assert truly.missing == ["monitor-queue.js"]                       # nowhere is still nowhere


async def test_code_search_may_be_pointed_at_another_repository_of_the_project(tmp_path):
    from glyph.builtin.tools import CodeSearchArgs, CodeSearchTool
    api, render, elsewhere = tmp_path / "api", tmp_path / "render", tmp_path / "elsewhere"
    for d in (api, render, elsewhere):
        d.mkdir()
    (render / "monitor-queue.js").write_text("const queueName = 1\n")
    (elsewhere / "x.js").write_text("const queueName = 2\n")
    cs = CodeSearchTool()
    cs.cwd = str(api)
    refused = await cs.run(CodeSearchArgs(pattern="queueName", path=str(render)))
    assert refused["ok"] is False                                      # as before: no parts given
    cs.part_roots = [str(api), str(render)]
    found = await cs.run(CodeSearchArgs(pattern="queueName", path=str(render)))
    assert found["ok"] is True and "monitor-queue.js" in str(found)
    outside = await cs.run(CodeSearchArgs(pattern="queueName", path=str(elsewhere)))
    assert outside["ok"] is False


# ═══ through the real engine ═══════════════════════════════════════════════════════════════════

@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class _Worker:
    def __init__(self, act):
        self.act = act

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.act()
        return AssistantTurn(content="Done.", tool_calls=[])


def _red_suite(monkeypatch, tmp_path):
    """The session repository's own suite, red before the task and after it: skipped, so it neither
    vouches nor blocks — the shape that left the synthesized path check as the only signal."""
    script = tmp_path / "suite.sh"
    script.write_text("exit 1\n")
    monkeypatch.setattr(ar, "detect_project_checks",
                        lambda wd: [{"type": "command", "cmd": f"sh {script}", "name": "project suite"}])


async def _plan(db, tmp_path, monkeypatch, *, node, act, judge=(True, "APPROVED"), parts=True,
                fake_verifier=True, registry_factory=None, run_judge=None, prepare=None):
    from glyph.builtin.tools import DelegateTool
    from glyph.tools.base import ToolRegistry
    proj = tmp_path / "proj"
    api, render = _repo(proj / "api"), _repo(proj / "render")
    if prepare is not None:
        prepare(api, render)
    await db.create_project("p1", "P")
    if parts:
        await db.create_part("p1", "api", str(api))
        await db.create_part("p1", "render", str(render))
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(api))
    store = BlueprintStore(resolve_blueprint_base(str(api), str(tmp_path / "p")))
    store.write_node("s1", node)
    asked = []

    async def verifier(history, *, task="", acceptance="", node_id="", **kw):
        asked.append({"node": node_id, "acceptance": acceptance, **kw})
        return judge

    engine = Engine(db=db, llm_factory=lambda model=None: _Worker(lambda: act(api, render)),
                    registry_factory=registry_factory or (
                        lambda store=None, disabled=None: ToolRegistry([DelegateTool()])),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False,
                    verify_enabled=lambda: True, approvals=None)
    if fake_verifier:
        monkeypatch.setattr(engine, "_make_verifier", lambda *a, **k: verifier)
    if run_judge is not None:
        monkeypatch.setattr(engine, "_run_judge", run_judge)
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle(timeout=120)
    return store, asked, api, render


def _fix_in_render(api, render):
    if not (render / "monitor-queue.js").exists():
        _commit(render, "monitor-queue.js")


TASK_05 = "node monitor-queue.js starter uden ReferenceError, og køen bliver overvåget"


async def test_engine_task_05_a_fix_committed_in_a_sibling_repository_is_not_blocked(db, tmp_path, monkeypatch):
    _red_suite(monkeypatch, tmp_path)
    store, asked, api, render = await _plan(
        db, tmp_path, monkeypatch, act=_fix_in_render,
        node=TaskNode(id="05", title="Fix monitor-queue.js", acceptance=TASK_05, checks=[]))
    node = store.get_node("s1", "05")
    smoke = next(r for r in node.check_results if r.get("type") == "file_exists")
    assert smoke["passed"] is True and smoke["found_in"] == "render", node.check_results
    assert node.status == "done", (node.status, node.check_results)
    # the verifier was told where the work is — by name, path and what git shows changed there
    where = asked[0].get("where", "")
    assert "render — " + str(render) in where and "add monitor-queue.js" in where, where
    # what it calls the task's changes includes earlier attempts, and it says so
    assert "including any earlier attempt" in where, where
    assert store.get_plan_record("s1").get("census") is None          # the census found it too


async def test_engine_a_file_that_exists_nowhere_still_blocks(db, tmp_path, monkeypatch):
    _red_suite(monkeypatch, tmp_path)

    def act(api, render):
        if not (render / "other.js").exists():
            _commit(render, "other.js")

    store, asked, _api, _render = await _plan(
        db, tmp_path, monkeypatch, act=act,
        node=TaskNode(id="05", title="Fix monitor-queue.js", acceptance=TASK_05, checks=[]))
    node = store.get_node("s1", "05")
    smoke = next(r for r in node.check_results if r.get("type") == "file_exists")
    assert smoke["passed"] is False and smoke["output"].startswith("missing: monitor-queue.js")
    assert node.status != "done"


async def test_engine_a_check_the_planner_wrote_keeps_the_session_folder(db, tmp_path, monkeypatch):
    _red_suite(monkeypatch, tmp_path)
    store, asked, _api, _render = await _plan(
        db, tmp_path, monkeypatch, act=_fix_in_render,
        node=TaskNode(id="05", title="Fix monitor-queue.js", acceptance=TASK_05,
                      checks=[{"type": "file_exists", "path": "monitor-queue.js",
                               "name": "planner: monitor-queue.js"}]))
    node = store.get_node("s1", "05")
    planned = next(r for r in node.check_results if r.get("name") == "planner: monitor-queue.js")
    assert planned["passed"] is False and "found_in" not in planned
    assert node.status != "done"


async def test_engine_a_synthesized_command_runs_in_the_sibling_that_holds_its_file(db, tmp_path, monkeypatch):
    _red_suite(monkeypatch, tmp_path)

    def act(api, render):
        if not (render / "tool.sh").exists():
            _commit(render, "tool.sh", "pwd\n")

    store, asked, _api, render = await _plan(
        db, tmp_path, monkeypatch, act=act,
        node=TaskNode(id="08", title="Cleanup script",
                      acceptance="Run `sh tool.sh` from the project root; exit code is 0.", checks=[]))
    node = store.get_node("s1", "08")
    cmd = next(r for r in node.check_results if r.get("name", "").startswith("acceptance: sh tool.sh"))
    assert cmd["passed"] is True and cmd["found_in"] == "render" and cmd["cwd"] == str(render)
    assert node.status == "done", node.check_results


async def test_engine_the_census_looks_where_the_task_worked(db, tmp_path, monkeypatch):
    """Verified by a check the planner wrote (so the leaf closes), then judged as a whole: the census
    read the promise `monitor-queue.js` in the session folder only and blocked the finished plan."""
    store, asked, _api, _render = await _plan(
        db, tmp_path, monkeypatch, act=_fix_in_render,
        node=TaskNode(id="05", title="Fix monitor-queue.js", acceptance=TASK_05,
                      checks=[{"type": "command", "cmd": "true", "name": "planner: true"}]))
    assert store.get_node("s1", "05").status == "done"
    assert store.get_plan_record("s1").get("census") is None


async def test_engine_the_real_verifier_names_the_sibling_and_can_read_it(db, tmp_path, monkeypatch):
    from glyph.agent import events as ev
    from glyph.builtin.tools import CodeSearchArgs, CodeSearchTool, DelegateTool, FilesTool
    from glyph.tools.base import ToolRegistry
    _red_suite(monkeypatch, tmp_path)
    seen = {}

    async def run_judge(did, task, judge_llm, sub_registry, sub_emit, **kw):
        seen["task"] = task
        render = Path(seen["render"])
        files = sub_registry.get("files")
        seen["files_reads_sibling"] = files._within_base(render / "monitor-queue.js")
        cs = sub_registry.get("code_search")
        seen["search"] = await cs.run(CodeSearchArgs(pattern="fixed", path=str(render)))
        sub_emit(ev.AssistantMessageComplete(content="APPROVED\nmonitor-queue.js is there"))

    def act(api, render):
        seen["render"] = str(render)
        _fix_in_render(api, render)

    store, _asked, api, render = await _plan(
        db, tmp_path, monkeypatch, act=act, fake_verifier=False, run_judge=run_judge,
        registry_factory=lambda store=None, disabled=None: ToolRegistry(
            [DelegateTool(), FilesTool(), CodeSearchTool()]),
        node=TaskNode(id="05", title="Fix monitor-queue.js", acceptance=TASK_05, checks=[]))
    task = seen.get("task", "")
    assert "WHERE THE WORK IS" in task and f"render — {render}" in task, task
    assert "Verify the work in this workspace" not in task
    assert seen["files_reads_sibling"] is True
    assert seen["search"]["ok"] is True and "monitor-queue.js" in str(seen["search"])
    assert store.get_node("s1", "05").status == "done"


async def test_engine_one_repository_reads_exactly_as_before(db, tmp_path, monkeypatch):
    """No parts: the sibling is not the project's, nothing is looked for there, and the verifier is
    told nothing new."""
    _red_suite(monkeypatch, tmp_path)
    store, asked, _api, _render = await _plan(
        db, tmp_path, monkeypatch, act=_fix_in_render, parts=False,
        node=TaskNode(id="05", title="Fix monitor-queue.js", acceptance=TASK_05, checks=[]))
    node = store.get_node("s1", "05")
    smoke = next(r for r in node.check_results if r.get("type") == "file_exists")
    assert smoke["passed"] is False and smoke["output"] == "missing: monitor-queue.js"
    assert node.status != "done"
    assert all("where" not in a for a in asked)


async def test_engine_one_repository_a_file_in_the_session_passes_with_no_note(db, tmp_path, monkeypatch):
    _red_suite(monkeypatch, tmp_path)

    def act(api, render):
        if not (api / "monitor-queue.js").exists():
            _commit(api, "monitor-queue.js")

    store, asked, _api, _render = await _plan(
        db, tmp_path, monkeypatch, act=act,
        node=TaskNode(id="05", title="Fix monitor-queue.js", acceptance=TASK_05, checks=[]))
    node = store.get_node("s1", "05")
    smoke = next(r for r in node.check_results if r.get("type") == "file_exists")
    assert smoke["passed"] is True and "found_in" not in smoke
    assert node.status == "done"
    assert asked and all("where" not in a for a in asked)    # only its own repository changed


# ═══ review round 1 ════════════════════════════════════════════════════════════════════════════

def _tool_in_render_before_the_run(api, render):
    _commit(render, "tool.sh", "exit 0\n")


def _noop(api, render):
    pass


async def test_engine_a_command_found_only_in_a_repository_the_task_did_not_change_never_vouches(
        db, tmp_path, monkeypatch):
    """C1: a no-op task, a `tool.sh` that was in a sibling before it started. Resolved through the
    "every part" tier it ran green there — and closed the task with no verifier asked. It may run, it
    may never be the evidence that closes the task: the verifier decides, and its no holds — the
    rescue before blocking leans on the same stamp and must not overrule it."""
    store, asked, _api, _render = await _plan(
        db, tmp_path, monkeypatch, act=_noop, prepare=_tool_in_render_before_the_run,
        judge=(False, "AFVIST — nothing was done"),
        node=TaskNode(id="08", title="Cleanup script",
                      acceptance="Run `sh tool.sh` from the project root; exit code is 0.", checks=[]))
    node = store.get_node("s1", "08")
    cmd = next(r for r in node.check_results if r.get("name", "").startswith("acceptance: sh tool.sh"))
    assert cmd["passed"] is True and cmd["found_in"] == "render"
    assert "render, which this task did not change" in cmd.get("not_the_work", ""), cmd
    assert not cmd.get("self_authored"), cmd          # it is not the task's own check (N2)
    assert [a["node"] for a in asked].count("08") >= 1, asked          # the verifier was asked
    assert node.status != "done", (node.status, node.check_results)   # …its no held, rescue included


async def test_unit_a_parts_tier_hit_is_marked_and_a_changed_tier_hit_is_not(tmp_path):
    api, render, socket = tmp_path / "api", tmp_path / "render", tmp_path / "socket"
    for d in (api, render, socket):
        d.mkdir()
    (render / "a.js").write_text("x")
    (socket / "b.js").write_text("x")
    log = []

    async def elsewhere():
        return [("socket", str(socket))], [("render", str(render)), ("socket", str(socket))]

    out = await ar.run_synthesized_checks(
        [{"type": "command", "command": "true a.js", "name": "a"},
         {"type": "command", "command": "true b.js", "name": "b"},
         {"type": "file_exists", "path": "a.js", "name": "f"}],
        str(api), elsewhere=elsewhere, run_command=_runner(log), http_get=_no_http)
    a, b, f = out["results"]
    assert a["not_the_work"] == "ran in render, which this task did not change"
    assert "not_the_work" not in b
    assert f["not_the_work"] == "found in render, which this task did not change"


def _green_suite(monkeypatch, tmp_path, only=None):
    """Every repository's suite green — or only the one whose folder is named `only`."""
    script = tmp_path / "green.sh"
    script.write_text("exit 0\n")
    monkeypatch.setattr(ar, "detect_project_checks",
                        lambda wd: [{"type": "command", "cmd": f"sh {script}", "name": "project suite"}]
                        if only is None or Path(wd).name == only else [])


async def test_engine_the_session_suite_does_not_vouch_for_work_done_only_in_a_sibling(
        db, tmp_path, monkeypatch):
    """I1: the session repository's own suite, green, closed a task whose every change was in a
    sibling. It said nothing about that work. (The sibling has no suite of its own here — with one,
    that suite judges instead: see the work-suite tests below.)"""
    _green_suite(monkeypatch, tmp_path, only="api")

    def act(api, render):
        if not (render / "queue.js").exists():
            _commit(render, "queue.js")

    store, asked, _api, _render = await _plan(
        db, tmp_path, monkeypatch, act=act, judge=(False, "AFVIST — the queue is not watched"),
        node=TaskNode(id="09", title="Watch the queue", acceptance="The queue is watched.", checks=[]))
    node = store.get_node("s1", "09")
    suite = next(r for r in node.check_results if r.get("name") == "project suite")
    assert suite["passed"] is True and not suite.get("self_authored"), suite
    assert "changed nothing in api" in suite.get("not_the_work", ""), suite
    assert "09" in [a["node"] for a in asked]
    assert node.status != "done"


async def test_engine_the_session_suite_still_vouches_when_the_task_worked_there(db, tmp_path, monkeypatch):
    _green_suite(monkeypatch, tmp_path)

    def act(api, render):
        if not (api / "queue.php").exists():
            _commit(api, "queue.php", "<?php\n")

    store, asked, _api, _render = await _plan(
        db, tmp_path, monkeypatch, act=act, judge=(False, "AFVIST"),
        node=TaskNode(id="09", title="Watch the queue", acceptance="The queue is watched.", checks=[]))
    node = store.get_node("s1", "09")
    assert node.status == "done" and asked == []                       # as before


async def test_engine_one_repository_never_works_out_where_the_work_is(db, tmp_path, monkeypatch):
    """M1: with no other repository, there is nowhere else to look — the tree is not fingerprinted
    again per verification to find that out."""
    calls = []
    real = dev_env.project_repositories

    async def counting(roots):
        calls.append(roots)
        return await real(roots)

    monkeypatch.setattr(dev_env, "project_repositories", counting)
    _red_suite(monkeypatch, tmp_path)

    def act(api, render):
        if not (api / "queue.php").exists():
            _commit(api, "queue.php", "<?php\n")

    store, asked, _api, _render = await _plan(
        db, tmp_path, monkeypatch, act=act, parts=False,
        node=TaskNode(id="09", title="Watch the queue", acceptance="The queue is watched.", checks=[]))
    assert store.get_node("s1", "09").status == "done" and asked
    assert calls == []


async def test_unit_a_command_is_placed_by_the_first_file_it_names(tmp_path):
    """M2a: `--config package.json` is in the session folder; the script it runs is not."""
    api, render = tmp_path / "api", tmp_path / "render"
    api.mkdir(); render.mkdir()
    (api / "package.json").write_text("{}")
    (render / "monitor-queue.js").write_text("x")

    async def elsewhere():
        return [("render", str(render))], [("render", str(render))]

    log = []
    await ar.run_synthesized_checks(
        [{"type": "command", "command": "true monitor-queue.js --config package.json", "name": "c"}],
        str(api), elsewhere=elsewhere, run_command=_runner(log), http_get=_no_http)
    assert log == [("true monitor-queue.js --config package.json", str(render))]


async def test_unit_commands_that_set_their_own_directory_run_as_written(tmp_path):
    """M2b: every way a command names where it runs, not only `cd x &&`."""
    api, render = tmp_path / "api", tmp_path / "render"
    api.mkdir(); render.mkdir()
    (render / "a.js").write_text("x")              # a lure: relocating would find it here

    async def elsewhere():
        return [("render", str(render))], [("render", str(render))]

    cmds = ["git -C sub log a.js", "make -C sub a.js", "npm --prefix sub run a.js",
            "npm --prefix=sub run a.js", "yarn --cwd sub node a.js", "pnpm --dir sub exec a.js",
            "bash -c 'cd sub && node a.js'", "cd sub\nnode a.js", "true; cd sub; node a.js"]
    for cmd in cmds:
        log = []
        await ar.run_synthesized_checks([{"type": "command", "command": cmd, "name": "c"}], str(api),
                                        elsewhere=elsewhere, run_command=_runner(log, str(api)),
                                        http_get=_no_http)
        assert log == [(cmd, None)], (cmd, log)


async def test_engine_a_nested_clone_in_one_repository_is_not_another_place_to_look(db, tmp_path, monkeypatch):
    """M5: a single repository with a vendored clone inside it. The clone is not a registered part,
    so a synthesized path is judged in the session folder exactly as before."""
    _red_suite(monkeypatch, tmp_path)

    def prepare(api, render):
        _repo(api / "vendor" / "clone")

    def act(api, render):
        (api / "vendor" / "clone" / "lib.js").write_text("// the task's\n")

    store, asked, _api, _render = await _plan(
        db, tmp_path, monkeypatch, act=act, parts=False, prepare=prepare,
        node=TaskNode(id="10", title="Vendor lib", acceptance="lib.js loads", checks=[]))
    node = store.get_node("s1", "10")
    smoke = next(r for r in node.check_results if r.get("type") == "file_exists")
    assert smoke["passed"] is False and smoke["output"] == "missing: lib.js", smoke
    assert all("where" not in a for a in asked)


async def test_unit_a_repository_with_no_starting_point_says_what_was_observed(tmp_path):
    """M6: 'no baseline was recorded' was said for a repository the task's baseline simply had no
    entry for — the caller says which, and the note says only that."""
    repo = _repo(tmp_path / "r")
    (repo / "new.js").write_text("x")
    text = await dev_env.changes_since_note(
        str(repo), None, missing="the task's starting point has no entry for this repository")
    assert "no baseline was recorded" not in text
    assert text.startswith("the task's starting point has no entry for this repository")
    assert "new.js" in text


async def test_engine_a_nested_clone_is_not_a_repository_of_the_project_with_parts_either(
        db, tmp_path, monkeypatch):
    """M5, where the short-circuit does not apply: registered parts, and a clone nested inside the
    session's repository that is not one of them. Only registered parts are places to look."""
    _red_suite(monkeypatch, tmp_path)

    def prepare(api, render):
        _repo(api / "vendor" / "clone")

    def act(api, render):
        (api / "vendor" / "clone" / "lib.js").write_text("// the task's\n")

    store, asked, _api, _render = await _plan(
        db, tmp_path, monkeypatch, act=act, prepare=prepare,
        node=TaskNode(id="10", title="Vendor lib", acceptance="lib.js loads", checks=[]))
    node = store.get_node("s1", "10")
    smoke = next(r for r in node.check_results if r.get("type") == "file_exists")
    assert smoke["passed"] is False and "found_in" not in smoke, smoke
    assert all("where" not in a for a in asked)


# ═══ review round 2: repositories, not folders ═════════════════════════════════════════════════

from tests.backend.test_parallel_leaves import _Leaves, _plan_run            # noqa: E402


def _part_repo(path: Path) -> Path:
    """A part: a git repository on a branch, its task tree ignored (so a copy can be made of it)."""
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "master")
    _git(path, "config", "user.email", "t@t")
    _git(path, "config", "user.name", "t")
    _git(path, "config", "commit.gpgsign", "false")
    (path / "README.md").write_text("r\n")
    (path / ".gitignore").write_text(".glyph/\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", "base")
    return path


async def _project(tmp_path, names=("web", "api")):
    """A project whose parts are sibling git repositories under a parent folder that is not one."""
    parent = tmp_path / "proj"
    parent.mkdir()
    roots = {n: _part_repo(parent / n) for n in names}
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    for n, r in roots.items():
        await d.create_part("p1", n, str(r))
    return d, parent, roots


def _tree(base, leaves, after=None):
    """`leaves`: [(id, part, body, checks)] under one root, in that order; the tree lives where the
    run's working folder `base` puts it. `after=[]` says each waits for nothing (a parallel run)."""
    bp = BlueprintStore(str(base / ".glyph"))
    bp.write_node("s1", TaskNode(id="root", title="Root", children=[leaf[0] for leaf in leaves]))
    for nid, part, body, checks in leaves:
        bp.write_node("s1", TaskNode(id=nid, title=f"Task {nid}", parent="root", body=body,
                                     part=part, checks=list(checks), acceptance="it is written",
                                     after=None if after is None else list(after)))
    return bp

RUN_TOOL = "Run `sh tool.sh` from the project root; exit code is 0."


def _no_suites(monkeypatch):
    monkeypatch.setattr(ar, "detect_project_checks", lambda wd: [])


async def test_engine_n1_parent_folder_layout_a_sequential_leaf_is_looked_for_in_its_part(
        tmp_path, monkeypatch):
    """N1: the session is a folder ABOVE several repositories (not one itself). Every root is below
    it, which the short-circuit read as "one repository" — and `sh tool.sh` ran in the parent, exit
    127, a machine rejection the rescue could not undo. It is in api, where the task worked."""
    _no_suites(monkeypatch)
    d, parent, roots = await _project(tmp_path)
    _commit(roots["api"], "tool.sh", "exit 0\n")
    bp = _tree(parent, [("a", "", "DO: WRITE api/y.txt=B", [])])
    a = bp.get_node("s1", "a")
    a.acceptance = RUN_TOOL
    bp.write_node("s1", a)
    await _plan_run(_Leaves(), parent, db=d)
    a = bp.get_node("s1", "a")
    cmd = next(r for r in a.check_results if r.get("name", "").startswith("acceptance: sh tool.sh"))
    assert cmd["passed"] is True and cmd["found_in"] == "api", a.check_results
    assert not cmd.get("not_the_work"), cmd                    # the task worked in api
    assert a.status == "done", (a.status, a.check_results)


async def test_engine_n1_tasks_side_by_side_in_copies_are_looked_for_where_they_landed(
        tmp_path, monkeypatch):
    """N1, a parallel run: two tasks in different repositories work side by side, each in its own
    copy of the project, and land; each is then judged in the project itself, where a check read
    out of prose resolves from the run's (parent) folder and must still find `tool.sh` in api."""
    _no_suites(monkeypatch)
    d, parent, roots = await _project(tmp_path)
    _commit(roots["api"], "tool.sh", "exit 0\n")
    bp = _tree(parent, [("a", "web", "DO: WRITE web/x.txt=A", []),
                        ("b", "api", "DO: WRITE api/y.txt=B", [])], after=[])
    b = bp.get_node("s1", "b")
    b.acceptance = RUN_TOOL
    bp.write_node("s1", b)
    llm = _Leaves(barrier=2)
    _d, events, _ = await _plan_run(llm, parent, db=d)
    assert llm.peak == 2, llm.peak                             # side by side, not one at a time
    assert (roots["web"] / "x.txt").read_text() == "A\n"         # each landed in its own repository
    assert (roots["api"] / "y.txt").read_text() == "B\n"
    b = bp.get_node("s1", "b")
    cmd = next(r for r in b.check_results if r.get("name", "").startswith("acceptance: sh tool.sh"))
    assert cmd["passed"] is True and cmd["found_in"] == "api", b.check_results
    assert not cmd.get("not_the_work"), cmd                    # b's work landed in api
    assert b.status == "done", (b.status, b.check_results)
    assert bp.get_node("s1", "a").status == "done", bp.get_node("s1", "a")


async def test_engine_n1_the_census_in_a_parent_folder_layout_looks_in_the_parts(tmp_path, monkeypatch):
    """N1, the census: every root is below the parent, which is not "one repository". The walk of
    the parent skips build output, so a promised `build/lib.js` the task produced in api was only
    findable by asking api itself."""
    _no_suites(monkeypatch)
    d, parent, roots = await _project(tmp_path)
    bp = _tree(parent, [("a", "", "DO: WRITE api/build/lib.js=L",
                         [{"type": "command", "cmd": "true", "name": "planner: true"}])])
    a = bp.get_node("s1", "a")
    a.acceptance = "build/lib.js is produced"
    bp.write_node("s1", a)
    await _plan_run(_Leaves(), parent, db=d)
    assert bp.get_node("s1", "a").status == "done"
    assert (roots["api"] / "build" / "lib.js").exists()
    assert bp.get_plan_record("s1").get("census") is None, bp.get_plan_record("s1")


async def test_engine_n3_a_subfolder_session_and_work_elsewhere_in_the_same_repository(
        db, tmp_path, monkeypatch):
    """N3 (probe B2): one repository, no parts, the session in repo/app, the task commits only
    repo/lib/x.js. The suite of the session's folder is the same repository's — it vouches as
    before, and nothing says "another repository"."""
    _green_suite(monkeypatch, tmp_path)
    from glyph.builtin.tools import DelegateTool
    from glyph.tools.base import ToolRegistry
    repo = _repo(tmp_path / "repo")
    (repo / "app").mkdir()
    (repo / "app" / "index.php").write_text("<?php\n")
    _git(repo, "add", "app/index.php")
    _git(repo, "commit", "-qm", "app")
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(repo / "app"))
    store = BlueprintStore(resolve_blueprint_base(str(repo / "app"), str(tmp_path / "p")))
    store.write_node("s1", TaskNode(id="09", title="Lib", acceptance="The lib is there.", checks=[]))
    asked = []

    async def verifier(history, *, task="", acceptance="", node_id="", **kw):
        asked.append(node_id)
        return False, "AFVIST"

    def act():
        if not (repo / "lib" / "x.js").exists():
            _commit(repo, "lib/x.js")

    engine = Engine(db=db, llm_factory=lambda model=None: _Worker(act),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False,
                    verify_enabled=lambda: True, approvals=None)
    monkeypatch.setattr(engine, "_make_verifier", lambda *a, **k: verifier)
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle(timeout=120)
    node = store.get_node("s1", "09")
    suite = next(r for r in node.check_results if r.get("name") == "project suite")
    assert not suite.get("not_the_work") and not suite.get("self_authored"), suite
    assert node.status == "done" and asked == [], (node.status, asked)


async def test_engine_n4_parts_that_are_subfolders_of_one_repository(db, tmp_path, monkeypatch):
    """N4: parts api=mono/api and web=mono/web, the session in mono/api. The task commits
    web/lib.js; web/tool.sh was there before. It ran in web, where the task DID work: not marked."""
    _red_suite(monkeypatch, tmp_path)
    from glyph.builtin.tools import DelegateTool
    from glyph.tools.base import ToolRegistry
    mono = _repo(tmp_path / "mono")
    for sub in ("api", "web"):
        (mono / sub).mkdir()
        (mono / sub / "README.md").write_text(sub)
    _commit(mono, "web/tool.sh", "exit 0\n")
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(mono / "api"))
    await db.create_part("p1", "web", str(mono / "web"))
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(mono / "api"))
    store = BlueprintStore(resolve_blueprint_base(str(mono / "api"), str(tmp_path / "p")))
    store.write_node("s1", TaskNode(id="08", title="Cleanup", acceptance=RUN_TOOL, checks=[]))
    asked = []

    async def verifier(history, *, task="", acceptance="", node_id="", **kw):
        asked.append(node_id)
        return False, "AFVIST"

    def act():
        if not (mono / "web" / "lib.js").exists():
            _commit(mono, "web/lib.js")

    engine = Engine(db=db, llm_factory=lambda model=None: _Worker(act),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False,
                    verify_enabled=lambda: True, approvals=None)
    monkeypatch.setattr(engine, "_make_verifier", lambda *a, **k: verifier)
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle(timeout=120)
    node = store.get_node("s1", "08")
    cmd = next(r for r in node.check_results if r.get("name", "").startswith("acceptance: sh tool.sh"))
    assert cmd["passed"] is True and cmd["found_in"] == "web", node.check_results
    assert not cmd.get("not_the_work"), cmd
    assert node.status == "done", (node.status, node.check_results, asked)


def test_n2_the_verdict_does_not_call_a_check_from_elsewhere_the_tasks_own():
    results = [{"type": "command", "name": "c", "passed": True, "output": "",
                "not_the_work": "ran in render, which this task did not change"}]
    passed, warnings, independent = ar.accept_verdict(results, is_own=ar.not_independent)
    assert passed is True and independent is False
    assert not any("task's own" in w for w in warnings), warnings
    assert warnings == ["no check passed in a place this task changed — the ones that passed ran "
                        "where it changed nothing, so nothing independent has vouched for it"]
    assert ar.not_independent({"self_authored": "x"}) and ar.not_independent({"not_the_work": "y"})
    assert not ar.not_independent({"passed": True})


# ═══ review round 3 ════════════════════════════════════════════════════════════════════════════

async def test_engine_mono_with_the_session_at_the_top_looks_in_the_part_the_task_worked_in(
        db, tmp_path, monkeypatch):
    """The session at the repository's TOP, parts mono/api and mono/web. Every root is below the
    session and in one repository — still not "nowhere else": `sh tool.sh` is in web, where the task
    worked, not at the top where it ran and failed, machine-blocked with no verifier asked."""
    _red_suite(monkeypatch, tmp_path)
    from glyph.builtin.tools import DelegateTool
    from glyph.tools.base import ToolRegistry
    mono = _repo(tmp_path / "mono")
    for sub in ("api", "web"):
        (mono / sub).mkdir()
        (mono / sub / "README.md").write_text(sub)
    _commit(mono, "web/tool.sh", "exit 0\n")
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(mono / "api"))
    await db.create_part("p1", "web", str(mono / "web"))
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(mono))
    store = BlueprintStore(resolve_blueprint_base(str(mono), str(tmp_path / "p")))
    store.write_node("s1", TaskNode(id="08", title="Cleanup", acceptance=RUN_TOOL, checks=[]))

    async def verifier(history, *, task="", acceptance="", node_id="", **kw):
        return False, "AFVIST"

    def act():
        if not (mono / "web" / "lib.js").exists():
            _commit(mono, "web/lib.js")

    engine = Engine(db=db, llm_factory=lambda model=None: _Worker(act),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False,
                    verify_enabled=lambda: True, approvals=None)
    monkeypatch.setattr(engine, "_make_verifier", lambda *a, **k: verifier)
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    await engine.queue_idle(timeout=120)
    node = store.get_node("s1", "08")
    cmd = next(r for r in node.check_results if r.get("name", "").startswith("acceptance: sh tool.sh"))
    assert cmd["passed"] is True and cmd["found_in"] == "web", node.check_results
    assert not cmd.get("not_the_work"), cmd
    assert node.status == "done", (node.status, node.check_results)


async def test_unit_unreadable_changes_are_not_called_unchanged(tmp_path):
    """What the task changed could not be read: the hit stays non-independent, and says what is
    known instead of claiming the task did not change the place."""
    api, render = tmp_path / "api", tmp_path / "render"
    api.mkdir(); render.mkdir()
    (render / "tool.sh").write_text("exit 0\n")

    async def elsewhere():
        return [], [("render", str(render))], None

    out = await ar.run_synthesized_checks(
        [{"type": "command", "command": "sh tool.sh", "name": "c"},
         {"type": "file_exists", "path": "tool.sh", "name": "f"}],
        str(api), elsewhere=elsewhere, run_command=_runner([]), http_get=_no_http)
    c, f = out["results"]
    assert c["not_the_work"] == "ran in render; this task's changes could not be read"
    assert f["not_the_work"] == "found in render; this task's changes could not be read"
    assert ar.not_independent(c)


# ═══ the committed-work pointer names only a repository the landing moved ══════════════════════
# (Their files are `.dat`: a `.txt` is a document, verified claim by claim since 2026-10-17, and these
# tests are about which range the verifier is pointed at, not about how a document is checked.)

def _head(repo: Path) -> str:
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()


def _by_task(prompts):
    """The verifier's (system prompt, task message) of each task, by the task's title as it is
    quoted there."""
    out = {}
    for system, first in prompts:
        for nid in ("a", "b"):
            if f"Task {nid}" in first or f"Task {nid}" in system:
                out.setdefault(nid, []).append((system, first))
    return out


async def test_engine_a_task_that_landed_only_in_a_sibling_is_not_pointed_at_an_empty_diff(
        tmp_path, monkeypatch):
    """The session in proj/api, render a part, copies on: `b` lands ONLY in render. Its verifier was
    told "the change is `git diff <api head>..HEAD`" — empty in api, the session's repository, the
    exact read that calls work "nothing changed". It is pointed at render's range, where the landing
    moved HEAD; `a`, which landed in api, keeps the api pointer it always had."""
    _no_suites(monkeypatch)
    d, parent, roots = await _project(tmp_path, names=("api", "render"))
    api, render = roots["api"], roots["render"]
    _commit(render, "render.js")       # two repositories made alike in one second share a hash
    api_base, render_base = _head(api), _head(render)
    assert api_base != render_base
    bp = BlueprintStore(str(api / ".glyph"))
    bp.write_node("s1", TaskNode(id="root", title="Root", children=["a", "b"]))
    for nid, body in (("a", "DO: WRITE a.dat=A"), ("b", "DO: WRITE ../render/b.dat=B")):
        bp.write_node("s1", TaskNode(id=nid, title=f"Task {nid}", parent="root", body=body,
                                     acceptance="it is written", after=[]))
    seen = []
    llm = _Leaves(barrier=2, verdict=lambda system, first: (
        seen.append((system, first)) or "The work is there.\nGODKENDT"))
    await _plan_run(llm, api, db=d, verify_enabled=lambda: True)
    assert (render / "b.dat").read_text() == "B\n" and (api / "a.dat").read_text() == "A\n"
    assert bp.get_node("s1", "a").status == "done" and bp.get_node("s1", "b").status == "done"
    render_head = _head(render)
    prompts = _by_task(seen)
    assert prompts.get("a") and prompts.get("b"), [f for _s, f in seen]
    for system, first in prompts["b"]:
        # never the session repository's range: nothing of b's is in it
        assert "The change is `git diff " not in system, system
        assert api_base not in system and _head(api) not in system, system
        assert f"git -C {render} diff {render_base}..{render_head}" in system, system
        assert "WHERE THE WORK IS" in first and f"render — {render}" in first, first
    for system, _first in prompts["a"]:
        assert f"The change is `git diff {api_base}..HEAD`" in system, system
        assert f"git -C {render}" not in system, system


async def test_engine_one_repository_keeps_the_pointer_it_always_had(tmp_path, monkeypatch):
    """No parts, one repository: each landed task is pointed at `git diff <its pre>..HEAD`, exactly
    as before, and at no other repository."""
    _no_suites(monkeypatch)
    repo = _part_repo(tmp_path / "repo")
    base = _head(repo)
    bp = BlueprintStore(str(repo / ".glyph"))
    bp.write_node("s1", TaskNode(id="root", title="Root", children=["a", "b"]))
    for nid, body in (("a", "DO: WRITE a.dat=A"), ("b", "DO: WRITE b.dat=B")):
        bp.write_node("s1", TaskNode(id=nid, title=f"Task {nid}", parent="root", body=body,
                                     acceptance="it is written", after=[]))
    seen = []
    llm = _Leaves(barrier=2, verdict=lambda system, first: (
        seen.append((system, first)) or "The work is there.\nGODKENDT"))
    await _plan_run(llm, repo, verify_enabled=lambda: True)
    assert bp.get_node("s1", "a").status == "done" and bp.get_node("s1", "b").status == "done"
    prompts = _by_task(seen)
    assert prompts.get("a") and prompts.get("b"), [f for _s, f in seen]
    every = [s for s, _f in prompts["a"] + prompts["b"]]
    assert all("The change is `git diff " in s and "git -C " not in s for s in every), every
    assert any(f"The change is `git diff {base}..HEAD`" in s for s in every)


def _ranges_in(system: str, top: Path) -> list[tuple[str, str]]:
    """Every `git -C <top> diff A..B` range the prompt points at."""
    import re
    import shlex
    return re.findall(rf"git -C {re.escape(shlex.quote(str(top)))} diff ([0-9a-f]+)\.\.([0-9a-f]+)",
                      system)


def _rev_list(repo: Path, a: str, b: str) -> list[str]:
    return subprocess.run(["git", "-C", str(repo), "rev-list", f"{a}..{b}"], check=True,
                          capture_output=True, text=True).stdout.split()


def _commit_touching(repo: Path, rel: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%H", "--", rel], check=True,
                          capture_output=True, text=True).stdout.strip()


async def _wait_for(pred, seconds=20):
    import asyncio
    async with asyncio.timeout(seconds):
        while not pred():
            await asyncio.sleep(0.05)


async def test_engine_a_retried_task_is_pointed_at_each_of_its_own_landings_never_between(
        tmp_path, monkeypatch):
    """`b` lands in render, is rejected, and lands again; between the two, render moves for a
    reason that is not b's (a commit of `other.js`). A range from b's first landing to its last
    would hold that commit and call it b's change: each landing of b is pointed at on its own, and
    the commit between them is inside none of them.

    (Within one run another TASK's landing cannot fall between them: a task's retries land inside
    its own settle, and settles are one at a time — measured, c landed after both of b's. Anything
    else that moves the repository can, which is what the in-between commit stands for.)"""
    _no_suites(monkeypatch)
    d, parent, roots = await _project(tmp_path, names=("api", "render"))
    api, render = roots["api"], roots["render"]
    _commit(render, "render.js")
    bp = BlueprintStore(str(api / ".glyph"))
    bp.write_node("s1", TaskNode(id="root", title="Root", children=["a", "b"]))
    for nid, body in (("a", "DO: WRITE a.dat=A"), ("b", "DO: WRITE ../render/b.dat=B")):
        bp.write_node("s1", TaskNode(id=nid, title=f"Task {nid}", parent="root", body=body,
                                     acceptance="it is written", after=[]))
    seen, judged = [], {"b": 0}

    def verdict(system, first):
        seen.append((system, first))
        if "Task b" in first:
            judged["b"] += 1
            if judged["b"] == 1:
                _commit(render, "other.js")               # render moves between b's landings
                return "b.dat says B1, not what was asked.\nAFVIST"
        return "The work is there.\nGODKENDT"

    llm = _Leaves(barrier=2, seq={"../render/b.dat": ["B1", "B2"]}, verdict=verdict)
    await _plan_run(llm, api, db=d, verify_enabled=lambda: True)
    assert (render / "b.dat").read_text() == "B2\n", llm.attempts
    assert judged["b"] == 2 and bp.get_node("s1", "b").status == "done", (judged, bp.get_node("s1", "b"))
    between = _commit_touching(render, "other.js")
    b_commits = subprocess.run(["git", "-C", str(render), "log", "--format=%H", "--", "b.dat"],
                               check=True, capture_output=True, text=True).stdout.split()
    assert len(b_commits) == 2
    # the precondition, proved: the outside commit IS between b's two landings
    assert between in _rev_list(render, b_commits[1], b_commits[0]), (between, b_commits)
    b_last = [s for s, f in seen if "Task b" in f][-1]
    ranges = _ranges_in(b_last, render)
    assert len(ranges) == 2, b_last                      # one per landing of b
    for a, b in ranges:
        assert between not in _rev_list(render, a, b), (ranges, between)
    covered = {x for a, b in ranges for x in _rev_list(render, a, b)}
    assert set(b_commits) <= covered, (b_commits, ranges)
    assert "The change is `git diff " not in b_last, b_last


async def test_engine_one_landing_that_moved_both_repositories_points_at_both(tmp_path, monkeypatch):
    """One task writes in api AND in render: the session's range, as always, and render's own."""
    _no_suites(monkeypatch)
    d, parent, roots = await _project(tmp_path, names=("api", "render"))
    api, render = roots["api"], roots["render"]
    _commit(render, "render.js")
    bp = BlueprintStore(str(api / ".glyph"))
    bp.write_node("s1", TaskNode(id="root", title="Root", children=["a", "e"]))
    for nid, body in (("a", "DO: WRITE a.dat=A\nDO: WRITE ../render/r.dat=R"),
                      ("e", "DO: WRITE e.dat=E")):           # a second task: copies, side by side
        bp.write_node("s1", TaskNode(id=nid, title=f"Task {nid}", parent="root", body=body,
                                     acceptance="it is written", after=[]))
    seen = []
    llm = _Leaves(barrier=2, verdict=lambda system, first: (
        seen.append((system, first)) or "The work is there.\nGODKENDT"))
    await _plan_run(llm, api, db=d, verify_enabled=lambda: True)
    assert (api / "a.dat").exists() and (render / "r.dat").exists()
    assert bp.get_node("s1", "a").status == "done"
    a_api = _commit_touching(api, "a.dat")
    a_render = _commit_touching(render, "r.dat")
    system = [s for s, f in seen if "Task a" in f][-1]
    assert (f"In the session's repository, the change is `git diff {a_api}^..HEAD`" in system
            or f"In the session's repository, the change is `git diff "
               f"{_rev(api, a_api + '^')}..HEAD`" in system), system
    assert _ranges_in(system, render) == [(_rev(render, a_render + "^"), a_render)], system


def _rev(repo: Path, ref: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "rev-parse", ref], check=True,
                          capture_output=True, text=True).stdout.strip()


# ═══ the suite of the repository the work is in ════════════════════════════════════════════════
# A session that sat in the website repository judged all 34 tasks of an admin plan with the
# website's npm test/lint/build — each stamped "not the work" — while the admin repository's own
# phpunit never ran, so every verdict fell to a model (Acme, 2026-10-29).

def _suites_by_folder(monkeypatch, tmp_path, *, render_cmd):
    """api's suite is green and logs where it ran; render's suite is `render_cmd`."""
    ran = tmp_path / "ran.log"
    green = tmp_path / "green.sh"
    green.write_text(f'echo "$PWD" >> {ran}\nexit 0\n')
    monkeypatch.setattr(ar, "detect_project_checks", lambda wd: {
        "api": [{"type": "command", "cmd": f"sh {green}", "name": "api suite"}],
        "render": [{"type": "command", "cmd": render_cmd, "name": "render suite"}],
    }.get(Path(wd).name, []))
    return ran


async def test_engine_work_in_a_sibling_is_judged_by_that_siblings_own_suite(db, tmp_path, monkeypatch):
    ran = _suites_by_folder(monkeypatch, tmp_path, render_cmd="git log --oneline | grep -q queue")

    def act(api, render):
        if not (render / "queue.js").exists():
            _commit(render, "queue.js")

    store, asked, api, render = await _plan(
        db, tmp_path, monkeypatch, act=act, judge=(False, "AFVIST — never asked"),
        node=TaskNode(id="09", title="Watch the queue", acceptance="The queue is watched.", checks=[]))
    node = store.get_node("s1", "09")
    names = [r.get("name") for r in node.check_results]
    suite = next(r for r in node.check_results if r.get("name") == "render suite (render)")
    assert suite["passed"] is True and not ar.not_independent(suite), suite
    assert "api suite" not in names, names                  # the session suite was not even run
    assert not ran.exists() or str(api) not in ran.read_text()
    assert node.status == "done" and asked == []           # a command decided, not a model


async def test_engine_a_regression_in_the_siblings_suite_blocks_without_asking_a_model(
        db, tmp_path, monkeypatch):
    # green before the task (no `broken` file), red after it: the sibling's own regression
    _suites_by_folder(monkeypatch, tmp_path, render_cmd="test ! -f broken")

    def act(api, render):
        (render / "broken").write_text("x\n")               # uncommitted: the baseline is a stash away

    store, asked, _api, render = await _plan(
        db, tmp_path, monkeypatch, act=act, judge=(True, "APPROVED — must not be asked"),
        node=TaskNode(id="09", title="Watch the queue", acceptance="The queue is watched.", checks=[]))
    node = store.get_node("s1", "09")
    suite = next(r for r in node.check_results if r.get("name") == "render suite (render)")
    assert suite["passed"] is False and "REGRESSION" in suite["output"], suite
    assert node.status != "done"
    assert "09" not in [a["node"] for a in asked]
    assert (render / "broken").exists()                     # the stash was put back


async def test_engine_work_in_both_repositories_runs_both_suites(db, tmp_path, monkeypatch):
    ran = _suites_by_folder(monkeypatch, tmp_path, render_cmd="git log --oneline | grep -q queue")

    def act(api, render):
        if not (render / "queue.js").exists():
            _commit(render, "queue.js")
            _commit(api, "queue.php", "<?php\n")

    store, asked, api, _render = await _plan(
        db, tmp_path, monkeypatch, act=act,
        node=TaskNode(id="09", title="Watch the queue", acceptance="The queue is watched.", checks=[]))
    node = store.get_node("s1", "09")
    by_name = {r.get("name"): r for r in node.check_results}
    assert by_name["api suite"]["passed"] is True and not ar.not_independent(by_name["api suite"])
    assert by_name["render suite (render)"]["passed"] is True
    assert str(api) in ran.read_text()
    assert node.status == "done"


async def test_engine_one_repository_runs_only_its_own_suite_as_before(db, tmp_path, monkeypatch):
    _suites_by_folder(monkeypatch, tmp_path, render_cmd="exit 1")

    def act(api, render):
        if not (api / "queue.php").exists():
            _commit(api, "queue.php", "<?php\n")

    store, asked, _api, _render = await _plan(
        db, tmp_path, monkeypatch, act=act, parts=False,
        node=TaskNode(id="09", title="Watch the queue", acceptance="The queue is watched.", checks=[]))
    node = store.get_node("s1", "09")
    assert [r.get("name") for r in node.check_results] == ["api suite"]
    assert node.status == "done"


def _leftover_in_render(api, render):
    (render / "broken").write_text("the person's own unfinished work\n")


async def test_engine_a_siblings_leftover_files_do_not_put_its_suite_on_a_task_that_never_touched_it(
        db, tmp_path, monkeypatch):
    # render's suite is red because of files that were there before the task; the task works in api
    _suites_by_folder(monkeypatch, tmp_path, render_cmd="test ! -f broken")

    def act(api, render):
        if not (api / "queue.php").exists():
            _commit(api, "queue.php", "<?php\n")

    store, asked, _api, render = await _plan(
        db, tmp_path, monkeypatch, act=act, prepare=_leftover_in_render,
        node=TaskNode(id="09", title="Watch the queue", acceptance="The queue is watched.", checks=[]))
    node = store.get_node("s1", "09")
    names = [r.get("name") for r in node.check_results]
    assert "render suite (render)" not in names, names
    assert node.status == "done"
    assert (render / "broken").exists()


async def test_engine_a_task_that_did_nothing_is_not_closed_by_a_siblings_suite(db, tmp_path, monkeypatch):
    # only render has a suite, green: if it ran, it would close the task on its own
    monkeypatch.setattr(ar, "detect_project_checks", lambda wd: (
        [{"type": "command", "cmd": "exit 0", "name": "render suite"}] if Path(wd).name == "render" else []))

    store, asked, _api, _render = await _plan(
        db, tmp_path, monkeypatch, act=lambda api, render: None, prepare=_leftover_in_render,
        judge=(False, "AFVIST — nothing was done"),
        node=TaskNode(id="09", title="Watch the queue", acceptance="The queue is watched.", checks=[]))
    node = store.get_node("s1", "09")
    assert "render suite (render)" not in [r.get("name") for r in node.check_results]
    assert node.status != "done"
    assert "09" in [a["node"] for a in asked]


async def test_engine_a_retry_with_no_picture_of_the_tree_does_not_put_a_siblings_suite_on_it(
        db, tmp_path, monkeypatch):
    """A task that ran before gets a baseline with no picture of the uncommitted tree, and then
    every uncommitted path in every repository is counted as its work (on purpose: there it costs
    only a verification). That over-count must not choose a suite that DECIDES: render's leftover
    file would block this task, which works in api only, without a model ever being asked."""
    _suites_by_folder(monkeypatch, tmp_path, render_cmd="test ! -f broken")

    def act(api, render):
        if not (api / "queue.php").exists():
            _commit(api, "queue.php", "<?php\n")

    store, asked, _api, render = await _plan(
        db, tmp_path, monkeypatch, act=act, prepare=_leftover_in_render,
        node=TaskNode(id="09", title="Watch the queue", acceptance="The queue is watched.", checks=[],
                      result="an earlier attempt"))
    node = store.get_node("s1", "09")
    # the precondition: the over-count happened — render's leftover was counted as this task's
    assert any(p.endswith("render/broken") for p in node.touched), node.touched
    assert "render suite (render)" not in [r.get("name") for r in node.check_results]
    assert node.status == "done"
    assert (render / "broken").exists()
