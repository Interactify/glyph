"""The three things the eye and the gate left open, closed — and what closing them first got wrong.

1. A LATE ADDRESS. `_start_environment` reads a service's pane for its URL once, at ready. A dev
   server whose port opens before its banner prints was ready with no address, and nothing later
   looked again. The first fix looked again at the VISIBLE pane — 80x24, and Vite clears it on every
   hot update — so one edit later the banner was gone and the app was address-less for good. It also
   took an address from a service that had crashed with its window still open.

2. WHAT A TASK WROTE ITSELF. `self_authored` was fed the dirty tree of one repository. The first fix
   took a snapshot when each leaf started — in memory, for one run. That handed a task back its own
   gate on every retry in a later run, after a restart, and in every child of a split; and it could
   not see a task that COMMITTED its own gate, which is exactly what m5-01's sub-agent did
   (`git add -A && git commit`, test file and manifest entry included). The baseline now lives on
   the task, and commits since it count.

3. A MILESTONE THAT WAS NEVER JUDGED. The first sweep let any green command settle a promise in
   prose, erased a NO when a check later went green, recorded a stopped verifier as a NO, judged a
   parent before its children, never re-judged a YES after the work was redone, ran only when the
   whole plan was complete, and left a failed milestone as a dead end. Each of those is pinned below,
   and most of them through the real engine rather than a copy of it.
"""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import pytest_asyncio

from glyph.agent.accept_runner import unverified_container
from glyph.tools.preview import look_at_app


# ═══ 1. a late address ═════════════════════════════════════════════════════════════════════════

class FakeBrowser:
    def __init__(self):
        self.calls = []
        self.closed = False

    async def run(self, args):
        self.calls.append((args.action, getattr(args, "url", None)))
        if args.action == "screenshot":
            return {"ok": True, "screenshot_b64": "PNG"}
        if args.action == "console":
            return {"ok": True, "errors": []}
        return {"ok": True}

    async def close(self):
        self.closed = True


@pytest.fixture
def quick_wait(monkeypatch):
    import glyph.tools.preview as preview_mod
    monkeypatch.setattr(preview_mod, "ADDRESS_POLL", 0.01)
    monkeypatch.setattr(preview_mod, "ADDRESS_WAIT", 0.3)
    return preview_mod


def _status_seq(*answers):
    """A status() that gives these answers in turn, then repeats the last."""
    answers = list(answers)

    async def status():
        return answers.pop(0) if len(answers) > 1 else answers[0]
    return status


def _up(url=""):
    return {"ok": True, "running": True, "services": [{"name": "web", "state": "running"}],
            "preview": {"url": url}}


async def test_an_address_printed_after_ready_is_still_found(quick_wait):
    async def start():
        return {"ok": True, "services": [{"name": "web", "state": "ready"}], "preview": {"url": ""},
                "host_services": 1}

    status = _status_seq({"ok": True, "running": False, "services": []}, _up(), _up(),
                         _up("http://localhost:5173"))
    out = await look_at_app(parts=[("web", "/p")], browser=FakeBrowser(), status=status, start=start)
    assert out["ok"] is True and out["url"] == "http://localhost:5173/"


async def test_a_start_that_half_worked_still_waits_for_the_app_s_own_address(quick_wait):
    """The real shape: one service timed out, the dev server is ready, its banner prints a moment
    later. That used to be refused at once with 'the app would not start'."""
    async def start():
        return {"ok": False, "services": [{"name": "ws", "state": "timeout"},
                                          {"name": "web", "state": "ready"}],
                "preview": {"written": False, "url": ""}, "host_services": 2}

    status = _status_seq({"ok": True, "running": False, "services": []}, _up("http://localhost:5173"))
    out = await look_at_app(parts=[("web", "/p")], browser=FakeBrowser(), status=status, start=start)
    assert out["ok"] is True and out["url"] == "http://localhost:5173/"


async def test_a_start_that_failed_and_never_gave_an_address_names_what_did_not_come_up(quick_wait):
    async def start():
        return {"ok": False, "services": [{"name": "web", "state": "timeout"}],
                "preview": {"url": ""}, "host_services": 1}

    status = _status_seq({"ok": True, "running": False, "services": []}, _up())
    browser = FakeBrowser()
    out = await look_at_app(parts=[("web", "/p")], browser=browser, status=status, start=start)
    assert out["ok"] is False and "web" in out["error"]
    assert browser.calls == []


async def test_an_app_that_stopped_after_starting_is_said_to_have_stopped(quick_wait):
    """Not 'the app is running but never printed an address' after twenty seconds of asking a
    status that said, every time, that nothing was running."""
    async def start():
        return {"ok": True, "services": [], "preview": {"url": ""}, "host_services": 1}

    stopped = {"ok": True, "running": False, "services": [{"name": "web", "state": "stopped"}]}
    out = await look_at_app(parts=[("web", "/p")], browser=FakeBrowser(),
                            status=_status_seq(stopped), start=start)
    assert out["ok"] is False and "stopped" in out["error"] and "web" in out["error"]


async def test_nothing_that_could_print_an_address_is_not_waited_for(monkeypatch):
    import glyph.tools.preview as preview_mod
    monkeypatch.setattr(preview_mod, "ADDRESS_WAIT", 30)
    polls = []

    async def status():
        polls.append(1)
        return {"ok": True, "running": False, "services": []}

    async def start():
        return {"ok": True, "services": [], "preview": {"url": ""}, "host_services": 0}

    out = await asyncio.wait_for(
        look_at_app(parts=[("db", "/p")], browser=FakeBrowser(), status=status, start=start), 2)
    assert out["ok"] is False and len(polls) == 1


class Tmux:
    """tmux as the runner talks to it: argv in, stdout out.

    It resolves a target the way tmux does — `session:window.pane`, split at the FIRST dot, or a
    window id — and a plain capture sees only the last `height` lines of a window while `-S` reaches
    into the history. The first fake returned the whole window for any capture, so a banner that had
    scrolled off could never be tested, and a dotted name addressed by name still 'worked'."""

    def __init__(self, session, windows, *, height=24):
        self.session, self.windows, self.height = session, windows, height

    def _window(self, target):
        _, _, win = target.partition(":")
        if win.startswith("@"):
            return list(self.windows)[int(win[1:])]
        name = win.split(".", 1)[0]
        return name if name in self.windows else None

    async def __call__(self, argv, cwd):
        if argv[:2] == ["tmux", "list-sessions"]:
            return self.session + "\n"
        if argv[:2] == ["tmux", "list-windows"]:
            return "".join(f"{name}\t@{i}\n" for i, name in enumerate(self.windows))
        if argv[:2] == ["tmux", "capture-pane"]:
            name = self._window(argv[-1])
            if name is None:
                return ""
            lines = self.windows[name].splitlines()
            return "\n".join(lines if "-S" in argv else lines[-self.height:])
        return ""


class FakeDB:
    def __init__(self, preview_url=""):
        self.project = {"id": "p1", "preview_url": preview_url}

    async def get_project(self, project_id):
        return self.project

    async def set_project_preview_url(self, project_id, url):
        self.project["preview_url"] = url


VITE = "  VITE v5.0  ready in 312 ms\n\n  ➜  Local:   http://localhost:5173/\n"


def _plan(monkeypatch, *services):
    from glyph.devenv import runner
    monkeypatch.setattr(runner, "resolve_project_plan", lambda parts: list(services))
    return runner


async def test_a_banner_that_scrolled_off_the_visible_pane_is_still_read(tmp_path, monkeypatch):
    """One hot update in Vite clears a TTY; an 80x24 window forgets the banner. The history does not."""
    from glyph.devenv.plan import Service
    runner = _plan(monkeypatch, Service(name="dev", where="host", start="vite", root=str(tmp_path)))
    tm = Tmux(runner.tmux.session_name("p1"),
              {"dev": VITE + "\n".join(f"[vite] hmr update /src/App.tsx ({i})" for i in range(40))})
    db = FakeDB()
    got = await runner.observe_running_url(db, "p1", [("app", str(tmp_path))], run_command=tm)
    assert got["url"] == "http://localhost:5173/"
    assert db.project["preview_url"] == "http://localhost:5173/"


async def test_a_dotted_service_name_is_addressed_by_its_window_id(tmp_path, monkeypatch):
    from glyph.devenv.plan import Service
    runner = _plan(monkeypatch, Service(name="acme.example/dev", where="host", start="vite",
                                        root=str(tmp_path)))
    tm = Tmux(runner.tmux.session_name("p1"), {"acme.example/dev": VITE})
    got = await runner.observe_running_url(FakeDB(), "p1", [("v", str(tmp_path))], run_command=tm)
    assert got["url"] == "http://localhost:5173/"


async def test_a_crashed_service_with_its_old_banner_is_not_taken_at_its_word(tmp_path, monkeypatch):
    """nodemon printed 'listening on :4000', crashed, and kept its window open. The start path would
    not take that as evidence, and neither may the look."""
    from glyph.devenv.plan import Service
    runner = _plan(monkeypatch,
                   Service(name="api", where="host", start="nodemon", root=str(tmp_path),
                           ready={"port": 4000}),
                   Service(name="dev", where="host", start="vite", root=str(tmp_path)))
    tm = Tmux(runner.tmux.session_name("p1"), {
        "api": "Server listening on http://localhost:4000\n[nodemon] app crashed - waiting for file changes...",
        "dev": VITE})

    async def smoke(url):
        return {"passed": ":5173" in url, "output": ""}

    got = await runner.observe_running_url(FakeDB(), "p1", [("a", str(tmp_path))], run_command=tm,
                                           smoke=smoke)
    assert got["url"] == "http://localhost:5173/"


async def test_an_address_a_person_typed_is_never_overwritten(tmp_path, monkeypatch):
    from glyph.devenv.plan import Service
    runner = _plan(monkeypatch, Service(name="dev", where="host", start="vite", root=str(tmp_path)))
    tm = Tmux(runner.tmux.session_name("p1"), {"dev": VITE})
    db = FakeDB(preview_url="http://my-app.test/")
    await runner.observe_running_url(db, "p1", [("a", str(tmp_path))], run_command=tm)
    assert db.project["preview_url"] == "http://my-app.test/"


async def test_the_status_path_reads_the_windows_when_nothing_was_adopted(tmp_path, monkeypatch):
    """The real `_preview_status`, not a grep of its source."""
    import glyph.server as server
    from glyph.devenv import runner
    from glyph.devenv.plan import Service
    svc = Service(name="dev", where="host", start="vite", root=str(tmp_path))
    monkeypatch.setattr(runner, "resolve_project_plan", lambda parts: [svc])
    monkeypatch.setattr("glyph.devenv.plan.resolve_project_plan", lambda parts: [svc])

    async def environment_status(db, project_id, parts, *, run_command):
        return {"ok": True, "running": True, "services": [{"name": "dev", "state": "running"}]}

    monkeypatch.setattr(runner, "environment_status", environment_status)
    tm = Tmux(runner.tmux.session_name("p1"), {"dev": VITE})
    monkeypatch.setattr(server, "_tmux_optional_run_command", tm)
    db = FakeDB()
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server.shutil, "which", lambda name: "/usr/bin/tmux")
    got = await server._preview_status("p1", [("app", str(tmp_path))])
    assert got["preview"]["url"] == "http://localhost:5173/"
    assert got["host_services"] == 1
    assert db.project["preview_url"] == "http://localhost:5173/"


# ═══ 2. what a task wrote itself ══════════════════════════════════════════════════════════════

def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _repo(root):
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    (root / "README.md").write_text("x\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    return root


async def test_a_task_does_not_inherit_an_earlier_task_s_uncommitted_files(tmp_path):
    from glyph.agent.dev_env import changed_between, worktree_fingerprint
    repo = _repo(tmp_path / "app")
    (repo / "earlier.mjs").write_text("// written by the task before\n")
    before = await worktree_fingerprint([str(repo)], str(repo))
    (repo / "mine.mjs").write_text("// written by this task\n")
    after = await worktree_fingerprint([str(repo)], str(repo))
    assert changed_between(before, after) == ["mine.mjs"]


async def test_a_file_this_task_edited_again_is_its_own_even_if_it_was_already_dirty(tmp_path):
    from glyph.agent.dev_env import changed_between, worktree_fingerprint
    repo = _repo(tmp_path / "app")
    (repo / "shared.js").write_text("v1\n")
    before = await worktree_fingerprint([str(repo)], str(repo))
    (repo / "shared.js").write_text("v2\n")
    after = await worktree_fingerprint([str(repo)], str(repo))
    assert changed_between(before, after) == ["shared.js"]


async def test_a_gate_the_task_committed_itself_is_still_its_own(tmp_path):
    """m5-01's sub-agent ran `git add -A && git commit` itself. The uncommitted tree was clean again
    by the time anything looked."""
    from glyph.agent.dev_env import committed_since, repository_heads, worktree_fingerprint
    repo = _repo(tmp_path / "app")
    heads = await repository_heads([str(repo)])
    (repo / "verify-war-terrain.mjs").write_text("// passes against a stub\n")
    (repo / "package.json").write_text('{"scripts": {"verify:all": "node verify-war-terrain.mjs"}}\n')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "m5-01: terrain channel")
    assert await worktree_fingerprint([str(repo)], str(repo)) == {}
    assert await committed_since(heads, str(repo)) == ["package.json", "verify-war-terrain.mjs"]


async def test_every_repository_of_the_project_is_read(tmp_path):
    from glyph.agent.dev_env import changed_between, worktree_fingerprint
    api, web = _repo(tmp_path / "api"), _repo(tmp_path / "web")
    before = await worktree_fingerprint([str(api), str(web)], str(api))
    (web / "package.json").write_text("{}\n")
    after = await worktree_fingerprint([str(api), str(web)], str(api))
    assert changed_between(before, after) == ["../web/package.json"]


async def test_a_path_with_a_space_a_rename_and_glyph_bookkeeping(tmp_path):
    from glyph.agent.dev_env import worktree_fingerprint
    repo = _repo(tmp_path / "app")
    _git(repo, "mv", "README.md", "READ ME.md")
    (repo / ".glyph" / "blueprints").mkdir(parents=True)
    (repo / ".glyph" / "blueprints" / "m5-01.md").write_text("task\n")
    got = await worktree_fingerprint([str(repo)], str(repo))
    assert list(got) == ["READ ME.md"]


async def test_could_not_read_is_not_the_same_as_nothing_changed(tmp_path):
    from glyph.agent.dev_env import worktree_fingerprint
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    assert await worktree_fingerprint([str(plain)], str(plain)) is None
    repo = _repo(tmp_path / "clean")
    assert await worktree_fingerprint([str(repo)], str(repo)) == {}


def test_git_plumbing_never_goes_near_the_approval_gate():
    """`is_risky` reads command text; a project under `.../sudo-helper` put an approval card in front
    of every leaf for a read-only `git status`."""
    import inspect
    from glyph.agent import dev_env
    src = inspect.getsource(dev_env.worktree_fingerprint) + inspect.getsource(dev_env.committed_since)
    assert "run_command" not in src


def test_a_split_child_inherits_the_baseline_its_parent_started_with(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path))
    store.write_node("s", TaskNode(id="a", title="A", baseline={"heads": {"/r": "abc"}, "dirty": {}}))
    store.decompose("s", "a", [TaskNode(id="a-1", title="A1")])
    assert store.get_node("s", "a-1").baseline == {"heads": {"/r": "abc"}, "dirty": {}}


def test_baseline_and_touched_survive_a_write_and_a_read(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    store = BlueprintStore(str(tmp_path))
    store.write_node("s", TaskNode(id="a", title="A", baseline={"heads": {"/r": "abc"}, "dirty": None},
                                   touched=["package.json", "../web/x.js"]))
    n = store.get_node("s", "a")
    assert n.baseline == {"heads": {"/r": "abc"}, "dirty": None}
    assert n.touched == ["package.json", "../web/x.js"]


def test_a_leaf_interrupted_after_its_own_checks_passed_is_not_promoted_on_resume():
    from glyph.knowledge.blueprint import TaskNode, _has_passing_verdict
    own = TaskNode(id="t1", title="x", status="in_progress", check_results=[
        {"type": "command", "name": "npm run verify:all", "passed": True,
         "self_authored": "its command is defined in package.json, which this task changed"}])
    independent = TaskNode(id="t2", title="x", status="in_progress", check_results=[
        {"type": "command", "name": "npm test", "passed": True}])
    assert _has_passing_verdict(own) is False
    assert _has_passing_verdict(independent) is True


# ═══ 3. a milestone is judged ═════════════════════════════════════════════════════════════════

def _Node(id, *, title="", acceptance="", checks=None, results=None, children=(),
          status="done", body="", parent=None, result="", touched=()):
    """A real TaskNode — a hand-made stand-in only has the fields someone remembered to give it."""
    from glyph.knowledge.blueprint import TaskNode
    return TaskNode(id=id, title=title or id, body=body, acceptance=acceptance, status=status,
                    parent=parent, checks=list(checks or []), check_results=list(results or []),
                    children=list(children), result=result, touched=list(touched))


def _own(**r):
    return {"container": True, **r}


def test_a_promise_in_prose_is_settled_only_by_a_verdict():
    """The one real container with a functional check: `npm run build`, under 'a main menu overlays
    the running 3D scene'. Green, and silent about the menu."""
    build = _Node("m", acceptance="A main menu overlays the running 3D scene.", children=["a"],
                  results=[_own(type="command", name="npm run build", passed=True)])
    assert unverified_container(build)
    held = _Node("m", acceptance="A main menu overlays the running 3D scene.", children=["a"],
                 results=[_own(type="verdict", name="milestone verdict", passed=True)])
    assert unverified_container(held) == ""


def test_a_no_is_not_outvoted_by_a_green_check():
    node = _Node("m", acceptance="Terrænet rejser sig.", children=["a"], results=[
        _own(type="command", name="npm test", passed=True),
        _own(type="verdict", name="milestone verdict", passed=False)])
    assert unverified_container(node)


def test_a_verdict_left_over_from_before_a_leaf_was_split_is_not_the_milestone_s():
    node = _Node("m", acceptance="Terrænet rejser sig.", children=["a"], results=[
        {"type": "verdict", "name": "milestone verdict", "passed": True}])
    assert unverified_container(node)


def test_without_prose_a_green_check_its_tasks_wrote_does_not_settle_it():
    own = _Node("m", checks=[{"type": "command", "cmd": "npm run verify:all"}], children=["a"],
                results=[_own(type="command", name="npm run verify:all", passed=True,
                              self_authored="its command is defined in package.json")])
    assert unverified_container(own)
    independent = _Node("m", checks=[{"type": "command", "cmd": "npm test"}], children=["a"],
                        results=[_own(type="command", name="npm test", passed=True)])
    assert unverified_container(independent) == ""


class Tree:
    """Copies in and out, like the files: an object read before an await is not what is on disk."""

    def __init__(self, nodes):
        import copy
        self._copy = copy.deepcopy
        self.by_id = {n.id: self._copy(n) for n in nodes}

    def list_nodes(self):
        return [self._copy(n) for n in self.by_id.values()]

    def get(self, nid):
        n = self.by_id.get(nid)
        return self._copy(n) if n is not None else None

    def write(self, node):
        self.by_id[node.id] = self._copy(node)


async def _sweep(tree, *, checks=None, verifier=None, should_stop=None, unjudged=None):
    from glyph.agent.milestones import milestone_sweep

    async def run_checks(declared):
        return checks(declared) if checks else {"ran": 0, "results": []}

    return await milestone_sweep(tree.list_nodes, tree.get, tree.write, run_checks=run_checks,
                                 verifier=verifier, should_stop=should_stop,
                                 on_unjudged=(lambda n, why: unjudged.append(n.id)) if unjudged is not None else None)


def _says(*answers, calls=None):
    answers = list(answers)

    async def verifier(task, acceptance, node_id, reported):
        if calls is not None:
            calls.append((node_id, reported))
        a = answers.pop(0) if len(answers) > 1 else answers[0]
        return a.startswith("GODKENDT"), a
    return verifier


async def test_m5_00_a_promise_no_check_can_settle_goes_to_the_verifier():
    calls = []
    tree = Tree([_Node("m5-00", acceptance="Terrænet rejser sig og fylder rammen.", children=["m5-01"],
                       checks=[{"type": "file_exists", "path": "src/core/camera.js"}]),
                 _Node("m5-01", parent="m5-00")])
    out = await _sweep(tree, checks=lambda d: {"ran": 1, "results": [
        {"type": "file_exists", "name": "camera.js", "path": "src/core/camera.js", "passed": True}]},
        verifier=_says("AFVIST — terrænet fylder ikke rammen i browseren.", calls=calls))
    assert [c[0] for c in calls] == ["m5-00"]
    assert [f["id"] for f in out["failures"]] == ["m5-00"]
    recorded = tree.get("m5-00").check_results
    assert any(r["type"] == "verdict" and r["passed"] is False and r["container"] for r in recorded)


async def test_a_green_build_does_not_stand_in_for_the_promise():
    calls = []
    tree = Tree([_Node("menu", acceptance="A main menu overlays the running 3D scene.",
                       children=["a"], checks=[{"type": "command", "cmd": "npm run build"}]),
                 _Node("a", parent="menu")])
    await _sweep(tree, checks=lambda d: {"ran": 1, "results": [
        {"type": "command", "name": "npm run build", "passed": True}]},
        verifier=_says("GODKENDT", calls=calls))
    assert [c[0] for c in calls] == ["menu"]


async def test_a_failing_declared_check_fails_it_without_asking_anyone():
    calls = []
    tree = Tree([_Node("m", acceptance="Alle tests er grønne.", children=["a"],
                       checks=[{"type": "command", "cmd": "npm test"}]), _Node("a", parent="m")])
    out = await _sweep(tree, checks=lambda d: {"ran": 1, "results": [
        {"type": "command", "name": "npm test", "passed": False, "output": "2 failing"}]},
        verifier=_says("GODKENDT", calls=calls))
    assert [f["id"] for f in out["failures"]] == ["m"] and calls == []


async def test_a_no_stays_on_record_when_the_check_later_goes_green():
    """A milestone with declared checks only. It was judged NO; its check has since gone green. The
    fresh check output used to REPLACE the record, erasing the NO, so the green check alone settled
    a milestone the verifier had rejected. The NO has to stay until a verdict says yes."""
    calls = []
    tree = Tree([_Node("m", checks=[{"type": "command", "cmd": "npm run e2e"}], children=["a"],
                       results=[_own(type="verdict", name="milestone verdict", passed=False, basis="x")]),
                 _Node("a", parent="m")])
    await _sweep(tree, checks=lambda d: {"ran": 1, "results": [
        {"type": "command", "name": "npm run e2e", "passed": True}]},
        verifier=_says("GODKENDT", calls=calls))
    assert [c[0] for c in calls] == ["m"]                 # judged again, not settled by the check


async def test_a_verifier_that_said_nothing_records_nothing():
    """A stopped run, a crashed model, a verdict cut off before its conclusion: no APPROVED, no
    REJECTED. Written down as a NO, it failed milestones nobody judged."""
    tree = Tree([_Node("m", acceptance="Terrænet rejser sig.", children=["a"]), _Node("a", parent="m")])
    out = await _sweep(tree, verifier=_says("⏹ Stopped by user."))
    assert out["failures"] == []
    assert tree.get("m").check_results == []


async def test_stopping_between_milestones_stops_the_sweep():
    stop = [False]
    calls = []

    async def verifier(task, acceptance, node_id, reported):
        calls.append(node_id)
        stop[0] = True
        return True, "GODKENDT"

    tree = Tree([_Node("m1", acceptance="x", children=["a"]), _Node("a", parent="m1"),
                 _Node("m2", acceptance="y", children=["b"]), _Node("b", parent="m2")])
    out = await _sweep(tree, verifier=verifier, should_stop=lambda: stop[0])
    assert out["stopped"] is True and len(calls) == 1


async def test_children_are_judged_before_their_parent_and_a_failed_child_is_not_reported_as_done():
    calls = []
    tree = Tree([
        _Node("b-parent", title="Parent", acceptance="The whole game works.", children=["a-child"]),
        _Node("a-child", title="Child milestone", acceptance="The menu opens.", children=["leaf"],
              parent="b-parent"),
        _Node("leaf", parent="a-child"),
    ])
    out = await _sweep(tree, verifier=_says("AFVIST — the menu does not open", calls=calls))
    assert [c[0] for c in calls] == ["a-child"]            # the parent is not asked at all
    assert [f["id"] for f in out["failures"]] == ["a-child"]


async def test_a_parent_keeps_no_yes_while_a_milestone_under_it_does_not_hold():
    tree = Tree([
        _Node("p", acceptance="All of it works.", children=["c"],
              results=[_own(type="verdict", name="milestone verdict", passed=True, basis="old")]),
        _Node("c", acceptance="The menu opens.", children=["leaf"], parent="p"),
        _Node("leaf", parent="c"),
    ])
    await _sweep(tree, verifier=_says("AFVIST — no"))
    assert not any(r.get("passed") is True for r in tree.get("p").check_results)


async def test_a_yes_is_judged_again_when_the_work_under_it_is_redone():
    calls = []
    leaf = _Node("a", parent="m", result="warT drives the heightmap")
    tree = Tree([_Node("m", acceptance="Terrænet rejser sig.", children=["a"]), leaf])
    await _sweep(tree, verifier=_says("GODKENDT", calls=calls))
    await _sweep(tree, verifier=_says("GODKENDT", calls=calls))
    assert len(calls) == 1
    redone = tree.get("a")
    redone.result = "rewrote the terrain renderer from scratch"
    tree.write(redone)
    await _sweep(tree, verifier=_says("GODKENDT", calls=calls))
    assert len(calls) == 2


async def test_only_finished_containers_with_a_promise_are_judged():
    calls = []
    tree = Tree([
        _Node("grouping", children=["a"]),
        _Node("not-done", acceptance="x", children=["a"], status="todo"),
        _Node("leaf", acceptance="x"),
        _Node("a"),
    ])
    out = await _sweep(tree, verifier=_says("GODKENDT", calls=calls))
    assert out["failures"] == [] and calls == []


async def test_with_verification_off_the_promise_is_reported_unjudged_not_failed():
    unjudged = []
    tree = Tree([_Node("m", acceptance="Terrænet rejser sig.", children=["a"]), _Node("a", parent="m")])
    out = await _sweep(tree, verifier=None, unjudged=unjudged)
    assert out["failures"] == [] and unjudged == ["m"]


async def test_every_task_under_it_gets_a_share_of_what_the_verifier_reads():
    calls = []
    kids = [_Node(f"t{i}", title=f"Task {i}", parent="m", result="x" * 900) for i in range(10)]
    tree = Tree([_Node("m", acceptance="It works.", children=[k.id for k in kids]), *kids])
    await _sweep(tree, verifier=_says("GODKENDT", calls=calls))
    reported = calls[0][1]
    assert len(reported) <= 2000
    assert all(f"Task {i}" in reported for i in range(10))


async def test_a_long_verdict_keeps_its_conclusion():
    tree = Tree([_Node("m", acceptance="x", children=["a"]), _Node("a", parent="m")])
    report = "I looked at everything. " * 300 + "\nAFVIST — the terrain never rises."
    await _sweep(tree, verifier=_says(report))
    stored = next(r for r in tree.get("m").check_results if r["type"] == "verdict")
    assert stored["output"].endswith("AFVIST — the terrain never rises.")


# ═══ through the real engine ══════════════════════════════════════════════════════════════════

from glyph.agent.engine import MILESTONE_FIX_ROUNDS, Engine
from glyph.agent.llm import AssistantTurn
from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class _Worker:
    """The sub-agent. What it does to the working tree is decided per task title, and done for real."""

    def __init__(self, work: Path, acts):
        self.work, self.acts = work, acts

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        text = "\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "user")
        for title, act in self.acts.items():
            if title in text:
                act(self.work)
                break
        return AssistantTurn(content="Done.", tool_calls=[])


async def _run_plan(db, tmp_path, monkeypatch, *, nodes, acts, judge, prepare=None, runs=1,
                    stats=None, max_enqueues=12, approvals=None, between=None, verify=True):
    """`stats` (a dict) gets the live engine (`engine`) and every plan run the engine queued for
    itself (`continuations`), refusing past `max_enqueues` so a loop that never ends fails its
    assertion instead of hanging the suite."""
    from glyph.builtin.tools import DelegateTool
    from glyph.tools.base import ToolRegistry
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    if prepare:
        prepare(work)
    await db.set_session_working_dir("s1", str(work))
    store = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p")))
    for n in nodes:
        store.write_node("s1", n)
    asked = []

    async def verifier(history, *, task="", acceptance="", node_id="", **_):
        asked.append(node_id)
        return judge(node_id, acceptance)

    for run in range(runs):
        if run and between is not None:
            between(store, work)
        engine = Engine(db=db, llm_factory=lambda model=None: _Worker(work, acts),
                        registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                        store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                        broadcast=lambda d: None, reflect_enabled=lambda: False,
                        verify_enabled=lambda: verify, approvals=approvals)
        monkeypatch.setattr(engine, "_make_verifier", lambda *a, **k: verifier)
        if stats is not None:
            stats["engine"] = engine
            stats.setdefault("continuations", 0)
            stats.setdefault("refused", 0)
            _enqueue = engine.enqueue
            _outer = {"n": 0}

            async def _guarded(*a, **k):
                _outer["n"] += 1
                if _outer["n"] > 1:                      # the first is the test's own
                    stats["continuations"] += 1
                    if stats["continuations"] > max_enqueues:
                        stats["refused"] += 1
                        return False
                return await _enqueue(*a, **k)

            engine.enqueue = _guarded
        engine.start()
        await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
        await engine.resume()
        # These are the slowest tests in the suite (real git, ~12 s each), hence the wide budget.
        # The hand-rolled poll this replaces sat at 50 ms, which was quietly load-bearing: it hid
        # the window where the engine cleared `_running` before writing the run's last status.
        await engine.queue_idle(timeout=120)
    return store, asked


def _unowned_repo(work):
    _git(work, "init", "-q")
    _git(work, "config", "user.email", "t@t")
    _git(work, "config", "user.name", "t")
    (work / "README.md").write_text("x\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "base")


GATE = [{"type": "command", "cmd": "sh verify.sh", "name": "sh verify.sh"}]


def _write_gate(work):
    (work / "verify.sh").write_text("exit 0\n")


def _commit_gate(work):
    _write_gate(work)
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "m5-01: terrain channel")


def _no(node_id, acceptance):
    return False, "AFVIST — the terrain does not rise."


async def test_engine_a_task_that_commits_its_own_gate_goes_to_the_verifier(db, tmp_path, monkeypatch):
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo,
        nodes=[TaskNode(id="a", title="Terrain channel", checks=GATE)],
        acts={"Terrain channel": _commit_gate}, judge=_no)
    assert "a" in asked                                   # it did not close on its own test
    assert store.get_node("s1", "a").status != "done"


async def test_engine_a_retry_in_a_later_run_still_owns_what_its_first_attempt_wrote(db, tmp_path, monkeypatch):
    """Run 1 writes the gate and is rejected. Run 2 only edits another file. The gate is still its
    own — the in-memory snapshot of the first fix called it pre-existing and closed the task on it."""
    attempts = {"n": 0}

    def act(work):
        attempts["n"] += 1
        if attempts["n"] == 1:
            _write_gate(work)
        else:
            (work / "terrain.js").write_text(f"// attempt {attempts['n']}\n")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, runs=2,
        nodes=[TaskNode(id="a", title="Terrain channel", checks=GATE)],
        acts={"Terrain channel": act}, judge=_no)
    assert attempts["n"] >= 2
    assert asked.count("a") == attempts["n"]              # every attempt went to the verifier
    assert "verify.sh" in store.get_node("s1", "a").touched


async def test_engine_a_check_that_was_already_there_is_independent_evidence(db, tmp_path, monkeypatch):
    """The other half of attribution. A check that existed before the task began is not the task's
    own, and must not send every task in a dirty repository to the verifier. Only a baseline taken
    when the task first started can tell the two apart."""
    def prepare(work):
        _unowned_repo(work)
        _write_gate(work)                                  # already there, uncommitted

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare,
        nodes=[TaskNode(id="a", title="Terrain channel", checks=GATE)],
        acts={"Terrain channel": lambda work: (work / "terrain.js").write_text("// the work\n")},
        judge=_no)
    assert "a" not in asked
    assert store.get_node("s1", "a").status == "done"


async def test_engine_a_child_of_a_split_owns_the_gate_its_parent_wrote(db, tmp_path, monkeypatch):
    def parent_act(work):
        _write_gate(work)
        s = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p")))
        s.decompose("s1", "a", [TaskNode(id="a-1", title="Terrain layer", checks=GATE)])

    def child_act(work):
        (work / "terrain.js").write_text("// the child's own work\n")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo,
        nodes=[TaskNode(id="a", title="Terrain channel")],
        acts={"Terrain layer": child_act, "Terrain channel": parent_act},
        judge=lambda nid, acc: (nid == "a", "GODKENDT" if nid == "a" else "AFVIST — not independent"))
    assert "a-1" in asked


async def test_engine_a_milestone_that_does_not_hold_gets_fixed_then_handed_to_the_person(db, tmp_path, monkeypatch):
    """Every task done, the milestone's own promise false: Glyph adds a task to make it hold and
    carries on, twice, and then stops and says so — never 'Done ✓' over a milestone that failed."""
    def judge(node_id, acceptance):
        if acceptance.startswith("THIS IS A MILESTONE"):
            return False, "AFVIST — the terrain does not rise in the browser."
        return True, "GODKENDT"

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo,     # so the census cannot block it instead
        nodes=[TaskNode(id="m5-00", title="Milestone 5", acceptance="Terrænet rejser sig og fylder rammen.",
                        children=["m5-01"]),
               TaskNode(id="m5-01", title="Terrain channel", parent="m5-00")],
        acts={}, judge=judge)
    ids = {n.id for n in store.list_nodes("s1")}
    assert {"m5-00-fix-1", "m5-00-fix-2"} <= ids and "m5-00-fix-3" not in ids
    assert asked.count("m5-00") == 3
    session = await db.get_session("s1")
    assert session["status"] == "blocked"
    notes = await db.list_notifications()
    assert [n["title"] for n in notes].count("A milestone does not hold") == 1   # once, when it gave up


async def test_engine_a_milestone_that_holds_leaves_a_finished_plan(db, tmp_path, monkeypatch):
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert asked.count("m") == 1
    assert (await db.get_session("s1"))["status"] == "done"
    verdict = [r for r in store.get_node("s1", "m").check_results if r.get("type") == "verdict"]
    assert verdict and verdict[0]["passed"] is True and verdict[0]["container"] is True


async def test_engine_a_finished_milestone_is_judged_even_when_another_task_is_blocked(db, tmp_path, monkeypatch):
    def judge(node_id, acceptance):
        if acceptance.startswith("THIS IS A MILESTONE"):
            return True, "GODKENDT"
        return (node_id != "b"), ("GODKENDT" if node_id != "b" else "AFVIST — b is wrong")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo,
        nodes=[TaskNode(id="root", title="Root", children=["m1", "m2"]),
               TaskNode(id="m1", title="Milestone 1", acceptance="It rises.", children=["a"], parent="root"),
               TaskNode(id="a", title="Task a", parent="m1"),
               TaskNode(id="m2", title="Milestone 2", children=["b"], parent="root"),
               TaskNode(id="b", title="Task b", parent="m2")],
        acts={}, judge=judge)
    assert "m1" in asked
    assert store.get_node("s1", "b").status == "blocked"


# ═══ the loop ends, and says why ═════════════════════════════════════════════════════════════════

def _milestone_notes(notes, title="A milestone does not hold"):
    return [n for n in notes if n["title"] == title]


def _fix_ids(store):
    return sorted(n.id for n in store.list_nodes("s1") if n.fix_for)


async def test_engine_a_milestone_whose_own_check_keeps_failing_is_fixed_twice_then_handed_over(db, tmp_path, monkeypatch):
    """The round counter lived on the verdict record, and a milestone that failed its own declared
    CHECK never got a verdict: 188 fix tasks, `m-m-fix-1-100`, and nobody told."""
    def prepare(work):
        _unowned_repo(work)
        (work / "gate.sh").write_text("exit 1\n")
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "the milestone's gate")

    stats = {}
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", children=["a"],
                        checks=[{"type": "command", "cmd": "sh gate.sh", "name": "sh gate.sh"}]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert stats["refused"] == 0
    assert stats["continuations"] <= MILESTONE_FIX_ROUNDS
    assert store.get_node("s1", "m").fix_rounds == MILESTONE_FIX_ROUNDS
    assert not [i for i in _fix_ids(store) if i.startswith("m-m-")]      # no renamed collisions
    assert len(_milestone_notes(await db.list_notifications())) == 1
    assert (await db.get_session("s1"))["status"] == "blocked"


async def test_engine_a_promise_that_really_is_false_reaches_the_cap_and_the_person(db, tmp_path, monkeypatch):
    """One judge, the same answer however it is asked. The fix task used to carry the milestone's
    promise as its own acceptance, so its verifier said no three times, it blocked, and the milestone
    was never judged again — no second round, no escalation."""
    stats = {}
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=lambda nid, acc: (nid == "a", "GODKENDT" if nid == "a" else "AFVIST — flat."))
    assert not [n for n in asked if "-fix-" in n]          # judged with its milestone, not alone
    assert _fix_ids(store) == ["m-fix-1", "m-fix-2"]
    assert len(_milestone_notes(await db.list_notifications())) == 1
    assert (await db.get_session("s1"))["status"] == "blocked"


async def test_engine_stop_pressed_while_a_milestone_is_judged_starts_nothing_new(db, tmp_path, monkeypatch):
    stats = {}

    def judge(nid, acc):
        if acc.startswith("THIS IS A MILESTONE"):
            stats["engine"].request_stop("s1")
            return False, "AFVIST — flat."
        return True, "GODKENDT"

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=judge)
    assert stats["continuations"] == 0
    assert _fix_ids(store) == []
    assert (await db.get_session("s1"))["status"] == "stopped"
    assert _milestone_notes(await db.list_notifications()) == []


async def test_engine_stop_during_the_last_milestone_s_check_writes_no_no(db, tmp_path, monkeypatch):
    """A Stop denies what waits on approval, and a check cut short reads as a failure. Nothing it
    produced is written; the milestone is marked not judged."""
    stats = {}

    def prepare(work):
        _unowned_repo(work)
        (work / "gate.sh").write_text("touch started\nsleep 1\nexit 1\n")
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "gate")

    async def press_stop_when_the_check_starts():
        for _ in range(600):
            if (tmp_path / "work" / "started").exists() and "engine" in stats:
                stats["engine"].request_stop("s1")
                return
            await asyncio.sleep(0.02)

    watcher = asyncio.create_task(press_stop_when_the_check_starts())
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", children=["a"],
                        checks=[{"type": "command", "cmd": "sh gate.sh", "name": "sh gate.sh"}]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    await watcher
    m = store.get_node("s1", "m")
    assert not [r for r in m.check_results if r.get("container")]
    assert m.unjudged == "the run was stopped before it was judged"
    assert stats["continuations"] == 0 and _fix_ids(store) == []
    assert (await db.get_session("s1"))["status"] == "stopped"


async def test_engine_a_pause_asked_for_while_milestones_are_judged_is_honoured(db, tmp_path, monkeypatch):
    stats = {}

    def judge(nid, acc):
        if acc.startswith("THIS IS A MILESTONE"):
            stats["engine"]._pause_after_task.add("s1")
            return False, "AFVIST — flat."
        return True, "GODKENDT"

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=judge)
    assert stats["continuations"] == 0 and _fix_ids(store) == []
    assert (await db.get_session("s1"))["status"] == "paused"
    assert not stats["engine"].is_pause_armed("s1")        # spent, not handed to the next run


async def test_engine_a_milestone_nobody_could_judge_is_not_done(db, tmp_path, monkeypatch):
    stats = {}
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=lambda nid, acc: (nid == "a", "GODKENDT" if nid == "a" else "I looked at it."))
    assert asked.count("m") == 2                             # asked once more before giving up
    m = store.get_node("s1", "m")
    assert m.unjudged.startswith("its judge gave no verdict")
    assert not [r for r in m.check_results if r.get("container")]   # silence is not a NO
    assert (await db.get_session("s1"))["status"] == "blocked"
    assert len(_milestone_notes(await db.list_notifications(), "A milestone could not be judged")) == 1
    assert stats["continuations"] == 0


async def test_engine_two_milestones_that_fail_out_of_step_are_handed_over_once(db, tmp_path, monkeypatch):
    """m1 gives up while m2's rounds are still under way. Each later sweep used to file another
    'A milestone does not hold' — and 'it needs you' while the plan carried on by itself."""
    b_asked = []

    def judge(nid, acc):
        if acc.startswith("THIS IS A MILESTONE"):
            return False, f"AFVIST — {nid} does not hold."
        if nid == "b":
            b_asked.append(nid)
            m1_judged = sum(1 for x in judged if x == "m1")
            return (m1_judged >= 1), ("GODKENDT" if m1_judged >= 1 else "AFVIST — b is wrong")
        return True, "GODKENDT"

    judged = []
    orig = judge

    def recording(nid, acc):
        if acc.startswith("THIS IS A MILESTONE"):
            judged.append(nid)
        return orig(nid, acc)

    stats = {}
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="root", title="Root", children=["m1", "m2"]),
               TaskNode(id="m1", title="Milestone 1", acceptance="It rises.", children=["a"], parent="root"),
               TaskNode(id="a", title="Task a", parent="m1"),
               TaskNode(id="m2", title="Milestone 2", acceptance="It shines.", children=["b"], parent="root"),
               TaskNode(id="b", title="Task b", parent="m2")],
        acts={}, judge=recording)
    notes = await db.list_notifications()
    held = _milestone_notes(notes)
    # Each handed over once, the moment it used its rounds — not again on every later sweep, and not
    # held back until a stop that a Stop or Pause elsewhere would never deliver.
    assert len([n for n in held if "Milestone 1" in n["body"]]) == 1
    assert len([n for n in held if "Milestone 2" in n["body"]]) == 1
    assert not [n for n in notes if n["title"] == "Plan partially completed"]
    assert (await db.get_session("s1"))["status"] == "blocked"
    assert stats["refused"] == 0


async def test_engine_the_fix_task_works_in_every_component_its_milestone_s_tasks_did(db, tmp_path, monkeypatch):
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats={},
        nodes=[TaskNode(id="m", title="Milestone", acceptance="It rises.", children=["a", "b"]),
               TaskNode(id="a", title="Task a", parent="m", components=["engine"]),
               TaskNode(id="b", title="Task b", parent="m", components=["fx", "engine"])],
        acts={}, judge=lambda nid, acc: (not acc.startswith("THIS IS"), "GODKENDT" if not acc.startswith("THIS IS") else "AFVIST"))
    fix = store.get_node("s1", "m-fix-1")
    assert fix is not None and sorted(fix.components) == ["engine", "fx"]


async def test_engine_in_a_repository_with_no_commit_yet_a_task_that_commits_its_gate_does_not_close_on_it(db, tmp_path, monkeypatch):
    def prepare(work):
        _git(work, "init", "-q")
        _git(work, "config", "user.email", "t@t")
        _git(work, "config", "user.name", "t")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare,
        nodes=[TaskNode(id="a", title="Terrain channel", checks=GATE)],
        acts={"Terrain channel": _commit_gate}, judge=_no)
    assert "a" in asked
    assert store.get_node("s1", "a").status != "done"


async def test_engine_in_a_repository_with_no_commit_yet_a_gate_that_was_there_still_counts(db, tmp_path, monkeypatch):
    def prepare(work):
        _git(work, "init", "-q")
        _write_gate(work)

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare,
        nodes=[TaskNode(id="a", title="Terrain channel", checks=GATE)],
        acts={"Terrain channel": lambda work: (work / "terrain.js").write_text("// the work\n")},
        judge=_no)
    assert "a" not in asked
    assert store.get_node("s1", "a").status == "done"


def _dated_commit(work, message, when):
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    subprocess.run(["git", "-C", str(work), "add", "-A"], check=True, capture_output=True, env=env)
    subprocess.run(["git", "-C", str(work), "commit", "-qm", message], check=True,
                   capture_output=True, env=env)


async def test_engine_a_task_from_before_baselines_still_owns_what_its_first_attempt_committed(db, tmp_path, monkeypatch):
    """Every task on disk today ran before any baseline existed. Its heads used to be taken at the
    retry, so the gate its first attempt committed read as already there."""
    def prepare(work):
        _git(work, "init", "-q")
        _git(work, "config", "user.email", "t@t")
        _git(work, "config", "user.name", "t")
        (work / "README.md").write_text("x\n")
        _dated_commit(work, "base", "2026-01-01T10:00:00+0000")
        _write_gate(work)
        _dated_commit(work, "a: terrain channel", "2026-01-01T12:00:00+0000")

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.add_delegation("d-first", "s1", None, "Terrain channel", title="Terrain channel", node_id="a")
    await db.conn.execute("UPDATE delegation SET created_at='2026-01-01 11:00:00' WHERE id='d-first'")
    await db.conn.commit()

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(db, "create_project", _noop)
    monkeypatch.setattr(db, "create_session", _noop)
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare,
        nodes=[TaskNode(id="a", title="Terrain channel", checks=GATE, status="blocked",
                        delegation_id="d-first", result="Wrote verify.sh")],
        acts={"Terrain channel": lambda work: (work / "terrain.js").write_text("// again\n")},
        judge=_no)
    assert "a" in asked
    assert store.get_node("s1", "a").status != "done"


async def test_engine_a_task_the_verifier_alone_accepted_records_what_it_changed(db, tmp_path, monkeypatch):
    """Without it, a milestone check written by that task counted as independent evidence."""
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo,
        nodes=[TaskNode(id="m", title="Milestone", children=["a"], checks=GATE),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={"Terrain channel": _write_gate},
        judge=lambda nid, acc: (True, "GODKENDT"))
    a = store.get_node("s1", "a")
    assert "verify.sh" in a.touched and a.baseline == {}
    assert "m" in asked                                     # its own gate did not settle it


async def test_engine_a_leaf_split_while_it_ran_is_not_marked_done_before_its_child_runs(db, tmp_path, monkeypatch):
    """`_record_verdict_inputs` writes on a FRESH read. Written on the object the executor read
    before the run, the split vanished, the leaf was marked done, and only a later listing repaired
    the children — so asserting on the final tree never noticed."""
    seen = {}

    def prepare(work):
        _unowned_repo(work)
        _write_gate(work)
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "an independent gate")

    def parent_act(work):
        s = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p")))
        if s.get_node("s1", "a-1") is None:
            s.decompose("s1", "a", [TaskNode(id="a-1", title="Terrain layer")])

    def child_act(work):
        s = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p")))
        seen.setdefault("parent", s.get_node("s1", "a").status)

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare,
        nodes=[TaskNode(id="a", title="Terrain channel", checks=GATE)],
        acts={"Terrain layer": child_act, "Terrain channel": parent_act},
        judge=lambda nid, acc: (True, "GODKENDT"))
    assert seen.get("parent") not in (None, "done")


async def test_engine_a_census_waits_while_a_milestone_round_is_queued(db, tmp_path, monkeypatch):
    stats = {}
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m",
                        acceptance="Creates `src/terrain.js`.")],
        acts={}, judge=lambda nid, acc: (not acc.startswith("THIS IS"), "GODKENDT" if not acc.startswith("THIS IS") else "AFVIST"))
    notes = await db.list_notifications()
    assert len([n for n in notes if n["title"] == "Plan finished without its deliverable"]) == 1
    assert store.get_plan_record("s1")["census"]["ok"] is False             # where the Plan tab reads it


async def test_a_second_plan_run_waiting_for_the_same_session_is_not_queued(db):
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: None,
                    store_factory=lambda pid: None, broadcast=lambda d: None,
                    reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    assert await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan") is True
    assert await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan") is False
    assert len(engine._pending) == 1
    said = [m for m in await db.get_messages("s1") if m["role"] == "user"]
    assert len(said) == 1                     # and no second "Execute the plan." in the transcript
    assert await engine.enqueue("s1", "p1", "and one more thing") is True     # not a plan run


# ═══ the sweep, unit by unit ═════════════════════════════════════════════════════════════════════

async def test_a_milestone_with_a_task_under_it_reopened_is_not_judged():
    calls = []
    tree = Tree([_Node("m", acceptance="It rises.", children=["a", "b"]),
                 _Node("a", parent="m"), _Node("b", parent="m", status="todo")])
    await _sweep(tree, verifier=_says("GODKENDT", calls=calls), should_stop=lambda: False)
    assert calls == []


async def test_a_silent_verdict_is_asked_again_then_marked_not_judged():
    calls = []
    tree = Tree([_Node("m", acceptance="It rises.", children=["a"]), _Node("a", parent="m")])
    out = await _sweep(tree, verifier=_says("I had a look.", calls=calls), should_stop=lambda: False)
    assert len(calls) == 2
    assert [u["id"] for u in out["unheard"]] == ["m"] and out["failures"] == [] and not out["stopped"]
    m = tree.get("m")
    assert m.unjudged.startswith("its judge gave no verdict") and m.check_results == []


async def test_a_judge_that_raises_is_not_a_no_either():
    async def verifier(task, acceptance, node_id, reported):
        raise RuntimeError("model crashed on the screenshot")

    tree = Tree([_Node("m", acceptance="It rises.", children=["a"]), _Node("a", parent="m")])
    out = await _sweep(tree, verifier=verifier, should_stop=lambda: False)
    assert out["failures"] == [] and [u["id"] for u in out["unheard"]] == ["m"]
    assert "model crashed" in tree.get("m").unjudged


async def test_a_verdict_later_clears_the_not_judged_mark():
    tree = Tree([_Node("m", acceptance="It rises.", children=["a"]), _Node("a", parent="m")])
    await _sweep(tree, verifier=_says("I had a look."), should_stop=lambda: False)
    await _sweep(tree, verifier=_says("GODKENDT"), should_stop=lambda: False)
    assert tree.get("m").unjudged == ""


async def test_stop_after_a_silent_verdict_on_the_only_milestone_is_a_stop():
    stop = [False]

    async def verifier(task, acceptance, node_id, reported):
        stop[0] = True
        return False, "cut off"

    tree = Tree([_Node("m", acceptance="It rises.", children=["a"]), _Node("a", parent="m")])
    out = await _sweep(tree, verifier=verifier, should_stop=lambda: stop[0])
    assert out["stopped"] is True and out["unheard"] == []
    assert tree.get("m").unjudged == "the run was stopped before it was judged"


async def test_a_pause_is_named_as_a_pause():
    tree = Tree([_Node("m", acceptance="It rises.", children=["a"]), _Node("a", parent="m")])
    out = await _sweep(tree, verifier=_says("GODKENDT"), should_stop=lambda: "paused")
    assert out["stopped"] and tree.get("m").unjudged == "the run was paused before it was judged"


async def test_a_parent_is_not_judged_over_a_sub_milestone_nobody_could_judge():
    calls = []

    async def verifier(task, acceptance, node_id, reported):
        calls.append(node_id)
        return (True, "GODKENDT") if node_id == "root" else (False, "hmm")

    tree = Tree([_Node("root", acceptance="The game plays.", children=["m"]),
                 _Node("m", acceptance="It rises.", children=["a"], parent="root"),
                 _Node("a", parent="m")])
    await _sweep(tree, verifier=verifier, should_stop=lambda: False)
    assert "root" not in calls


async def test_a_parent_is_not_judged_over_a_no_on_record_whose_rejudge_said_nothing():
    calls = []

    async def verifier(task, acceptance, node_id, reported):
        calls.append(node_id)
        return (True, "GODKENDT") if node_id == "root" else (False, "hmm")

    tree = Tree([_Node("root", acceptance="The game plays.", children=["m"]),
                 _Node("m", acceptance="It rises.", children=["a"], parent="root",
                       results=[_own(type="verdict", name="milestone verdict", passed=False, output="AFVIST")]),
                 _Node("a", parent="m")])
    await _sweep(tree, verifier=verifier, should_stop=lambda: False)
    assert "root" not in calls


async def test_a_container_removed_while_it_was_judged_is_not_written_back():
    tree = Tree([_Node("m", acceptance="It rises.", children=["a"]), _Node("a", parent="m")])

    async def verifier(task, acceptance, node_id, reported):
        del tree.by_id["m"]
        return False, "AFVIST"

    out = await _sweep(tree, verifier=verifier, should_stop=lambda: False)
    assert "m" not in tree.by_id and out["failures"] == []


async def test_the_claim_never_outgrows_what_the_verifier_reads():
    from glyph.agent.milestones import _CLAIM_BUDGET, _reported
    kids = [_Node(f"t{i:02d}", parent="m", result="x" * 300) for i in range(40)]
    tree = Tree([_Node("m", acceptance="It rises.", children=[k.id for k in kids]), *kids])
    text = _reported(tree.get("m"), tree.get, set())
    assert len(text) <= _CLAIM_BUDGET
    assert text.splitlines()[-1].startswith("… and") or len(text.splitlines()) == 40


async def test_the_fix_round_count_is_the_milestone_s_own():
    """Read off the node: a check failure has no verdict record to carry it."""
    node = _Node("m", checks=[{"type": "command", "cmd": "sh gate.sh"}], children=["a"])
    node.fix_rounds = 1
    tree = Tree([node, _Node("a", parent="m")])
    out = await _sweep(tree, checks=lambda d: {"ran": 1, "results": [
        {"type": "command", "name": "sh gate.sh", "passed": False, "output": "exit 1"}]},
        verifier=_says("GODKENDT"), should_stop=lambda: False)
    assert out["failures"][0]["fix_rounds"] == 1


# ═══ ownership, the parts that are not the engine ════════════════════════════════════════════════

async def test_a_repository_a_task_created_inside_the_project_is_read_file_by_file(tmp_path):
    from glyph.agent.dev_env import changed_between, committed_since, repository_heads, worktree_fingerprint
    repo = _repo(tmp_path / "app")
    before = await worktree_fingerprint([str(repo)], str(repo))
    heads = await repository_heads([str(repo)])
    web = repo / "web"
    web.mkdir()
    _git(web, "init", "-q")
    _git(web, "config", "user.email", "t@t")
    _git(web, "config", "user.name", "t")
    (web / "verify.sh").write_text("exit 0\n")
    after = await worktree_fingerprint([str(repo)], str(repo))
    assert changed_between(before, after) == ["web/verify.sh"]
    _git(web, "add", "-A")
    _git(web, "commit", "-qm", "scaffold")
    assert await committed_since(heads, str(repo), [str(repo)]) == ["web/verify.sh"]


async def test_a_repository_that_was_already_inside_counts_only_what_changed_since(tmp_path):
    from glyph.agent.dev_env import committed_since, repository_heads
    repo = _repo(tmp_path / "app")
    web = repo / "web"
    web.mkdir()
    _git(web, "init", "-q")
    _git(web, "config", "user.email", "t@t")
    _git(web, "config", "user.name", "t")
    (web / "old.js").write_text("old\n")
    _git(web, "add", "-A")
    _git(web, "commit", "-qm", "old")
    heads = await repository_heads([str(repo)])
    (web / "new.js").write_text("new\n")
    _git(web, "add", "-A")
    _git(web, "commit", "-qm", "new")
    assert await committed_since(heads, str(repo), [str(repo)]) == ["web/new.js"]


async def test_a_repository_with_no_commit_is_recorded_and_its_first_commit_counts(tmp_path):
    from glyph.agent.dev_env import committed_since, repository_heads
    repo = tmp_path / "fresh"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    heads = await repository_heads([str(repo)])
    assert list(heads.values()) and all(heads.values())
    assert await committed_since(heads, str(repo), [str(repo)]) == []     # still nothing committed
    (repo / "verify.sh").write_text("exit 0\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "first")
    assert await committed_since(heads, str(repo), [str(repo)]) == ["verify.sh"]


def test_a_big_picture_of_what_was_uncommitted_lives_beside_the_task_not_in_it(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore
    store = BlueprintStore(str(tmp_path))
    dirty = {f"gen/file{i}.js": "h" * 40 for i in range(500)}
    store.write_node("s", TaskNode(id="a", title="A", baseline=store.baseline_for("s", {"/r": "abc"}, dirty)))
    text = (tmp_path / "blueprints" / "s" / "a.md").read_text()
    assert "gen/file1.js" not in text and len(text) < 2000
    assert store.dirty_of("s", store.get_node("s", "a").baseline) == dirty
    store.decompose("s", "a", [TaskNode(id="a-1", title="A1")])
    child = store.get_node("s", "a-1")
    assert store.dirty_of("s", child.baseline) == dirty
    child.baseline = {}
    store.write_node("s", child)
    store.release_baseline("s", {"dirty_ref": store.get_node("s", "a").baseline["dirty_ref"]})
    assert store.dirty_of("s", store.get_node("s", "a").baseline) == dirty     # the parent still uses it
    ref = store.get_node("s", "a").baseline
    parent = store.get_node("s", "a")
    parent.baseline = {}
    store.write_node("s", parent)
    store.release_baseline("s", ref)
    assert store.dirty_of("s", ref) is None
    assert sorted(n.id for n in store.list_nodes("s")) == ["a", "a-1"]     # the sidecar is no task


def test_a_small_picture_stays_inline_and_unknown_stays_unknown(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore
    store = BlueprintStore(str(tmp_path))
    assert store.baseline_for("s", {}, {"a.js": "h"}) == {"heads": {}, "dirty": {"a.js": "h"}}
    assert store.dirty_of("s", {"heads": {}, "dirty": None}) is None
    assert store.dirty_of("s", {"heads": {}, "dirty_ref": "0" * 40}) is None


def test_the_milestone_fields_survive_a_write_and_a_read(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore
    store = BlueprintStore(str(tmp_path))
    store.write_node("s", TaskNode(id="m", title="M", fix_rounds=2, unjudged="its judge gave no verdict\ntwice"))
    store.write_node("s", TaskNode(id="m-fix-1", title="Fix", fix_for="m"))
    m = store.get_node("s", "m")
    assert (m.fix_rounds, m.unjudged) == (2, "its judge gave no verdict\ntwice")
    assert store.get_node("s", "m-fix-1").fix_for == "m"


async def test_replanning_a_task_keeps_what_its_earlier_attempts_left_on_record(db, tmp_path):
    from glyph.builtin.tools import TaskWriteTool
    from glyph.knowledge.blueprint import BlueprintStore
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    tool = TaskWriteTool()
    tool.db, tool.session_id, tool.fallback_dir = db, "s1", str(tmp_path / "p")
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s1", TaskNode(id="a", title="Old", delegation_id="d1",
                                    baseline={"heads": {"/r": "abc"}, "dirty": None}, touched=["verify.sh"]))
    out = await tool.run(tool.args_model(id="a", title="New plan for a", acceptance="It works."))
    assert out["ok"] is True
    a = store.get_node("s1", "a")
    assert a.title == "New plan for a"
    assert (a.delegation_id, a.baseline, a.touched) == ("d1", {"heads": {"/r": "abc"}, "dirty": None}, ["verify.sh"])
    b = TaskNode(id="b", title="Settled", settled_at="2026-01-01 00:00:00 +0000", fix_rounds=1,
                 unjudged="the run was stopped before it was judged")
    store.write_node("s1", b)
    await tool.run(tool.args_model(id="b", title="Settled, replanned"))
    b = store.get_node("s1", "b")
    assert (b.settled_at, b.fix_rounds, b.unjudged) == ("2026-01-01 00:00:00 +0000", 1,
                                                        "the run was stopped before it was judged")


async def test_a_log_ready_service_whose_address_no_longer_answers_is_not_adopted(tmp_path, monkeypatch):
    from glyph.devenv.plan import Service
    runner = _plan(monkeypatch, Service(name="api", where="host", start="node server.js", root=str(tmp_path),
                                        ready={"log": "Server ready"}))
    tm = Tmux(runner.tmux.session_name("p1"),
              {"api": "Server ready on http://localhost:4000\nError: boom\n    at crash (server.js:1)"})
    db = FakeDB()

    async def answers(url):
        return False

    got = await runner.observe_running_url(db, "p1", [("a", str(tmp_path))], run_command=tm, answers=answers)
    assert got["url"] == "" and not db.project.get("preview_url")

    async def alive(url):
        return True

    got = await runner.observe_running_url(db, "p1", [("a", str(tmp_path))], run_command=tm, answers=alive)
    assert got["url"] == "http://localhost:4000"


def test_a_structural_pass_never_vouches_on_its_own():
    """A `file_exists` on a file that was there before the task says nothing about the task's work.
    The close path let it vouch while the rescue and a milestone's own record both refused."""
    from glyph.agent.accept_runner import accept_verdict
    results = [{"type": "file_exists", "name": "README.md", "path": "README.md", "passed": True, "output": ""},
               {"type": "command", "name": "sh verify.sh", "passed": True, "output": "",
                "self_authored": "it runs verify.sh, which this task wrote"}]
    passed, warnings, independent = accept_verdict(results, is_own=lambda r: bool(r.get("self_authored")))
    assert passed is True and independent is False
    assert any("task's own" in w for w in warnings)


async def test_engine_a_round_of_the_fix_loop_that_blocks_is_not_put_to_the_person_yet(db, tmp_path, monkeypatch):
    """With someone watching, a blocked task gets a card and an inbox notification. A fix task with
    rounds left is not a decision for anyone: it gets another round when the pass ends."""
    class _Watching:
        def deny_session(self, session_id):
            pass

    def prepare(work):
        _unowned_repo(work)
        (work / "gate.sh").write_text("exit 1\n")
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "gate")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare, stats={}, approvals=_Watching(),
        nodes=[TaskNode(id="m", title="Milestone", children=["a"],
                        checks=[{"type": "command", "cmd": "sh gate.sh", "name": "sh gate.sh"}]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    notes = [n["title"] for n in await db.list_notifications()]
    assert [t for t in notes if t.startswith("Blocked:")] == []     # not even the last round, at the cap:
    assert notes.count("A milestone does not hold") == 1            # its milestone says it, once
    assert "Plan partially completed" not in notes


async def test_engine_a_task_written_under_a_task_that_ran_owns_what_that_task_wrote(db, tmp_path, monkeypatch):
    """The orchestrator replans between runs with task_write — no decompose, so nothing copies the
    baseline: the child finds it on its ancestor."""
    def between(store, work):
        if store.get_node("s1", "a-1") is None:
            store.write_node("s1", TaskNode(id="a-1", title="Terrain layer", parent="a", checks=GATE))

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, runs=2, between=between,
        nodes=[TaskNode(id="a", title="Terrain channel")],
        acts={"Terrain layer": lambda work: (work / "terrain.js").write_text("// child\n"),
              "Terrain channel": _write_gate},
        judge=_no)
    assert "a-1" in asked


def test_run_plan_gives_every_milestone_its_rounds_back_and_refuses_a_second_queued_run(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from glyph import config, server
    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        bp = BlueprintStore(resolve_blueprint_base("", server.project_dir(pid), sid))
        bp.write_node(sid, TaskNode(id="m", title="M", acceptance="It rises.", status="done",
                                    children=["a"], fix_rounds=MILESTONE_FIX_ROUNDS))
        bp.write_node(sid, TaskNode(id="a", title="A", parent="m", status="done"))
        answers = [False, True]

        async def enqueue(session_id, project_id, text, **kw):
            return answers.pop(0)

        monkeypatch.setattr(server.engine, "enqueue", enqueue)
        r = client.post(f"/api/sessions/{sid}/run-plan", json={}).json()
        assert r == {"ok": True, "already_queued": True}
        assert bp.get_node(sid, "m").fix_rounds == MILESTONE_FIX_ROUNDS      # nothing was queued
        r = client.post(f"/api/sessions/{sid}/run-plan", json={}).json()
        assert r == {"ok": True}
        assert bp.get_node(sid, "m").fix_rounds == 0
        got = client.get(f"/api/sessions/{sid}/blueprint").json()["nodes"]
        assert {n["id"]: n["fix_rounds"] for n in got} == {"a": 0, "m": 0}



async def test_with_verification_off_a_parent_keeps_no_yes_over_a_sub_milestone_whose_no_is_on_record():
    tree = Tree([_Node("root", acceptance="The game plays.", children=["m"],
                       results=[_own(type="verdict", name="milestone verdict", passed=True, basis="old")]),
                 _Node("m", acceptance="It rises.", children=["a"], parent="root",
                       results=[_own(type="verdict", name="milestone verdict", passed=False, output="AFVIST")]),
                 _Node("a", parent="m")])
    await _sweep(tree, verifier=None, unjudged=[], should_stop=lambda: False)
    assert not [r for r in tree.get("root").check_results if r.get("passed") is True]


async def test_engine_stop_pressed_after_the_last_task_was_accepted_leaves_the_milestone_owed_not_done(db, tmp_path, monkeypatch):
    """Every task done, Stop pressed while the last one was being written down: the sweep used to be
    skipped, and the plan read done over a promise nobody had judged."""
    import glyph.agent.engine as engine_module
    stats = {}
    real_record = engine_module.record_leaf_result

    def record(*a, **k):
        stats["engine"].request_stop("s1")
        return real_record(*a, **k)

    monkeypatch.setattr(engine_module, "record_leaf_result", record)
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert store.get_node("s1", "a").status == "done"
    assert "m" not in asked
    assert store.get_node("s1", "m").unjudged == "the run was stopped before it was judged"
    assert (await db.get_session("s1"))["status"] == "stopped"

async def test_a_stop_with_nothing_left_to_judge_is_not_an_unsettled_plan():
    tree = Tree([_Node("root", children=["a"]), _Node("a", parent="root")])
    out = await _sweep(tree, verifier=_says("GODKENDT"), should_stop=lambda: True)
    assert out["stopped"] is False


# ═══ round five: what the recheck of the bounded loop found ══════════════════════════════════════

def _always_no_for_milestones(nid, acc):
    return (False, "AFVIST — it does not hold.") if acc.startswith("THIS IS A MILESTONE") else (True, "GODKENDT")


async def test_engine_a_fix_task_that_splits_is_still_judged_with_its_milestone(db, tmp_path, monkeypatch):
    """Split, the fix task became a container with the milestone's promise: judged first, given a fix
    task of its own with a fresh budget, one level deeper every round — and never escalated."""
    stats = {}

    def split_the_fix(work):
        s = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p")))
        fixes = [n for n in s.list_nodes("s1") if n.fix_for == "m" and n.parent == "m" and not n.children]
        for f in fixes:
            s.decompose("s1", f.id, [TaskNode(id=f"{f.id}-part", title=f"Part of {f.id}")])

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={"Part of": lambda work: None, "Make 'Milestone' hold": split_the_fix},
        judge=_always_no_for_milestones)
    assert stats["refused"] == 0 and stats["continuations"] <= MILESTONE_FIX_ROUNDS
    assert any(n.id.endswith("-part") for n in store.list_nodes("s1"))       # the split did happen
    assert not [n.id for n in store.list_nodes("s1") if "-fix-1-fix-" in n.id or n.id.count("-fix-") > 1]
    assert all(n.fix_for == "m" for n in store.list_nodes("s1") if n.id.endswith("-part"))
    held = _milestone_notes(await db.list_notifications())
    assert len(held) == 1 and held[0]["body"].startswith("Milestone:")


async def test_engine_a_fix_round_that_was_stopped_is_not_done(db, tmp_path, monkeypatch):
    stats = {}

    def stop_during_the_fix(work):
        stats["engine"].request_stop("s1")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={"Make 'Milestone' hold": stop_during_the_fix}, judge=_always_no_for_milestones)
    fix = store.get_node("s1", "m-fix-1")
    assert fix is not None
    assert fix.status != "done" and not (fix.result or "").startswith("⏹")
    assert stats["continuations"] == 1                 # the round the stop landed in, and no other
    assert (await db.get_session("s1"))["status"] != "done"


async def test_engine_a_round_that_is_not_in_the_queue_does_not_leave_the_plan_reading_queued(db, tmp_path, monkeypatch):
    """A Stop takes the next round out of the queue; the run that queued it must not then say queued."""
    stats = {}
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats, max_enqueues=0,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=_always_no_for_milestones)
    # max_enqueues=0 refuses the round the way a Stop that took it out of the queue leaves it
    assert (await db.get_session("s1"))["status"] == "stopped"


async def test_a_stop_takes_a_waiting_plan_round_out_of_the_queue(db):
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: None,
                    store_factory=lambda pid: None, broadcast=lambda d: None,
                    reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan", continuation=True)
    engine.request_stop("s1")
    assert await engine.drop_pending_plan("s1") is True
    assert engine._pending == []
    assert (await db.get_session("s1"))["status"] == "stopped"
    assert any("the next round was not started" in (m["content"] or "") for m in await db.get_messages("s1"))
    assert await db.list_queue_items() == []


async def test_engine_the_fix_for_one_milestone_that_breaks_another_is_caught(db, tmp_path, monkeypatch):
    """m1 held. m2's fix removed what m1 stood on. m1's YES was about work under it, which had not
    changed — so nothing asked again, and the plan read done over a broken milestone."""
    def judge(nid, acc):
        if not acc.startswith("THIS IS A MILESTONE"):
            return True, "GODKENDT"
        work = tmp_path / "work"
        if nid == "m1":
            return ((work / "m1.ok").exists(), "GODKENDT" if (work / "m1.ok").exists() else "AFVIST — m1.ok is gone")
        fixed = (work / "m2.ok").exists()
        return fixed, "GODKENDT" if fixed else "AFVIST — m2 is not there"

    def fix_m2(work):
        (work / "m2.ok").write_text("ok\n")
        (work / "m1.ok").unlink(missing_ok=True)

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats={},
        nodes=[TaskNode(id="root", title="Root", children=["m1", "m2"]),
               TaskNode(id="m1", title="Milestone 1", acceptance="m1 stands.", children=["a"], parent="root"),
               TaskNode(id="a", title="Task a", parent="m1"),
               TaskNode(id="m2", title="Milestone 2", acceptance="m2 stands.", children=["b"], parent="root"),
               TaskNode(id="b", title="Task b", parent="m2")],
        acts={"Make 'Milestone 2' hold": fix_m2, "Task a": lambda work: (work / "m1.ok").write_text("ok\n")},
        judge=judge)
    assert asked.count("m1") >= 2
    assert (await db.get_session("s1"))["status"] == "blocked"


async def test_engine_a_task_blocked_again_in_the_next_round_is_not_put_to_the_person_twice(db, tmp_path, monkeypatch):
    class _Watching:
        def deny_session(self, session_id):
            pass

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats={}, approvals=_Watching(),
        nodes=[TaskNode(id="root", title="Root", children=["m1", "m2"]),
               TaskNode(id="m1", title="Milestone 1", acceptance="It rises.", children=["a"], parent="root"),
               TaskNode(id="a", title="Task a", parent="m1"),
               TaskNode(id="m2", title="Milestone 2", children=["b"], parent="root"),
               TaskNode(id="b", title="Task b", parent="m2")],
        acts={},
        judge=lambda nid, acc: (False, "AFVIST") if (acc.startswith("THIS IS A MILESTONE") or nid == "b") else (True, "GODKENDT"))
    titles = [n["title"] for n in await db.list_notifications()]
    assert titles.count("Blocked: Task b") == 1


async def test_a_rewritten_milestone_keeps_its_tasks_and_its_new_promise_is_judged(db, tmp_path):
    from glyph.builtin.tools import TaskWriteTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s1", TaskNode(id="m", title="Milestone", acceptance="It rises.", status="in_progress",
                                    children=["a"], fix_rounds=2, unjudged="the run was stopped before it was judged",
                                    check_results=[{"type": "verdict", "container": True, "passed": True, "basis": "x"}]))
    store.write_node("s1", TaskNode(id="a", title="A", parent="m", status="done"))
    tool = TaskWriteTool()
    tool.db, tool.session_id, tool.fallback_dir = db, "s1", str(tmp_path / "p")
    assert (await tool.run(tool.args_model(id="m", title="Milestone", acceptance="It rises and shines.")))["ok"]
    m = store.get_node("s1", "m")
    assert m.children == ["a"]
    assert m.fix_rounds == 0                               # the old promise's rounds are not this one's
    assert m.unjudged == "its promise was rewritten and has not been judged"
    store.reconcile_done("s1")
    calls = []
    out = await _sweep(Tree(store.list_nodes("s1")), verifier=_says("GODKENDT", calls=calls), should_stop=lambda: False)
    assert [c[0] for c in calls] == ["m"]


async def test_rewriting_a_fix_task_with_a_promise_of_its_own_makes_it_an_ordinary_task(db, tmp_path):
    from glyph.builtin.tools import TaskWriteTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s1", TaskNode(id="m", title="Milestone", acceptance="It rises.", children=["m-fix-1"]))
    store.write_node("s1", TaskNode(id="m-fix-1", title="Make it hold", parent="m", acceptance="It rises.", fix_for="m"))
    tool = TaskWriteTool()
    tool.db, tool.session_id, tool.fallback_dir = db, "s1", str(tmp_path / "p")
    await tool.run(tool.args_model(id="m-fix-1", title="Make it hold", parent="m", acceptance="It rises."))
    assert store.get_node("s1", "m-fix-1").fix_for == "m"           # same promise: still the loop's
    await tool.run(tool.args_model(id="m-fix-1", title="Overlay", parent="m", acceptance="An overlay toggles."))
    assert store.get_node("s1", "m-fix-1").fix_for == ""            # its own promise: judged as its own


def test_a_task_split_off_a_fix_task_belongs_to_the_same_loop(tmp_path):
    store = BlueprintStore(str(tmp_path))
    store.write_node("s", TaskNode(id="m", title="M", children=["m-fix-1"]))
    store.write_node("s", TaskNode(id="m-fix-1", title="Fix", parent="m", fix_for="m"))
    store.decompose("s", "m-fix-1", [TaskNode(id="p1", title="P1")])
    assert store.get_node("s", "p1").fix_for == "m"


async def test_a_fix_task_container_is_not_judged_as_a_milestone():
    calls = []
    tree = Tree([_Node("m", acceptance="It rises.", children=["m-fix-1"]),
                 _Node("m-fix-1", acceptance="It rises.", children=["p"], parent="m"),
                 _Node("p", parent="m-fix-1")])
    fix = tree.get("m-fix-1")
    fix.fix_for = "m"
    tree.write(fix)
    await _sweep(tree, verifier=_says("AFVIST", calls=calls), should_stop=lambda: False)
    assert [c[0] for c in calls] == ["m"]


async def test_a_repository_that_appeared_after_the_baseline_counts_only_what_came_after(tmp_path):
    """A part registered mid-plan had its whole history counted as the task's own."""
    from glyph.agent.dev_env import committed_since
    part = tmp_path / "part"
    part.mkdir()
    _git(part, "init", "-q")
    _git(part, "config", "user.email", "t@t")
    _git(part, "config", "user.name", "t")
    (part / "package.json").write_text("{}\n")
    _dated_commit(part, "old", "2026-01-01T10:00:00+0000")
    at = "2026-06-01 00:00:00 +0000"
    assert await committed_since({}, str(part), [str(part)], at=at) == []
    (part / "new.js").write_text("new\n")
    _git(part, "add", "-A")
    _git(part, "commit", "-qm", "new")
    assert await committed_since({}, str(part), [str(part)], at=at) == ["new.js"]
    assert "package.json" in await committed_since({}, str(part), [str(part)])      # no `at`: all of it


async def test_engine_a_reopened_task_starts_against_the_tree_as_it_is(db, tmp_path, monkeypatch):
    """Settled, then reset: it used to be dated back to its first attempt, and a gate someone else
    committed since read as its own."""
    runs = {"n": 0}

    def between(store, work):
        runs["n"] += 1
        _write_gate(work)
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "someone else's gate")
        a = store.get_node("s1", "a")
        a.status, a.checks = "todo", GATE
        store.write_node("s1", a)

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, runs=2, between=between,
        nodes=[TaskNode(id="a", title="Terrain channel")],
        acts={"Terrain channel": lambda work: (work / "terrain.js").write_text(f"// {runs['n']}\n")},
        judge=lambda nid, acc: (True, "GODKENDT"))
    assert asked.count("a") == 1                 # the first run's verifier only
    assert store.get_node("s1", "a").status == "done"


async def test_engine_a_first_attempt_from_before_node_ids_still_dates_the_task(db, tmp_path, monkeypatch):
    def prepare(work):
        _git(work, "init", "-q")
        _git(work, "config", "user.email", "t@t")
        _git(work, "config", "user.name", "t")
        (work / "README.md").write_text("x\n")
        _dated_commit(work, "base", "2026-01-01T10:00:00+0000")
        _write_gate(work)
        _dated_commit(work, "a: terrain channel", "2026-01-01T12:00:00+0000")

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.add_delegation("d-old", "s1", None, "t", title="Terrain channel")                # before node ids
    await db.add_delegation("d-new", "s1", None, "t", title="Terrain channel", node_id="a")
    await db.conn.execute("UPDATE delegation SET created_at='2026-01-01 11:00:00' WHERE id='d-old'")
    await db.conn.execute("UPDATE delegation SET created_at='2026-01-01 13:00:00' WHERE id='d-new'")
    await db.conn.commit()

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(db, "create_project", _noop)
    monkeypatch.setattr(db, "create_session", _noop)
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare,
        nodes=[TaskNode(id="a", title="Terrain channel", checks=GATE, status="blocked", delegation_id="d-new")],
        acts={"Terrain channel": lambda work: (work / "terrain.js").write_text("// again\n")}, judge=_no)
    assert "a" in asked and store.get_node("s1", "a").status != "done"


async def test_engine_the_earliest_attempt_dates_the_task_not_the_latest(db, tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    def prepare(work):
        _git(work, "init", "-q")
        _git(work, "config", "user.email", "t@t")
        _git(work, "config", "user.name", "t")
        (work / "README.md").write_text("x\n")
        _dated_commit(work, "base", "2026-01-01T10:00:00+0000")
        _write_gate(work)
        _dated_commit(work, "a: terrain channel", "2026-01-01T12:00:00+0000")

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    for did, when in (("d1", "2026-01-01 11:00:00"), ("d2", "2026-01-01 13:00:00")):
        await db.add_delegation(did, "s1", None, "t", title="Terrain channel", node_id="a")
        await db.conn.execute(f"UPDATE delegation SET created_at='{when}' WHERE id='{did}'")
    await db.conn.commit()

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(db, "create_project", _noop)
    monkeypatch.setattr(db, "create_session", _noop)
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare,
        nodes=[TaskNode(id="a", title="Terrain channel", checks=GATE, status="blocked", delegation_id="d2")],
        acts={"Terrain channel": lambda work: (work / "terrain.js").write_text("// again\n")}, judge=_no)
    assert "a" in asked and store.get_node("s1", "a").status != "done"


async def test_engine_a_task_nothing_dates_treats_every_check_that_ran_as_possibly_its_own(db, tmp_path, monkeypatch):
    """A task that ran (a result on record) with no delegation row to date it: its history is
    unknown, so its committed gate cannot close it."""
    def prepare(work):
        _unowned_repo(work)
        _commit_gate(work)

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare,
        nodes=[TaskNode(id="a", title="Terrain channel", checks=GATE, status="blocked", result="Wrote verify.sh")],
        acts={"Terrain channel": lambda work: (work / "terrain.js").write_text("// again\n")}, judge=_no)
    assert "a" in asked and store.get_node("s1", "a").status != "done"
    stamped = [r for r in store.get_node("s1", "a").check_results if r.get("self_authored")]
    assert stamped and "cannot be told apart" in stamped[0]["self_authored"]


def test_a_milestone_of_structure_its_own_tasks_wrote_is_not_settled_by_it():
    own = _Node("m", checks=[{"type": "file_exists", "path": "out.json"}], children=["a"],
                results=[_own(type="file_exists", name="out.json", path="out.json", passed=True,
                              self_authored="it checks out.json, which this task wrote")])
    assert unverified_container(own)
    there = _Node("m", checks=[{"type": "file_exists", "path": "out.json"}], children=["a"],
                  results=[_own(type="file_exists", name="out.json", path="out.json", passed=True)])
    assert unverified_container(there) == ""


async def test_a_gitmodules_path_that_climbs_out_of_the_project_is_not_followed(tmp_path):
    from glyph.agent.dev_env import _scan
    outside = _repo(tmp_path / "elsewhere")
    repo = _repo(tmp_path / "app")
    (repo / "linked").symlink_to(outside)
    (repo / ".gitignore").write_text("linked\n")      # not in the status: only .gitmodules names it
    (repo / ".gitmodules").write_text(
        '[submodule "x"]\n\tpath = ../elsewhere\n\turl = x\n'
        f'[submodule "y"]\n\tpath = {outside}\n\turl = y\n'
        '[submodule "z"]\n\tpath = linked\n\turl = z\n')
    tops, _listed, _ = await _scan([str(repo)])
    assert [os.path.realpath(t) for t in tops] == [os.path.realpath(repo)]


async def test_a_submodule_that_was_already_there_counts_only_its_new_commits(tmp_path):
    from glyph.agent.dev_env import committed_since, repository_heads
    lib = _repo(tmp_path / "lib")
    (lib / "old.js").write_text("old\n")
    _git(lib, "add", "-A")
    _git(lib, "commit", "-qm", "old")
    repo = _repo(tmp_path / "app")
    subprocess.run(["git", "-C", str(repo), "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                    str(lib), "vendor-lib"], check=True, capture_output=True)
    _git(repo, "commit", "-qm", "add lib")
    sub = repo / "vendor-lib"
    _git(sub, "config", "user.email", "t@t")
    _git(sub, "config", "user.name", "t")
    heads = await repository_heads([str(repo)])
    assert any(os.path.realpath(t) == os.path.realpath(sub) for t in heads)
    (sub / "new.js").write_text("new\n")
    _git(sub, "add", "-A")
    _git(sub, "commit", "-qm", "new")
    got = await committed_since(heads, str(repo), [str(repo)])
    assert "vendor-lib/new.js" in got and "vendor-lib/old.js" not in got


def test_the_sidecar_folder_keeps_itself_out_of_the_project_s_history(tmp_path):
    store = BlueprintStore(str(tmp_path))
    store.baseline_for("s", {}, {f"f{i}": "h" for i in range(50)})
    assert (tmp_path / "blueprints" / "s" / ".baselines" / ".gitignore").read_text().strip() == "*"


async def test_engine_a_task_written_later_under_a_split_task_owns_that_task_s_gate(db, tmp_path, monkeypatch):
    """The split task keeps its baseline for tasks written under it later, whether the plan ended done
    or blocked: released at the end, a later task counted the split task's own gate as independent."""
    for outcome in ("done", "blocked"):
        work_root = tmp_path / outcome
        work_root.mkdir()

        def split(work):
            _write_gate(work)
            s = BlueprintStore(resolve_blueprint_base(str(work), str(work_root / "p")))
            if s.get_node("s1", "a-1") is None:
                s.decompose("s1", "a", [TaskNode(id="a-1", title="Piece")])

        def between(store, work):
            if store.get_node("s1", "a-2") is None:
                store.write_node("s1", TaskNode(id="a-2", title="Later piece", parent="a", checks=GATE))

        async def run(db2):
            return await _run_plan(
                db2, work_root, monkeypatch, prepare=_unowned_repo, runs=2, between=between,
                nodes=[TaskNode(id="a", title="Terrain channel")],
                acts={"Later piece": lambda work: (work / "later.js").write_text("// later\n"),
                      "Piece": lambda work: None, "Terrain channel": split},
                judge=lambda nid, acc: ((outcome == "done" or nid != "a-1") and nid != "a-2",
                                        "GODKENDT" if ((outcome == "done" or nid != "a-1") and nid != "a-2") else "AFVIST"))

        d = await Database.connect(str(work_root / "t.db"))
        try:
            store, asked = await run(d)
        finally:
            await d.close()
        assert "a-2" in asked, outcome
        assert store.get_node("s1", "a").baseline, outcome

async def test_is_anything_listening_is_a_connection_not_a_request():
    import socket
    from glyph.improve.smoke import address_answers
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    assert await address_answers(f"https://127.0.0.1:{port}/") is True      # no TLS, no response needed
    server.close()
    await server.wait_closed()
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    closed = s.getsockname()[1]
    s.close()
    assert await address_answers(f"http://127.0.0.1:{closed}/") is False
    assert await address_answers("") is None


async def test_a_log_ready_service_that_cannot_be_told_alive_does_not_hand_its_place_to_a_neighbour(tmp_path, monkeypatch):
    from glyph.devenv.plan import Service
    runner = _plan(monkeypatch,
                   Service(name="web", where="host", start="next dev", root=str(tmp_path), ready={"log": "Ready"}),
                   Service(name="dev", where="host", start="vite", root=str(tmp_path)))
    tm = Tmux(runner.tmux.session_name("p1"),
              {"web": "Ready in 3.2s\n  - Local: https://localhost:3000", "dev": VITE})
    db = FakeDB()

    async def unknown(url):
        return None

    got = await runner.observe_running_url(db, "p1", [("a", str(tmp_path))], run_command=tm, answers=unknown)
    assert got["url"] == "" and not db.project.get("preview_url")


async def test_the_status_path_checks_a_log_ready_service_is_still_listening(tmp_path, monkeypatch):
    """The real `_preview_status`, with a real closed port: the server must pass the check in."""
    import socket
    import glyph.server as server
    from glyph.devenv import runner
    from glyph.devenv.plan import Service
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    closed = s.getsockname()[1]
    s.close()
    svc = Service(name="api", where="host", start="node server.js", root=str(tmp_path), ready={"log": "Server ready"})
    monkeypatch.setattr(runner, "resolve_project_plan", lambda parts: [svc])
    monkeypatch.setattr("glyph.devenv.plan.resolve_project_plan", lambda parts: [svc])

    async def environment_status(db, project_id, parts, *, run_command):
        return {"ok": True, "running": True, "services": [{"name": "api", "state": "running"}]}

    monkeypatch.setattr(runner, "environment_status", environment_status)
    tm = Tmux(runner.tmux.session_name("p1"), {"api": f"Server ready on http://127.0.0.1:{closed}\ncrashed"})
    monkeypatch.setattr(server, "_tmux_optional_run_command", tm)
    db = FakeDB()
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server.shutil, "which", lambda name: "/usr/bin/tmux")
    got = await server._preview_status("p1", [("a", str(tmp_path))])
    assert got["preview"]["url"] == "" and not db.project.get("preview_url")


async def test_a_plan_run_is_refused_while_that_plan_is_running_but_its_own_next_round_is_not(db):
    from glyph.agent.engine import WorkItem
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: None,
                    store_factory=lambda pid: None, broadcast=lambda d: None,
                    reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    engine._running = {"p1": WorkItem("s1", "p1", "Execute the plan.", run_mode="execute_plan")}
    assert await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan") is False
    assert await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan", continuation=True) is True


async def test_two_plan_runs_asked_for_at_once_write_one_request(db):
    sent = []
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: None,
                    store_factory=lambda pid: None, broadcast=sent.append,
                    reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    got = await asyncio.gather(*(engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
                                 for _ in range(2)))
    assert sorted(got) == [False, True]
    assert len([m for m in await db.get_messages("s1") if m["role"] == "user"]) == 1
    assert {"type": "session_status", "session_id": "s1", "status": "queued"} in sent


async def test_engine_a_leaf_a_person_marked_done_is_owned_before_its_milestone_is_judged(db, tmp_path, monkeypatch):
    def between(store, work):
        a = store.get_node("s1", "a")
        if a.status != "done":
            store.set_status("s1", "a", "done")             # the card's Fix

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, runs=2, between=between,
        nodes=[TaskNode(id="m", title="Milestone", children=["a"], checks=GATE),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={"Terrain channel": _write_gate},
        judge=lambda nid, acc: (False, "AFVIST") if nid == "a" else (True, "GODKENDT"))
    a = store.get_node("s1", "a")
    assert "verify.sh" in a.touched and a.baseline == {}
    assert "m" in asked


async def test_a_stop_does_not_mark_a_milestone_that_holds_or_one_that_failed():
    held_basis = None
    tree = Tree([_Node("root", children=["m1", "m2", "m3"]),
                 _Node("m1", acceptance="One.", children=["a"], parent="root"), _Node("a", parent="m1"),
                 _Node("m2", acceptance="Two.", children=["b"], parent="root"), _Node("b", parent="m2"),
                 _Node("m3", acceptance="Three.", children=["c"], parent="root"), _Node("c", parent="m3")])
    await _sweep(tree, verifier=_says("GODKENDT"), should_stop=lambda: False)     # all hold
    m2 = tree.get("m2")
    m2.check_results = [_own(type="verdict", name="milestone verdict", passed=False, output="AFVIST")]
    tree.write(m2)
    m3 = tree.get("m3")
    m3.unjudged = "its judge gave no verdict, twice"
    m3.check_results = []
    tree.write(m3)
    out = await _sweep(tree, verifier=_says("GODKENDT"), should_stop=lambda: "stopped")
    assert out["stopped"] is True
    assert tree.get("m1").unjudged == ""                                   # it holds, about this work
    assert tree.get("m2").unjudged == ""                                   # its NO says why already
    assert tree.get("m3").unjudged == "its judge gave no verdict, twice"   # its own reason survives


async def test_a_settled_or_regrouped_milestone_loses_a_stale_not_judged_mark():
    tree = Tree([_Node("m", acceptance="It rises.", children=["a"],
                       results=[_own(type="verdict", name="milestone verdict", passed=True, basis="?")]),
                 _Node("a", parent="m")])
    await _sweep(tree, verifier=_says("GODKENDT"), should_stop=lambda: False)
    m = tree.get("m")
    m.unjudged = "the run was stopped before it was judged"
    tree.write(m)
    await _sweep(tree, verifier=_says("GODKENDT"), should_stop=lambda: False)        # settled: same basis
    assert tree.get("m").unjudged == ""


async def test_a_failing_check_or_an_independent_green_one_clears_the_mark():
    for passed, expect_failure in ((False, True), (True, False)):
        tree = Tree([_Node("m", checks=[{"type": "command", "cmd": "npm test"}], children=["a"]),
                     _Node("a", parent="m")])
        m = tree.get("m")
        m.unjudged = "the run was stopped before it was judged"
        tree.write(m)
        out = await _sweep(tree, checks=lambda d, p=passed: {"ran": 1, "results": [
            {"type": "command", "name": "npm test", "passed": p, "output": ""}]},
            verifier=_says("GODKENDT"), should_stop=lambda: False)
        assert bool(out["failures"]) is expect_failure
        assert tree.get("m").unjudged == ""


async def test_engine_the_next_round_of_a_blocked_fix_task_is_told_what_stopped_it(db, tmp_path, monkeypatch):
    prompts = []

    def prepare(work):
        _unowned_repo(work)
        (work / "gate.sh").write_text('if [ -f step1 ]; then echo second-problem; else echo first-problem; fi\nexit 1\n')
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "gate")

    def fix(work):
        (work / "step1").write_text("x\n")

    class _Recording(_Worker):
        async def complete(self, messages, tools, **kw):
            prompts.append("\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "user"))
            return await super().complete(messages, tools, **kw)

    monkeypatch.setattr(sys.modules[__name__], "_Worker", _Recording)
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare, stats={},
        nodes=[TaskNode(id="m", title="Milestone", children=["a"],
                        checks=[{"type": "command", "cmd": "sh gate.sh", "name": "sh gate.sh"}]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={"Make 'Milestone' hold": fix}, judge=lambda nid, acc: (True, "GODKENDT"))
    body = store.get_node("s1", "m-fix-1").body
    assert "What stopped the last round:" in body
    assert "second-problem" in body.split("What stopped the last round:")[-1]


async def test_engine_the_notice_comes_before_the_request_it_explains(db, tmp_path, monkeypatch):
    stats = {}
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats, max_enqueues=1,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=_always_no_for_milestones)
    msgs = await db.get_messages("s1")
    notice = next(i for i, m in enumerate(msgs) if "another round to make it hold" in (m.get("content") or ""))
    request = next(i for i, m in enumerate(msgs) if m["role"] == "user" and i > 0
                   and m["content"] == "Execute the plan.")
    assert notice < request


def test_run_plan_leaves_the_rounds_alone_while_the_plan_is_running(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from glyph import config, server
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        bp = BlueprintStore(resolve_blueprint_base("", server.project_dir(pid), sid))
        bp.write_node(sid, TaskNode(id="m", title="M", acceptance="It rises.", children=["a"], fix_rounds=1))
        bp.write_node(sid, TaskNode(id="a", title="A", parent="m"))

        async def enqueue(session_id, project_id, text, **kw):
            return True

        monkeypatch.setattr(server.engine, "enqueue", enqueue)
        client.portal.call(server.app.state.db.set_session_status, sid, "running")
        client.post(f"/api/sessions/{sid}/run-plan", json={})
        assert bp.get_node(sid, "m").fix_rounds == 1


async def test_engine_a_task_a_planner_writes_under_a_fix_task_is_judged_on_its_own_promise(db, tmp_path, monkeypatch):
    """The exemption followed the parent walk: any task under a fix task closed with no judge."""
    def add_a_task(work):
        s = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p")))
        if s.get_node("s1", "overlay") is None:
            s.write_node("s1", TaskNode(id="overlay", title="Overlay toggles", parent="m-fix-1",
                                        acceptance="Pressing O toggles the overlay."))

    stats = {}
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats, max_enqueues=1,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={"Overlay toggles": lambda work: None, "Make 'Milestone' hold": add_a_task},
        judge=_always_no_for_milestones)
    assert store.get_node("s1", "overlay") is not None
    assert "overlay" in asked


def test_stop_takes_the_plan_s_waiting_round_out_of_the_queue(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from glyph import config, server
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        client.post("/api/queue/pause")
        try:
            client.portal.call(lambda: server.engine.enqueue(sid, pid, "Execute the plan.",
                                                             run_mode="execute_plan", continuation=True))
            assert [i["session_id"] for i in client.get("/api/queue").json()["items"]] == [sid]
            client.post(f"/api/sessions/{sid}/stop")
            assert client.get("/api/queue").json()["items"] == []
            session = client.portal.call(server.app.state.db.get_session, sid)
            assert session["status"] == "stopped"
        finally:
            client.post("/api/queue/resume")


async def test_a_new_repository_with_nothing_committed_yet_adds_nothing_and_is_not_unknown(tmp_path):
    from glyph.agent.dev_env import committed_since
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    _git(fresh, "init", "-q")
    assert await committed_since({}, str(fresh), [str(fresh)], at="2026-01-01 00:00:00 +0000") == []
    assert await committed_since({}, str(fresh), [str(fresh)]) == []


# ═══ round six: Stop means stop, and the rest the recheck of round five found ════════════════════

async def test_engine_stop_ends_the_walk_and_nothing_left_reads_done(db, tmp_path, monkeypatch):
    """After a Stop every remaining task started a sub-agent that said "⏹ Stopped by user." at once —
    closed as done on a gate that was already green, or blocked with a card each."""
    stats = {}

    def prepare(work):
        _unowned_repo(work)
        _commit_gate(work)

    def stop(work):
        stats["engine"].request_stop("s1")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare, stats=stats,
        nodes=[TaskNode(id="root", title="Root", children=["b1", "b2", "b3"]),
               *[TaskNode(id=f"b{i}", title=f"Task b-{i}", parent="root", checks=GATE) for i in (1, 2, 3)]],
        acts={"Task b-1": stop}, judge=lambda nid, acc: (True, "GODKENDT"))
    nodes = {n.id: (n.status, n.result) for n in store.list_nodes("s1")}
    assert all(st == "todo" for nid, (st, _r) in nodes.items() if nid != "root")
    assert not any((r or "").startswith("⏹") for _st, r in nodes.values())
    assert asked == []
    assert (await db.get_session("s1"))["status"] == "stopped"
    notes = [n["title"] for n in await db.list_notifications()]
    assert not [t for t in notes if t.startswith("Blocked:")] and "Plan partially completed" not in notes
    delegations = await db.list_delegations("s1")
    assert len([d for d in delegations if (d.get("title") or "").startswith("Task b-")]) == 1


async def test_a_plan_round_asked_for_before_a_stop_does_not_start(db):
    """The worker had already taken the round off the queue when Stop landed; the run discarded the
    flag as it started, and the round ran in full."""
    from glyph.agent.engine import WorkItem
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: None,
                    store_factory=lambda pid: None, broadcast=lambda d: None,
                    reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    item = WorkItem("s1", "p1", "Execute the plan.", run_mode="execute_plan", queued_seq=engine._next_work_seq())
    engine.request_stop("s1")
    await engine._run(item)
    assert (await db.get_session("s1"))["status"] == "stopped"
    assert any("Stopped before the next round started" in (m["content"] or "")
               for m in await db.get_messages("s1"))


async def test_engine_a_stop_while_the_next_round_is_being_queued_is_kept(db, tmp_path, monkeypatch):
    stats = {}
    judged = []

    def judge(nid, acc):
        if acc.startswith("THIS IS A MILESTONE"):
            judged.append(nid)
            return False, "AFVIST"
        return True, "GODKENDT"

    orig_run_plan = _run_plan

    async def run():
        return await orig_run_plan(
            db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
            nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
                   TaskNode(id="a", title="Terrain channel", parent="m")],
            acts={}, judge=judge)

    real_reserved = Engine._enqueue_reserved
    writes = {"n": 0}

    async def stop_while_writing(self, *a, **k):
        writes["n"] += 1
        if writes["n"] > 1:                                  # the engine's own next round
            self.request_stop(a[0])
        return await real_reserved(self, *a, **k)

    monkeypatch.setattr(Engine, "_enqueue_reserved", stop_while_writing)
    store, asked = await run()
    assert judged == ["m"]                                  # the round never ran
    assert (await db.get_session("s1"))["status"] == "stopped"


async def test_engine_a_stop_during_the_notice_before_the_round_queues_nothing(db, tmp_path, monkeypatch):
    stats = {}
    real_add = db.add_message

    async def add_message(mid, sid, role, content, **kw):
        if "another round to make it hold" in (content or ""):
            stats["engine"].request_stop(sid)
        return await real_add(mid, sid, role, content, **kw)

    monkeypatch.setattr(db, "add_message", add_message)
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=_always_no_for_milestones)
    assert stats["continuations"] == 0
    assert (await db.get_session("s1"))["status"] == "stopped"


async def test_engine_a_stop_after_the_run_wrote_queued_does_not_leave_it_queued(db, tmp_path, monkeypatch):
    stats = {}
    real_status = db.set_session_status

    async def set_session_status(sid, status):
        await real_status(sid, status)
        if status == "queued" and "engine" in stats and stats["engine"]._running:
            stats["engine"].request_stop(sid)
            await stats["engine"].drop_pending_plan(sid)

    monkeypatch.setattr(db, "set_session_status", set_session_status)
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=_always_no_for_milestones)
    assert (await db.get_session("s1"))["status"] == "stopped"
    assert stats["engine"]._pending == []


async def test_engine_is_not_idle_while_it_still_owes_the_runs_last_write(db, tmp_path, monkeypatch):
    """`_running is None` is what `queue_idle` and the queue snapshot read as "nothing is running".
    It was cleared at the TOP of the worker's `finally`, while the queued-to-stopped correction
    below it had not run yet — so there was a window where the engine looked finished and still
    owed a write. A waiter polling at 10 ms landed in it and read `queued`; the 50 ms poll this
    file used to do mostly did not, which is why it surfaced as 2 flaky runs in 6 rather than as
    a bug. Asserted on the ORDER rather than on a sleep, so it cannot go back to being flaky."""
    stats = {}
    real_status = db.set_session_status
    running_at_final_write = {}

    async def set_session_status(sid, status):
        if status == "stopped":
            running_at_final_write["item"] = dict(stats["engine"]._running)
        await real_status(sid, status)
        if status == "queued" and "engine" in stats and stats["engine"]._running:
            stats["engine"].request_stop(sid)
            await stats["engine"].drop_pending_plan(sid)

    monkeypatch.setattr(db, "set_session_status", set_session_status)
    await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=_always_no_for_milestones)

    assert "item" in running_at_final_write, "the run never made its correcting write"
    assert running_at_final_write["item"], (
        "the engine reported itself idle before writing the run's final status — anything "
        "waiting for the queue to drain can read a status the run was still about to change")


async def test_run_plan_right_after_a_run_ended_is_a_new_run(db):
    from glyph.agent.engine import WorkItem
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: None,
                    store_factory=lambda pid: None, broadcast=lambda d: None,
                    reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    engine._running = {"p1": WorkItem("s1", "p1", "Execute the plan.", run_mode="execute_plan", finished=True)}
    assert await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan") is True


async def test_a_planning_run_may_start_its_own_plan(db):
    from glyph.agent.engine import WorkItem
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: None,
                    store_factory=lambda pid: None, broadcast=lambda d: None,
                    reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    engine._running = {"p1": WorkItem("s1", "p1", "Plan the game", run_mode="normal")}
    assert await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan") is True


async def test_a_file_sent_to_a_running_plan_leaves_it_running(db):
    from glyph.agent.engine import WorkItem
    sent = []
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: None,
                    store_factory=lambda pid: None, broadcast=sent.append,
                    reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_status("s1", "running")
    engine._running = {"p1": WorkItem("s1", "p1", "Execute the plan.", run_mode="execute_plan")}
    engine._plan_sessions.add("s1")
    await engine.user_said("s1", "p1", "here is the sprite", attachments=["att1"])
    assert (await db.get_session("s1"))["status"] == "running"
    assert not [e for e in sent if e.get("type") == "session_status"]
    await db.set_session_status("s1", "queued")      # whatever the stored status says meanwhile
    assert await engine.user_said("s1", "p1", "and how is it going?") is True   # still the plan's mailbox


async def test_a_failed_plan_run_write_lets_the_next_one_through(db, monkeypatch):
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: None,
                    store_factory=lambda pid: None, broadcast=lambda d: None,
                    reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    real = Engine._enqueue_reserved
    calls = {"n": 0}

    async def flaky(self, *a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("database is locked")
        return await real(self, *a, **k)

    monkeypatch.setattr(Engine, "_enqueue_reserved", flaky)
    with pytest.raises(RuntimeError):
        await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    assert engine._plan_reserved == set()
    assert await asyncio.wait_for(
        engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan"), 5) is True


async def test_a_stop_leaves_other_waiting_work_and_changes_nothing_when_no_round_waits(db):
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: None,
                    store_factory=lambda pid: None, broadcast=lambda d: None,
                    reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.create_session("s2", "p1", "S2")
    await db.set_session_status("s2", "done")
    assert await engine.drop_pending_plan("s2") is False
    assert (await db.get_session("s2"))["status"] == "done"
    await engine.enqueue("s1", "p1", "the sprite", attachments=["att1"])
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan", continuation=True)
    assert await engine.drop_pending_plan("s1") is True
    assert [(w.session_id, w.run_mode) for w in engine._pending] == [("s1", "normal")]


async def test_a_milestone_s_old_yes_is_judged_again_when_the_work_changed_and_its_checks_stop_rerunning():
    ran, calls = [], []

    def checks(declared):
        ran.append(1)
        return {"ran": 1, "results": [{"type": "command", "name": "sh verify.sh", "command": "sh verify.sh",
                                       "passed": True, "output": ""}]}

    tree = Tree([_Node("m", checks=[{"type": "command", "cmd": "sh verify.sh"}], children=["a"]),
                 _Node("a", parent="m", result="v1", touched=["verify.sh"])])
    await _sweep(tree, checks=checks, verifier=_says("GODKENDT", calls=calls), should_stop=lambda: False)
    assert len(calls) == 1
    await _sweep(tree, checks=checks, verifier=_says("GODKENDT", calls=calls), should_stop=lambda: False)
    assert len(ran) == 1                                   # settled, about this work
    redone = tree.get("a")
    redone.result = "v2"
    tree.write(redone)
    await _sweep(tree, checks=checks, verifier=_says("GODKENDT", calls=calls), should_stop=lambda: False)
    assert len(calls) == 2
    await _sweep(tree, checks=checks, verifier=_says("GODKENDT", calls=calls), should_stop=lambda: False)
    assert len(ran) == 2


async def test_engine_a_piece_of_a_fix_task_with_a_promise_of_its_own_is_judged_on_it(db, tmp_path, monkeypatch):
    def split(work):
        s = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p")))
        f = s.get_node("s1", "m-fix-1")
        if f is not None and not f.children:
            s.decompose("s1", "m-fix-1", [TaskNode(id="overlay", title="Overlay piece",
                                                    acceptance="Pressing O toggles the overlay.")])

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats={}, max_enqueues=1,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={"Overlay piece": lambda work: None, "Make 'Milestone' hold": split},
        judge=_always_no_for_milestones)
    assert store.get_node("s1", "m-fix-1-overlay") is not None or store.get_node("s1", "overlay") is not None
    assert any(n in asked for n in ("overlay", "m-fix-1-overlay"))


async def test_engine_a_reopened_task_that_splits_hands_its_first_attempt_s_gate_to_its_pieces(db, tmp_path, monkeypatch):
    runs = {"n": 0}

    def between(store, work):
        runs["n"] += 1
        store.set_status("s1", "a", "todo")

    def act(work):
        if runs["n"] == 0:
            _write_gate(work)
            return
        s = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p")))
        if s.get_node("s1", "a-1") is None:
            s.decompose("s1", "a", [TaskNode(id="a-1", title="Layer piece", checks=GATE)])

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, runs=2, between=between,
        nodes=[TaskNode(id="a", title="Terrain channel")],
        acts={"Layer piece": lambda work: (work / "layer.js").write_text("// piece\n"), "Terrain channel": act},
        judge=lambda nid, acc: (nid != "a-1", "GODKENDT" if nid != "a-1" else "AFVIST"))
    assert "verify.sh" in store.get_node("s1", "a").touched
    assert "a-1" in asked


async def test_a_refused_localhost_is_nothing_listening_not_cannot_tell():
    import socket
    from glyph.improve.smoke import address_answers
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    closed = s.getsockname()[1]
    s.close()
    assert await address_answers(f"http://localhost:{closed}/") is False


async def test_a_connection_that_never_answers_cannot_be_told(monkeypatch):
    from glyph.improve import smoke

    async def hang(*a, **k):
        await asyncio.sleep(10)

    monkeypatch.setattr(asyncio, "open_connection", hang)
    assert await smoke.address_answers("http://127.0.0.1:9/", timeout=0.2) is None


async def test_engine_a_gate_committed_in_a_repository_the_task_created_is_its_own(db, tmp_path, monkeypatch):
    """Dated by the baseline's time, to the second: `--before` includes commits made in that second."""
    import time
    from glyph.agent import dev_env
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    stamp = {}
    real_heads = dev_env.repository_heads

    async def heads(roots):
        stamp.setdefault("t", int(time.time()))
        return await real_heads(roots)

    monkeypatch.setattr(dev_env, "repository_heads", heads)

    def make_sub(work):
        sub = work / "gatekit"
        sub.mkdir(exist_ok=True)
        _git(sub, "init", "-q")
        _git(sub, "config", "user.email", "t@t")
        _git(sub, "config", "user.name", "t")
        (sub / "verify.sh").write_text("exit 0\n")
        when = f"@{stamp['t']} +0000"
        _dated_commit(sub, "gate", when)

    gate = [{"type": "command", "cmd": "sh gatekit/verify.sh", "name": "sh gatekit/verify.sh"}]
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo,
        nodes=[TaskNode(id="m", title="Milestone", children=["a"], checks=gate),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={"Terrain channel": make_sub},
        judge=lambda nid, acc: (True, "GODKENDT"))
    assert "gatekit/verify.sh" in store.get_node("s1", "a").touched
    assert "m" in asked


async def test_engine_a_repository_cloned_after_the_baseline_does_not_hand_its_history_to_the_task(db, tmp_path, monkeypatch):
    lib = tmp_path / "gatekit-src"
    lib.mkdir()
    _git(lib, "init", "-q")
    _git(lib, "config", "user.email", "t@t")
    _git(lib, "config", "user.name", "t")
    (lib / "verify.sh").write_text("exit 0\n")
    _dated_commit(lib, "old", "2025-01-01T10:00:00+0000")

    def clone(work):
        subprocess.run(["git", "clone", "-q", str(lib), str(work / "gatekit")], check=True, capture_output=True)
        (work / "terrain.js").write_text("// the work\n")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo,
        nodes=[TaskNode(id="a", title="Terrain channel")],
        acts={"Terrain channel": clone}, judge=lambda nid, acc: (True, "GODKENDT"))
    a = store.get_node("s1", "a")
    assert "gatekit/verify.sh" not in a.touched and "terrain.js" in a.touched


async def test_engine_a_task_blocked_again_keeps_its_one_card(db, tmp_path, monkeypatch):
    from glyph.agent.approval import ApprovalManager
    approvals = ApprovalManager()
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats={}, approvals=approvals,
        nodes=[TaskNode(id="root", title="Root", children=["m1", "m2"]),
               TaskNode(id="m1", title="Milestone 1", acceptance="It rises.", children=["a"], parent="root"),
               TaskNode(id="a", title="Task a", parent="m1"),
               TaskNode(id="m2", title="Milestone 2", children=["b"], parent="root"),
               TaskNode(id="b", title="Task b", parent="m2")],
        acts={},
        judge=lambda nid, acc: (False, "AFVIST") if (acc.startswith("THIS IS A MILESTONE") or nid == "b") else (True, "GODKENDT"))
    cards = [p for p in approvals.pending() if p.get("task_id") == "b"]
    assert len(cards) == 1


def test_a_failed_census_is_on_the_plan_and_a_passing_one_clears_it(tmp_path):
    store = BlueprintStore(str(tmp_path))
    store.write_node("s", TaskNode(id="a", title="A"))
    store.set_plan_record("s", "census", {"ok": False, "reason": "no deliverable", "missing": ["src/a.js"]})
    assert store.get_plan_record("s")["census"]["missing"] == ["src/a.js"]
    store.set_plan_record("s", "census", None)
    assert store.get_plan_record("s") == {}
    assert sorted(n.id for n in store.list_nodes("s")) == ["a"]


async def test_a_milestone_s_check_its_own_first_attempt_wrote_is_not_independent():
    """A leaf that split keeps what its first attempt wrote on itself — the milestone reads it there."""
    calls = []
    tree = Tree([_Node("m", checks=[{"type": "command", "cmd": "sh verify.sh"}], children=["m-1"],
                       touched=["verify.sh"]),
                 _Node("m-1", parent="m", touched=["layer.js"])])
    out = await _sweep(tree, checks=lambda d: {"ran": 1, "results": [
        {"type": "command", "name": "sh verify.sh", "command": "sh verify.sh", "passed": True, "output": ""}]},
        verifier=_says("GODKENDT", calls=calls), should_stop=lambda: False)
    assert [c[0] for c in calls] == ["m"]
    assert tree.get("m").check_results[0].get("self_authored")


# ═══ round seven ═════════════════════════════════════════════════════════════════════════════════

async def test_engine_a_stop_while_a_plan_run_starts_up_is_kept(db, tmp_path, monkeypatch):
    stats = {}
    real_history = Engine._build_history

    async def stop_during_setup(self, *a, **k):
        if "engine" in stats:
            stats["engine"].request_stop("s1")
            await stats["engine"].drop_pending_plan("s1")
        return await real_history(self, *a, **k)

    monkeypatch.setattr(Engine, "_build_history", stop_during_setup)
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="root", title="Root", children=["b1", "b2"]),
               TaskNode(id="b1", title="Task b-1", parent="root"), TaskNode(id="b2", title="Task b-2", parent="root")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert [d for d in await db.list_delegations("s1") if (d.get("title") or "").startswith("Task b-")] == []
    assert (await db.get_session("s1"))["status"] == "stopped"


async def test_a_stopped_planning_run_does_not_start_the_plan_it_wrote(db, tmp_path):
    from glyph.builtin.tools import TaskWriteTool
    from glyph.agent.llm import ToolCall
    from glyph.tools.base import ToolRegistry
    holder = {}

    class _Planner:
        model = "m"
        calls = 0

        async def complete(self, messages, tools, **kw):
            _Planner.calls += 1
            if _Planner.calls == 1:
                return AssistantTurn(content="", tool_calls=[ToolCall("w1", "task_write", json.dumps(
                    {"id": "t1", "title": "Build the terrain"}))])
            holder["engine"].request_stop("s1")
            return AssistantTurn(content="Planned.", tool_calls=[])

        def use_profile(self, name):
            pass

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    engine = Engine(db=db, llm_factory=lambda model=None: _Planner(),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([TaskWriteTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False)
    holder["engine"] = engine
    engine.approve_plan_start("s1")                     # a yes given earlier must not start it either
    engine.start()
    await engine.enqueue("s1", "p1", "plan the terrain")
    await engine.resume()
    await engine.queue_idle()
    assert not [w for w in engine._pending if w.run_mode == "execute_plan"]
    assert not [d for d in await db.list_delegations("s1") if d.get("title") == "Build the terrain"]
    assert any("not started, because you stopped" in (m["content"] or "") for m in await db.get_messages("s1"))


async def test_engine_a_stop_seen_by_the_sweep_ends_stopped_without_a_red_notification(db, tmp_path, monkeypatch):
    stats = {}

    def judge(nid, acc):
        if acc.startswith("THIS IS A MILESTONE"):
            stats["engine"].request_stop("s1")
            return True, "GODKENDT"
        return (nid != "b"), ("GODKENDT" if nid != "b" else "AFVIST")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="root", title="Root", children=["m1", "m2"]),
               TaskNode(id="m1", title="Milestone 1", acceptance="It rises.", children=["a"], parent="root"),
               TaskNode(id="a", title="Task a", parent="m1"),
               TaskNode(id="m2", title="Milestone 2", acceptance="It shines.", children=["x"], parent="root"),
               TaskNode(id="x", title="Task x", parent="m2"),
               TaskNode(id="b", title="Task b", parent="root")],
        acts={}, judge=judge)
    assert (await db.get_session("s1"))["status"] == "stopped"
    assert "Plan partially completed" not in [n["title"] for n in await db.list_notifications()]


async def test_engine_one_stop_is_one_stop_notice(db, tmp_path, monkeypatch):
    """The walk stops on a later task while a finished milestone is still owed its judgement: the walk
    said "⏹ Stopped", and the sweep said it again."""
    stats = {}

    def stop(work):
        stats["engine"].request_stop("s1")

    await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="root", title="Root", children=["m", "b"]),
               TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"], parent="root"),
               TaskNode(id="a", title="Terrain channel", parent="m"),
               TaskNode(id="b", title="Later task", parent="root")],
        acts={"Later task": stop}, judge=lambda nid, acc: (True, "GODKENDT"))
    notes = [m["content"] for m in await db.get_messages("s1") if m["role"] == "note"]
    assert len([n for n in notes if n.startswith("⏹")]) == 1

async def test_engine_a_milestone_at_its_cap_is_handed_over_even_when_the_plan_is_stopped(db, tmp_path, monkeypatch):
    stats = {}

    def judge(nid, acc):
        if acc.startswith("THIS IS A MILESTONE"):
            stats["engine"].request_stop("s1")
            return False, "AFVIST — still flat."
        return True, "GODKENDT"

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"],
                        fix_rounds=MILESTONE_FIX_ROUNDS),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=judge)
    assert [n["title"] for n in await db.list_notifications()].count("A milestone does not hold") == 1
    assert (await db.get_session("s1"))["status"] == "stopped"


async def test_a_stop_while_the_next_round_waits_for_the_git_lock_says_stopped_at_once(db):
    from glyph.agent.engine import WorkItem
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: None,
                    store_factory=lambda pid: None, broadcast=lambda d: None,
                    reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    await db.set_session_status("s1", "queued")
    engine._running = {"p1": WorkItem("s1", "p1", "Execute the plan.", run_mode="execute_plan",
                               queued_seq=engine._next_work_seq())}
    engine.request_stop("s1")
    await engine.drop_pending_plan("s1")
    assert (await db.get_session("s1"))["status"] == "stopped"


async def test_a_milestone_its_green_checks_settled_is_rechecked_and_fails_when_broken():
    results = {"passed": True}
    ran = []

    def checks(declared):
        ran.append(1)
        return {"ran": 1, "results": [{"type": "command", "name": "npm test", "command": "npm test",
                                       "passed": results["passed"], "output": ""}]}

    tree = Tree([_Node("m", checks=[{"type": "command", "cmd": "npm test"}], children=["a"]),
                 _Node("a", parent="m", result="v1")])
    assert (await _sweep(tree, checks=checks, verifier=_says("GODKENDT"), should_stop=lambda: False))["failures"] == []
    await _sweep(tree, checks=checks, verifier=_says("GODKENDT"), should_stop=lambda: False)
    assert len(ran) == 1                                  # settled, about this work
    redone = tree.get("a")
    redone.result = "v2"
    tree.write(redone)
    results["passed"] = False
    out = await _sweep(tree, checks=checks, verifier=_says("GODKENDT"), should_stop=lambda: False)
    assert [f["id"] for f in out["failures"]] == ["m"]


async def test_an_old_yes_is_dropped_even_when_the_checks_cannot_run():
    calls = []
    tree = Tree([_Node("m", checks=[{"type": "command", "cmd": "sh verify.sh"}], children=["a"],
                       results=[_own(type="verdict", name="milestone verdict", passed=True, basis="old")]),
                 _Node("a", parent="m", result="v2")])
    await _sweep(tree, checks=lambda d: {"ran": 0, "results": []},
                 verifier=_says("GODKENDT", calls=calls), should_stop=lambda: False)
    assert [c[0] for c in calls] == ["m"]                   # judged again, not settled on the old YES


async def test_a_refused_reset_does_not_leave_stamps_that_kill_queued_plans(tmp_path, monkeypatch):
    from glyph import server
    from glyph.agent.engine import WorkItem
    d = await Database.connect(str(tmp_path / "db.sqlite"))
    try:
        monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
        monkeypatch.setattr(server, "_RESET_SESSION_STOP_TIMEOUT", 0.2)
        monkeypatch.setattr(server, "_RESET_SESSION_POLL_INTERVAL", 0.02)
        await d.create_project("p1", "P")
        await d.create_session("s0", "p1", "S0")
        await d.create_session("s1", "p1", "S1")
        engine = Engine(db=d, llm_factory=lambda model=None: None,
                        registry_factory=lambda store=None, disabled=None: None,
                        store_factory=lambda pid: None, broadcast=lambda e: None,
                        reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
        engine._running = {"p1": WorkItem("s0", "p1", "a long task")}          # never leaves
        await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
        class _NoProcesses:
            async def list(self):
                return {"running": [], "history": []}

            async def stop(self, pid):
                return True

        monkeypatch.setattr(server.app.state, "db", d, raising=False)
        monkeypatch.setattr(server.app.state, "engine", engine, raising=False)
        monkeypatch.setattr(server.app.state, "process_manager", _NoProcesses(), raising=False)
        res = await server.reset_project("p1")
        assert res["ok"] is False
        assert "s1" not in getattr(engine, "_stop_requested", {})
        assert [w.session_id for w in engine._pending] == ["s1"]
    finally:
        await d.close()


async def test_engine_the_same_census_finding_is_filed_once_and_names_the_task_that_promised_it(db, tmp_path, monkeypatch):
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, runs=2,
        nodes=[TaskNode(id="a", title="Terrain channel", acceptance="Creates `src/terrain.js`.")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    notes = [n["title"] for n in await db.list_notifications()]
    assert notes.count("Plan finished without its deliverable") == 1
    record = store.get_plan_record("s1")["census"]
    assert record["promised_by"]["src/terrain.js"] == ["Terrain channel"]


async def test_engine_a_census_that_passes_later_clears_the_record(db, tmp_path, monkeypatch):
    def between(store, work):
        (work / "src").mkdir(exist_ok=True)
        (work / "src" / "terrain.js").write_text("export const terrain = 1\n")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, runs=2, between=between,
        nodes=[TaskNode(id="a", title="Terrain channel", acceptance="Creates `src/terrain.js`.")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert store.get_plan_record("s1") == {}


def test_the_plan_record_reaches_the_plan_tab(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from glyph import config, server
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        bp = BlueprintStore(resolve_blueprint_base("", server.project_dir(pid), sid))
        bp.write_node(sid, TaskNode(id="a", title="A", status="done"))
        bp.set_plan_record(sid, "census", {"ok": False, "reason": "nothing", "missing": ["x.js"]})
        got = client.get(f"/api/sessions/{sid}/blueprint").json()
        assert got["plan"]["census"]["missing"] == ["x.js"]


async def test_rewriting_a_milestone_s_promise_hands_it_to_its_pending_fix_task(db, tmp_path):
    from glyph.builtin.tools import TaskWriteTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s1", TaskNode(id="m", title="Milestone", acceptance="It rises.", children=["a", "m-fix-1"]))
    store.write_node("s1", TaskNode(id="a", title="A", parent="m", status="done"))
    store.write_node("s1", TaskNode(id="m-fix-1", title="Make it hold", parent="m", acceptance="It rises.",
                                    fix_for="m"))
    tool = TaskWriteTool()
    tool.db, tool.session_id, tool.fallback_dir = db, "s1", str(tmp_path / "p")
    await tool.run(tool.args_model(id="m", title="Milestone", acceptance="It rises and shines."))
    assert store.get_node("s1", "m-fix-1").acceptance == "It rises and shines."


async def test_engine_a_piece_of_a_reopened_fix_task_owns_what_the_fix_task_wrote(db, tmp_path, monkeypatch):
    runs = {"n": 0}

    def between(store, work):
        runs["n"] += 1
        f = store.get_node("s1", "m-fix-1")
        if f is not None:
            store.set_status("s1", "m-fix-1", "todo")

    def fix(work):
        s = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p")))
        if runs["n"] == 1:
            _write_gate(work)                                  # the fix task's first attempt
        elif s.get_node("s1", "m-fix-1-piece") is None and s.get_node("s1", "piece") is None:
            s.decompose("s1", "m-fix-1", [TaskNode(id="piece", title="Gate piece", checks=GATE)])

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, runs=3, between=between, stats={}, max_enqueues=0,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={"Gate piece": lambda work: (work / "piece.js").write_text("// piece\n"),
              "Make 'Milestone' hold": fix},
        judge=_always_no_for_milestones)
    piece = store.get_node("s1", "piece") or store.get_node("s1", "m-fix-1-piece")
    assert piece is not None
    assert [r for r in piece.check_results if r.get("self_authored")]


async def test_a_normal_message_queued_before_a_stop_still_runs(db, tmp_path):
    from glyph.agent.engine import WorkItem
    from glyph.tools.base import ToolRegistry

    class _Quiet:
        model = "m"

        async def complete(self, *a, **kw):
            return AssistantTurn(content="Answered.", tool_calls=[], usage={})

        def use_profile(self, name):
            pass

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    engine = Engine(db=db, llm_factory=lambda model=None: _Quiet(),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False)
    item = WorkItem("s1", "p1", "here is the sprite", queued_seq=engine._next_work_seq())
    engine.request_stop("s1")
    await engine._run(item)
    msgs = await db.get_messages("s1")
    assert not any("Stopped before the next round" in (m["content"] or "") for m in msgs)
    assert (await db.get_session("s1"))["status"] != "stopped"


async def test_engine_a_fix_loop_never_reads_stopped_between_its_rounds(db, tmp_path, monkeypatch):
    seen = []
    real_status = db.set_session_status

    async def set_session_status(sid, status):
        seen.append(status)
        await real_status(sid, status)

    monkeypatch.setattr(db, "set_session_status", set_session_status)
    await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats={},
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=_always_no_for_milestones)
    assert "stopped" not in seen and "queued" in seen


async def test_the_milestone_judge_sees_what_a_split_fix_task_s_pieces_reported():
    from glyph.agent.milestones import _reported
    fix = _Node("m-fix-1", title="Make 'M' hold", children=["p1"], parent="m")
    fix.fix_for = "m"
    tree = Tree([_Node("m", acceptance="It rises.", children=["a", "m-fix-1"]), _Node("a", parent="m"),
                 fix, _Node("p1", parent="m-fix-1", result="raised the heightmap by the terrain scale")])
    assert "raised the heightmap" in _reported(tree.get("m"), tree.get, set())


async def test_a_run_plan_after_the_last_run_s_outcome_is_written_says_queued(db):
    from glyph.agent.engine import WorkItem
    sent = []
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: None,
                    store_factory=lambda pid: None, broadcast=sent.append,
                    reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    engine._running = {"p1": WorkItem("s1", "p1", "Execute the plan.", run_mode="execute_plan", finished=True)}
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    assert (await db.get_session("s1"))["status"] == "queued"
    assert {"type": "session_status", "session_id": "s1", "status": "queued"} in sent


async def test_is_anything_listening_reads_errors_the_way_they_mean(monkeypatch):
    import errno
    from glyph.improve import smoke

    def raising(err):
        async def open_connection(*a, **k):
            raise OSError(err, "x")
        return open_connection

    monkeypatch.setattr(asyncio, "open_connection", raising(errno.ENETUNREACH))
    assert await smoke.address_answers("http://127.0.0.1:9/") is False
    monkeypatch.setattr(asyncio, "open_connection", raising(errno.EACCES))
    assert await smoke.address_answers("http://127.0.0.1:9/") is None

    async def no_name(*a, **k):
        raise OSError("name does not resolve")

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", no_name)
    assert await smoke.address_answers("http://nowhere.invalid:9/") is None


# ═══ round eight ═════════════════════════════════════════════════════════════════════════════════

async def test_engine_a_stop_as_the_last_task_is_written_down_still_takes_the_census(db, tmp_path, monkeypatch):
    import glyph.agent.engine as engine_module
    stats = {}
    real_record = engine_module.record_leaf_result

    def record(*a, **k):
        stats["engine"].request_stop("s1")
        return real_record(*a, **k)

    monkeypatch.setattr(engine_module, "record_leaf_result", record)
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="a", title="Terrain channel", acceptance="Creates `src/terrain.js`.")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert store.get_plan_record("s1")["census"]["ok"] is False
    assert (await db.get_session("s1"))["status"] == "blocked"
    assert "Plan finished without its deliverable" in [n["title"] for n in await db.list_notifications()]


async def test_engine_a_stop_as_a_finished_plan_is_written_down_leaves_it_done(db, tmp_path, monkeypatch):
    import glyph.agent.engine as engine_module
    stats = {}
    real_record = engine_module.record_leaf_result

    def record(*a, **k):
        stats["engine"].request_stop("s1")
        return real_record(*a, **k)

    monkeypatch.setattr(engine_module, "record_leaf_result", record)
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="a", title="Terrain channel", acceptance="It works.")],
        acts={"Terrain channel": lambda work: (work / "terrain.js").write_text("// the work\n")},
        judge=lambda nid, acc: (True, "GODKENDT"))
    assert (await db.get_session("s1"))["status"] == "done"


async def test_engine_a_milestone_is_handed_over_once_per_budget(db, tmp_path, monkeypatch):
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, runs=2, stats={},
        between=lambda store, work: None,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"],
                        fix_rounds=MILESTONE_FIX_ROUNDS),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=_always_no_for_milestones)
    assert asked.count("m") == 2                               # judged again on the second run
    assert _milestone_notes(await db.list_notifications()).__len__() == 1
    assert store.get_node("s1", "m").handed_over


async def test_run_plan_after_stopping_a_round_that_waits_for_the_git_lock_runs(db):
    from glyph.agent.engine import WorkItem
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: None,
                    store_factory=lambda pid: None, broadcast=lambda d: None,
                    reflect_enabled=lambda: False, verify_enabled=lambda: True, approvals=None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    held = WorkItem("s1", "p1", "Execute the plan.", run_mode="execute_plan", queued_seq=engine._next_work_seq())
    engine._running = {"p1": held}
    engine.request_stop("s1")
    await engine.drop_pending_plan("s1")
    assert await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan") is True
    await engine._run(held)                                    # the held round now gets the lock
    assert (await db.get_session("s1"))["status"] == "queued"  # the new press speaks for itself


async def test_rewriting_a_milestone_s_checks_hands_them_to_its_pending_fix_task(db, tmp_path):
    from glyph.builtin.tools import TaskWriteTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = BlueprintStore(str(tmp_path / "p"))
    old = [{"type": "command", "cmd": "sh old.sh", "name": "sh old.sh"}]
    new = [{"type": "command", "cmd": "sh new.sh", "name": "sh new.sh"}]
    store.write_node("s1", TaskNode(id="m", title="Milestone", checks=old, children=["a", "m-fix-1"]))
    store.write_node("s1", TaskNode(id="a", title="A", parent="m", status="done"))
    store.write_node("s1", TaskNode(id="m-fix-1", title="Make it hold", parent="m", checks=old, fix_for="m"))
    tool = TaskWriteTool()
    tool.db, tool.session_id, tool.fallback_dir = db, "s1", str(tmp_path / "p")
    await tool.run(tool.args_model(id="m", title="Milestone", checks=new))
    assert store.get_node("s1", "m-fix-1").checks == new
    assert store.get_node("s1", "m").unjudged == "its promise was rewritten and has not been judged"


async def test_a_plan_started_from_the_conversation_gives_milestones_their_rounds_back(db, tmp_path):
    from glyph.agent.llm import ToolCall
    from glyph.builtin.tools import TaskWriteTool
    from glyph.tools.base import ToolRegistry

    class _Planner:
        model = "m"
        calls = 0

        async def complete(self, messages, tools, **kw):
            _Planner.calls += 1
            if _Planner.calls == 1:
                return AssistantTurn(content="", tool_calls=[ToolCall("w1", "task_write", json.dumps(
                    {"id": "b", "title": "Build the sky", "parent": "m"}))])
            return AssistantTurn(content="Planned.", tool_calls=[])

        def use_profile(self, name):
            pass

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s1", TaskNode(id="m", title="Milestone", acceptance="It rises.", children=["a"],
                                    fix_rounds=MILESTONE_FIX_ROUNDS, handed_over="2026-01-01 00:00:00 +0000"))
    store.write_node("s1", TaskNode(id="a", title="A", parent="m", status="done"))
    engine = Engine(db=db, llm_factory=lambda model=None: _Planner(),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([TaskWriteTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: False)
    engine.approve_plan_start("s1")
    await engine.enqueue("s1", "p1", "add a sky")          # not started: only its tail is under test
    item = engine._pending.pop(0)
    await engine._run(item)
    m = store.get_node("s1", "m")
    assert (m.fix_rounds, m.handed_over) == (0, "")


async def test_engine_a_card_is_withdrawn_when_its_task_gets_there_in_a_later_round(db, tmp_path, monkeypatch):
    from glyph.agent.approval import ApprovalManager
    approvals = ApprovalManager()
    b_calls = {"n": 0}

    def judge(nid, acc):
        if acc.startswith("THIS IS A MILESTONE"):
            return (nid != "m1"), ("GODKENDT" if nid != "m1" else "AFVIST")
        if nid == "b":
            b_calls["n"] += 1
            return (b_calls["n"] > 3), ("GODKENDT" if b_calls["n"] > 3 else "AFVIST")
        return True, "GODKENDT"

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats={}, approvals=approvals,
        nodes=[TaskNode(id="root", title="Root", children=["m1", "b"]),
               TaskNode(id="m1", title="Milestone 1", acceptance="It rises.", children=["a"], parent="root"),
               TaskNode(id="a", title="Task a", parent="m1"),
               TaskNode(id="b", title="Task b", parent="root")],
        acts={}, judge=judge)
    assert store.get_node("s1", "b").status == "done"
    assert [p for p in approvals.pending() if p.get("task_id") == "b"] == []


class _Crash(BaseException):
    pass


async def test_a_milestone_being_judged_when_the_process_goes_away_reads_not_judged():
    async def verifier(task, acceptance, node_id, reported):
        raise _Crash()

    tree = Tree([_Node("m", acceptance="It rises.", children=["a"]), _Node("a", parent="m")])
    with pytest.raises(_Crash):
        await _sweep(tree, verifier=verifier, should_stop=lambda: False)
    assert tree.get("m").unjudged == "the run ended before it was judged"


async def test_a_stop_rewords_a_milestone_marked_while_it_was_being_judged():
    tree = Tree([_Node("m", acceptance="It rises.", children=["a"]), _Node("a", parent="m")])
    m = tree.get("m")
    m.unjudged = "the run ended before it was judged"
    tree.write(m)
    await _sweep(tree, verifier=_says("GODKENDT"), should_stop=lambda: "stopped")
    assert tree.get("m").unjudged == "the run was stopped before it was judged"


async def test_declared_checks_that_cannot_run_are_tried_once_per_state_of_the_work():
    ran, calls = [], []

    def checks(declared):
        ran.append(1)
        return {"ran": 0, "results": []}

    tree = Tree([_Node("m", checks=[{"cmd": "grep -q x file"}], children=["a"]), _Node("a", parent="m")])
    await _sweep(tree, checks=checks, verifier=_says("GODKENDT", calls=calls), should_stop=lambda: False)
    await _sweep(tree, checks=checks, verifier=_says("GODKENDT", calls=calls), should_stop=lambda: False)
    assert len(ran) == 1 and len(calls) == 1
    assert unverified_container(_Node("x", checks=[{"cmd": "c"}], children=["y"],
                                      results=[_own(type="checks", name="declared checks could not run", passed=None)]))


async def test_engine_a_milestone_that_used_its_rounds_is_handed_over_even_if_the_next_round_never_runs(db, tmp_path, monkeypatch):
    """m1 has used its rounds; m2 still has some, so the plan carries on. When that next round is taken
    out of the queue (a Stop between rounds), no tail runs again: a hand-over held back "until the plan
    stops" was never delivered."""
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats={}, max_enqueues=0,
        nodes=[TaskNode(id="root", title="Root", children=["m1", "m2"]),
               TaskNode(id="m1", title="Milestone 1", acceptance="It rises.", children=["a"], parent="root",
                        fix_rounds=MILESTONE_FIX_ROUNDS),
               TaskNode(id="a", title="Task a", parent="m1"),
               TaskNode(id="m2", title="Milestone 2", acceptance="It shines.", children=["b"], parent="root"),
               TaskNode(id="b", title="Task b", parent="m2")],
        acts={}, judge=_always_no_for_milestones)
    held = _milestone_notes(await db.list_notifications())
    assert len(held) == 1 and "Milestone 1" in held[0]["body"]


# ═══ round nine ══════════════════════════════════════════════════════════════════════════════════

async def test_rewriting_a_milestone_with_the_same_promise_keeps_its_no(db, tmp_path):
    from glyph.builtin.tools import TaskWriteTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = BlueprintStore(str(tmp_path / "p"))
    no = [{"type": "verdict", "name": "milestone verdict", "container": True, "passed": False, "output": "AFVIST"}]
    store.write_node("s1", TaskNode(id="m", title="Milestone", acceptance="It rises.", children=["a"],
                                    status="in_progress", check_results=no, fix_rounds=MILESTONE_FIX_ROUNDS))
    store.write_node("s1", TaskNode(id="a", title="A", parent="m", status="done"))
    tool = TaskWriteTool()
    tool.db, tool.session_id, tool.fallback_dir = db, "s1", str(tmp_path / "p")
    await tool.run(tool.args_model(id="m", title="Milestone: the terrain rises", acceptance="It rises.",
                                   body="Clarified."))
    m = store.get_node("s1", "m")
    assert m.title == "Milestone: the terrain rises" and m.check_results == no


async def test_a_checks_only_milestone_that_holds_is_no_longer_with_the_person():
    m = _Node("m", checks=[{"type": "command", "cmd": "npm test"}], children=["a"])
    m.handed_over = "2026-01-01 00:00:00 +0000"
    tree = Tree([m, _Node("a", parent="m")])
    await _sweep(tree, checks=lambda d: {"ran": 1, "results": [
        {"type": "command", "name": "npm test", "command": "npm test", "passed": True, "output": ""}]},
        verifier=_says("GODKENDT"), should_stop=lambda: False)
    assert tree.get("m").handed_over == ""


async def test_engine_a_pause_after_a_fix_task_blocked_in_its_last_round_still_hands_the_milestone_over(db, tmp_path, monkeypatch):
    stats = {}

    def prepare(work):
        _unowned_repo(work)
        (work / "gate.sh").write_text("exit 1\n")
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "gate")

    def pause(work):
        stats["engine"]._pause_after_task.add("s1")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare, stats=stats,
        nodes=[TaskNode(id="m", title="Milestone", children=["a"], fix_rounds=MILESTONE_FIX_ROUNDS - 1,
                        checks=[{"type": "command", "cmd": "sh gate.sh", "name": "sh gate.sh"}]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={"Make 'Milestone' hold": pause}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert (await db.get_session("s1"))["status"] == "paused"
    assert len(_milestone_notes(await db.list_notifications())) == 1
    assert store.get_node("s1", "m").handed_over


async def test_engine_a_card_is_withdrawn_when_its_task_finishes_as_a_container(db, tmp_path, monkeypatch):
    from glyph.agent.approval import ApprovalManager
    approvals = ApprovalManager()
    rounds = {"b": 0}

    def judge(nid, acc):
        if acc.startswith("THIS IS A MILESTONE"):
            return (nid != "m1"), ("GODKENDT" if nid != "m1" else "AFVIST")
        if nid == "b":
            return False, "AFVIST"
        return True, "GODKENDT"

    def b_act(work):
        rounds["b"] += 1
        if rounds["b"] > 3:                                  # the next plan round: it splits
            s = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p")))
            if s.get_node("s1", "b-1") is None:
                s.decompose("s1", "b", [TaskNode(id="b-1", title="Piece of b")])

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats={}, approvals=approvals, max_enqueues=1,
        nodes=[TaskNode(id="root", title="Root", children=["m1", "b"]),
               TaskNode(id="m1", title="Milestone 1", acceptance="It rises.", children=["a"], parent="root"),
               TaskNode(id="a", title="Task a", parent="m1"),
               TaskNode(id="b", title="Task b", parent="root")],
        acts={"Piece of b": lambda work: None, "Task b": b_act}, judge=judge)
    assert store.get_node("s1", "b").status == "done"
    assert [p for p in approvals.pending() if p.get("task_id") == "b"] == []


def test_an_answered_card_is_gone_after_a_refresh(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from glyph import config, server
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        bp = BlueprintStore(resolve_blueprint_base("", server.project_dir(pid), sid))
        bp.write_node(sid, TaskNode(id="b", title="Task b", status="blocked"))
        server.engine._blocked_cards["card1"] = (sid, "b")
        server.approvals.note_prompt({"type": "blocked_task", "id": "card1", "task_id": "b", "session_id": sid})
        assert client.post("/api/blocked-tasks/card1", json={"action": "retry"}).json()["ok"] is True
        assert [p for p in server.approvals.pending() if p.get("id") == "card1"] == []


class _Crash2(BaseException):
    pass


async def test_a_milestone_whose_failing_check_passes_is_marked_while_its_judge_works():
    async def verifier(task, acceptance, node_id, reported):
        raise _Crash2()

    m = _Node("m", acceptance="It rises.", checks=[{"type": "command", "cmd": "sh gate.sh"}], children=["a"],
              results=[_own(type="command", name="sh gate.sh", command="sh gate.sh", passed=False, output="")])
    tree = Tree([m, _Node("a", parent="m")])
    with pytest.raises(_Crash2):
        await _sweep(tree, checks=lambda d: {"ran": 1, "results": [
            {"type": "command", "name": "sh gate.sh", "command": "sh gate.sh", "passed": True, "output": ""}]},
            verifier=verifier, should_stop=lambda: False)
    assert tree.get("m").unjudged == "the run ended before it was judged"


# ═══ round ten ═══════════════════════════════════════════════════════════════════════════════════

_GATE = [{"type": "command", "cmd": "sh gate.sh", "name": "sh gate.sh"}]


def _gate_fails(work):
    _unowned_repo(work)
    (work / "gate.sh").write_text("exit 1\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "gate")


def _the_coordinator(monkeypatch, halt_when, on_asked=None):
    """The real Coordinator, RUN STATE and tools decide what it is shown; only the model's turn is
    scripted: it stops the plan when `halt_when(task_title, outcome)` says so."""
    import re
    from glyph.agent import coordinator as co
    from glyph.agent import events as ev

    def _scripted(**_kw):
        async def _turn(task, registry, emit, history):
            m = re.search(r'^Task \S+ "(.*)" — (\w+)\.$', task, re.M)
            if m is None:
                return
            title, outcome = m.group(1), m.group(2)
            if on_asked is not None:
                on_asked(title, outcome)
            if halt_when(title, outcome):
                stop = registry.get("stop_plan")
                await stop.run(stop.args_model(reason="The same fix failed again; nothing here changes that."))
                emit(ev.AssistantMessageComplete(content="The same fix failed again; nothing here changes that."))
            else:
                emit(ev.AssistantMessageComplete(content="The work went through."))
        return _turn
    monkeypatch.setattr(co, "agent_turn", _scripted)


async def test_engine_a_lead_that_halts_on_the_last_round_fix_task_still_hands_the_milestone_over(
        db, tmp_path, monkeypatch):
    _the_coordinator(monkeypatch, lambda task, outcome: outcome == "blocked" and task.startswith("Make"))
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_gate_fails, stats={},
        nodes=[TaskNode(id="m", title="Milestone", children=["a"], fix_rounds=MILESTONE_FIX_ROUNDS - 1,
                        checks=_GATE),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert (await db.get_session("s1"))["status"] == "halted"
    assert len(_milestone_notes(await db.list_notifications())) == 1
    assert store.get_node("s1", "m").handed_over


async def test_engine_a_lead_that_halts_on_a_block_leaves_its_card(db, tmp_path, monkeypatch):
    from glyph.agent.approval import ApprovalManager
    approvals = ApprovalManager()
    _the_coordinator(monkeypatch, lambda task, outcome: outcome == "blocked")
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats={}, approvals=approvals,
        nodes=[TaskNode(id="b", title="Task b")],
        acts={}, judge=lambda nid, acc: (False, "AFVIST — the file is missing."))
    assert (await db.get_session("s1"))["status"] == "halted"
    assert [p["task_id"] for p in approvals.pending()] == ["b"]


async def test_engine_a_milestone_is_owed_its_judgement_from_the_moment_it_rolls_up(db, tmp_path, monkeypatch):
    # The lead's note on the last task comes after the milestone rolled up to done and before the
    # sweep: a process that died there left a Done nobody gave.
    seen = {}

    def on_asked(task, outcome):
        if outcome == "done" and task == "Terrain channel":
            s = BlueprintStore(resolve_blueprint_base(str(tmp_path / "work"), str(tmp_path / "p")))
            m = s.get_node("s1", "m")
            seen["m"] = (m.status, m.unjudged)

    _the_coordinator(monkeypatch, lambda task, outcome: False, on_asked)
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats={},
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m")],
        acts={"Terrain channel": lambda work: (work / "terrain.js").write_text("// x\n")},
        judge=lambda nid, acc: (True, "GODKENDT"))
    assert seen["m"] == ("done", "the run ended before it was judged")
    assert store.get_node("s1", "m").unjudged == ""                # judged, and the mark is gone


async def test_engine_a_milestone_over_one_that_does_not_hold_is_not_left_saying_the_run_ended(
        db, tmp_path, monkeypatch):
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_gate_fails, stats={},
        nodes=[TaskNode(id="r", title="Outer", acceptance="The world is playable.", children=["i"]),
               TaskNode(id="i", title="Inner", parent="r", children=["a"], checks=_GATE,
                        fix_rounds=MILESTONE_FIX_ROUNDS),
               TaskNode(id="a", title="Terrain channel", parent="i")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert store.get_node("s1", "i").handed_over
    assert store.get_node("s1", "r").unjudged == "it is judged once the milestones under it hold"


async def test_a_stop_does_not_mark_a_milestone_over_one_that_does_not_hold():
    outer = _Node("r", acceptance="The world is playable.", children=["i"])
    inner = _Node("i", parent="r", checks=[{"type": "command", "cmd": "sh gate.sh"}], children=["a"])
    tree = Tree([outer, inner, _Node("a", parent="i")])
    asks = {"n": 0}

    def should_stop():
        asks["n"] += 1
        return "stopped" if asks["n"] > 2 else ""       # after the inner milestone was judged

    out = await _sweep(tree, checks=lambda d: {"ran": 1, "results": [
        {"type": "command", "name": "sh gate.sh", "command": "sh gate.sh", "passed": False, "output": ""}]},
        verifier=_says("GODKENDT"), should_stop=should_stop)
    assert out["stopped"] is True
    assert tree.get("r").unjudged == "it is judged once the milestones under it hold"
    assert [f["id"] for f in out["failures"]] == ["i"]


async def test_with_verification_off_a_mark_waiting_for_a_judgement_does_not_hold_the_plan_open():
    m = _Node("m", acceptance="The terrain rises.", children=["a"])
    m.unjudged = "the run ended before it was judged"
    tree = Tree([m, _Node("a", parent="m")])
    await _sweep(tree, verifier=None, unjudged=[])
    assert tree.get("m").unjudged == ""


def _server_with_tree(monkeypatch, tmp_path, nodes):
    from glyph import config, server
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    return server


def _cards_in(server, sid):
    return sorted(p["id"] for p in server.approvals.pending(sid) if p.get("type") == "blocked_task")


def test_i_fixed_it_on_a_task_under_a_milestone_leaves_the_milestone_to_be_judged(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from glyph.agent.milestones import MARKED_DONE_BY_HAND
    server = _server_with_tree(monkeypatch, tmp_path, [])
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        bp = BlueprintStore(resolve_blueprint_base("", server.project_dir(pid), sid))
        bp.write_node(sid, TaskNode(id="m", title="Milestone", acceptance="The terrain rises.",
                                    children=["a"], status="todo"))
        bp.write_node(sid, TaskNode(id="a", title="Task a", parent="m", status="blocked"))
        server.engine._blocked_cards["card1"] = (sid, "a")
        server.approvals.note_prompt({"type": "blocked_task", "id": "card1", "task_id": "a", "session_id": sid})
        assert client.post("/api/blocked-tasks/card1", json={"action": "fix"}).json()["ok"] is True
        m = next(n for n in client.get(f"/api/sessions/{sid}/blueprint").json()["nodes"] if n["id"] == "m")
        assert m["status"] == "done" and m["unjudged"] == MARKED_DONE_BY_HAND


def test_answering_a_piece_withdraws_the_card_of_the_task_it_finished(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    server = _server_with_tree(monkeypatch, tmp_path, [])
    with TestClient(server.app) as client:
        sent = []
        monkeypatch.setattr(server.engine, "broadcast", lambda d: sent.append(d))
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        bp = BlueprintStore(resolve_blueprint_base("", server.project_dir(pid), sid))
        bp.write_node(sid, TaskNode(id="root", title="Root", children=["x"], status="todo"))
        bp.write_node(sid, TaskNode(id="x", title="Task x", parent="root", children=["x-1"], status="blocked"))
        bp.write_node(sid, TaskNode(id="x-1", title="Piece of x", parent="x", status="blocked"))
        for bid, nid in (("cardX", "x"), ("cardP", "x-1")):
            server.engine._blocked_cards[bid] = (sid, nid)
            server.approvals.note_prompt({"type": "blocked_task", "id": bid, "task_id": nid, "session_id": sid})
        assert client.post("/api/blocked-tasks/cardP", json={"action": "fix"}).json()["ok"] is True
        assert bp.get_node(sid, "x").status == "done"
        assert _cards_in(server, sid) == [] and "cardX" not in server.engine._blocked_cards
        # every other open screen is told, not only this one
        withdrawn = {d["id"] for d in sent if d.get("type") == "blocked_task_resolved"}
        assert withdrawn == {"cardX", "cardP"}
        # and the task that finished cannot be reopened through a card
        server.engine._blocked_cards["cardX"] = (sid, "x")
        res = client.post("/api/blocked-tasks/cardX", json={"action": "retry"}).json()
        assert res["ok"] is False and bp.get_node(sid, "x").status == "done"
        assert "cardX" not in server.engine._blocked_cards


def test_reset_withdraws_the_task_card(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    server = _server_with_tree(monkeypatch, tmp_path, [])
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        bp = BlueprintStore(resolve_blueprint_base("", server.project_dir(pid), sid))
        bp.write_node(sid, TaskNode(id="b", title="Task b", status="blocked"))
        server.engine._blocked_cards["card1"] = (sid, "b")
        server.approvals.note_prompt({"type": "blocked_task", "id": "card1", "task_id": "b", "session_id": sid})
        assert client.post(f"/api/sessions/{sid}/tasks/b/reset").json()["ok"] is True
        assert _cards_in(server, sid) == []
        assert client.get(f"/api/sessions/{sid}/pending").json()["pending"] == []


def test_a_refresh_shows_a_card_only_while_its_task_is_blocked(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    server = _server_with_tree(monkeypatch, tmp_path, [])
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        bp = BlueprintStore(resolve_blueprint_base("", server.project_dir(pid), sid))
        bp.write_node(sid, TaskNode(id="b", title="Task b", status="blocked"))
        bp.write_node(sid, TaskNode(id="c", title="Task c", status="done"))
        for bid, nid in (("cardB", "b"), ("cardC", "c")):
            server.approvals.note_prompt({"type": "blocked_task", "id": bid, "task_id": nid, "session_id": sid})
        shown = [p["id"] for p in client.get(f"/api/sessions/{sid}/pending").json()["pending"]]
        assert shown == ["cardB"]


def test_a_stop_keeps_the_decision_cards_nothing_waits_on():
    import asyncio
    from glyph.agent.approval import ApprovalManager
    approvals = ApprovalManager()
    approvals.note_prompt({"type": "blocked_task", "id": "card1", "task_id": "b", "session_id": "s1"})
    approvals.note_prompt({"type": "approval_requested", "id": "ap1", "session_id": "s1"})
    loop = asyncio.new_event_loop()
    try:
        fut = loop.create_future()
        approvals._pending["ap1"] = fut
        approvals.deny_session("s1")
        assert fut.result() is False
    finally:
        loop.close()
    assert [p["id"] for p in approvals.pending("s1")] == ["card1"]


async def test_engine_a_task_taken_back_into_line_is_not_waiting_for_a_decision(db, tmp_path, monkeypatch):
    from glyph.agent.approval import ApprovalManager
    approvals = ApprovalManager()
    stats, first = {}, {}

    def between(store, work):
        first["cards"] = [p["id"] for p in approvals.pending()]
        a = store.get_node("s1", "a")
        a.status = "todo"                                   # a person pressed Reset on it
        store.write_node("s1", a)

    def a_act(work):
        if "cards" in first:                                # the second run: Stop while a works
            stats["engine"].request_stop("s1")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats, approvals=approvals, runs=2,
        between=between,
        nodes=[TaskNode(id="root", title="Root", children=["a", "b"]),
               TaskNode(id="a", title="Task a", parent="root"),
               TaskNode(id="b", title="Task b", parent="root")],
        acts={"Task a": a_act}, judge=lambda nid, acc: (nid != "b", "GODKENDT" if nid != "b" else "AFVIST"))
    assert len(first["cards"]) == 1
    assert store.get_node("s1", "b").status == "todo"
    assert approvals.pending() == []                        # b is back in line, not a question


async def test_engine_a_stop_leaves_the_card_of_a_task_that_is_still_blocked(db, tmp_path, monkeypatch):
    from glyph.agent.approval import ApprovalManager
    approvals = ApprovalManager()
    stats = {}
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats, approvals=approvals,
        nodes=[TaskNode(id="root", title="Root", children=["b", "c"]),
               TaskNode(id="b", title="Task b", parent="root"),
               TaskNode(id="c", title="Task c", parent="root")],
        acts={"Task c": lambda work: stats["engine"].request_stop("s1")},
        judge=lambda nid, acc: (nid != "b", "GODKENDT" if nid != "b" else "AFVIST"))
    assert store.get_node("s1", "b").status == "blocked"
    assert [p["task_id"] for p in approvals.pending()] == ["b"]


def test_a_roll_up_over_a_milestone_that_does_not_hold_says_what_it_waits_for():
    from glyph.agent.milestones import mark_owed
    outer = _Node("r", acceptance="The world is playable.", children=["i"])
    inner = _Node("i", parent="r", acceptance="The terrain rises.", children=["a"],
                  results=[_own(type="verdict", name="milestone verdict", passed=False, output="AFVIST")])
    tree = Tree([outer, inner, _Node("a", parent="i")])
    assert mark_owed(tree.list_nodes, tree.get, tree.write, force=["i", "r"]) == ["r"]
    assert tree.get("r").unjudged == "it is judged once the milestones under it hold"
    assert tree.get("i").unjudged == ""                 # it says it does not hold, which is newer


async def test_engine_a_broken_down_task_whose_pieces_finish_takes_its_card_with_it(db, tmp_path, monkeypatch):
    # Break down leaves the task blocked with pieces under it; Run plan never puts a container back
    # in line, so it goes from blocked straight to done when its last piece does.
    from glyph.agent.approval import ApprovalManager
    approvals = ApprovalManager()
    approvals.note_prompt({"type": "blocked_task", "id": "cardX", "task_id": "x", "session_id": "s1"})
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats={}, approvals=approvals,
        nodes=[TaskNode(id="root", title="Root", children=["x"]),
               TaskNode(id="x", title="Task x", parent="root", children=["x-1"], status="blocked"),
               TaskNode(id="x-1", title="Piece of x", parent="x")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert store.get_node("s1", "x").status == "done"
    assert approvals.pending() == []


def _judged_yes(store, sid="s1"):
    """Write a YES on every done container, about the tree exactly as it is — what a sweep leaves."""
    from glyph.agent.milestones import _basis
    basis = _basis(store.list_nodes(sid))
    for n in store.list_nodes(sid):
        if n.children and n.status == "done":
            n.check_results = [{"type": "verdict", "name": "milestone verdict", "container": True,
                                "passed": True, "output": "GODKENDT", "basis": basis}]
            store.write_node(sid, n)


def _hand_fix(monkeypatch, tmp_path, nodes, fix_id, *, status="blocked"):
    """A person answering a card with 'I'll fix it myself', through the real server."""
    from fastapi.testclient import TestClient
    from glyph import config, server
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        bp = BlueprintStore(resolve_blueprint_base("", server.project_dir(pid), sid))
        for n in nodes:
            bp.write_node(sid, n)
        _judged_yes(bp, sid)
        fresh = bp.get_node(sid, fix_id)
        fresh.status = status
        bp.write_node(sid, fresh)
        server.engine._blocked_cards["card1"] = (sid, fix_id)
        server.approvals.note_prompt({"type": "blocked_task", "id": "card1", "task_id": fix_id,
                                      "session_id": sid})
        res = client.post("/api/blocked-tasks/card1", json={"action": "fix"}).json()
        assert res["ok"] is True, res
        return bp, sid


def test_a_milestone_judged_before_the_work_changed_is_judged_again(monkeypatch, tmp_path):
    # m holds, x elsewhere is blocked. A person fixes x by hand: m's YES was about the plan before
    # that, so it is owed a judgement — not Done ✓ with no Run plan on offer.
    bp, sid = _hand_fix(monkeypatch, tmp_path, [
        TaskNode(id="root", title="Root", children=["m", "x"], status="todo"),
        TaskNode(id="m", title="Milestone", parent="root", acceptance="The terrain rises.",
                 children=["a"], status="done"),
        TaskNode(id="a", title="Task a", parent="m", status="done"),
        TaskNode(id="x", title="Task x", parent="root"),
    ], "x")
    assert bp.get_node(sid, "m").unjudged.startswith("a task under it was marked done by hand")


def test_a_milestone_already_done_when_a_task_under_it_is_fixed_by_hand_is_judged_again(monkeypatch, tmp_path):
    # b was reset after m had rolled up, so nothing rolls up now and the record reads exactly as it
    # was judged — and a person's fix is still work nobody judged.
    bp, sid = _hand_fix(monkeypatch, tmp_path, [
        TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a", "b"],
                 status="done"),
        TaskNode(id="a", title="Task a", parent="m", status="done"),
        TaskNode(id="b", title="Task b", parent="m", status="done"),
    ], "b")
    assert bp.get_node(sid, "m").unjudged.startswith("a task under it was marked done by hand")
    assert bp.get_node(sid, "m").status == "done"


async def test_a_milestone_marked_by_hand_is_judged_even_when_nothing_else_changed():
    from glyph.agent.milestones import MARKED_DONE_BY_HAND, _basis
    m = _Node("m", acceptance="The terrain rises.", children=["a"])
    tree = Tree([m, _Node("a", parent="m")])
    basis = _basis(tree.list_nodes())
    m.check_results = [_own(type="verdict", name="milestone verdict", passed=True, output="GODKENDT",
                            basis=basis)]
    m.unjudged = MARKED_DONE_BY_HAND
    tree.write(m)
    calls = []
    await _sweep(tree, verifier=_says("GODKENDT", calls=calls), should_stop=lambda: False)
    assert [c[0] for c in calls] == ["m"]               # asked again, not cleared unasked
    assert tree.get("m").unjudged == ""


async def test_a_stop_replaces_the_mark_a_roll_up_left_with_what_it_is_waiting_for():
    outer = _Node("r", acceptance="The world is playable.", children=["i"])
    outer.unjudged = "the run ended before it was judged"          # left when it rolled up
    inner = _Node("i", parent="r", checks=[{"type": "command", "cmd": "sh gate.sh"}], children=["a"])
    tree = Tree([outer, inner, _Node("a", parent="i")])
    asks = {"n": 0}

    def should_stop():
        asks["n"] += 1
        return "stopped" if asks["n"] > 2 else ""

    out = await _sweep(tree, checks=lambda d: {"ran": 1, "results": [
        {"type": "command", "name": "sh gate.sh", "command": "sh gate.sh", "passed": False, "output": ""}]},
        verifier=_says("GODKENDT"), should_stop=should_stop)
    assert out["stopped"] is True
    assert tree.get("r").unjudged == "it is judged once the milestones under it hold"


async def test_dropping_the_promise_of_a_milestone_that_does_not_hold_does_not_make_the_one_above_it_done(
        db, tmp_path):
    from glyph.builtin.tools import TaskWriteTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s1", TaskNode(id="r", title="Outer", acceptance="The world is playable.",
                                    children=["i"], status="done"))
    store.write_node("s1", TaskNode(id="i", title="Inner", parent="r", acceptance="The terrain rises.",
                                    children=["a"], status="done",
                                    check_results=[{"type": "verdict", "name": "milestone verdict",
                                                    "container": True, "passed": False, "output": "AFVIST"}]))
    store.write_node("s1", TaskNode(id="a", title="Task a", parent="i", status="done"))
    tree = Tree(store.list_nodes("s1"))
    await _sweep(tree, verifier=_says("AFVIST", "GODKENDT"), should_stop=lambda: False)
    for n in tree.list_nodes():
        store.write_node("s1", n)
    assert store.get_node("s1", "r").unjudged == "it is judged once the milestones under it hold"
    # "i" is reopened (as it would be before someone revises a milestone that did not hold) so the
    # rewrite below is legitimate — done nodes are never rewritten, and "r" is never touched.
    i_node = store.get_node("s1", "i")
    i_node.status = "in_progress"
    store.write_node("s1", i_node)
    tool = TaskWriteTool()
    tool.db, tool.session_id, tool.fallback_dir = db, "s1", str(tmp_path / "p")
    result = await tool.run(tool.args_model(id="i", title="Inner", acceptance=""))    # the gate is dropped
    assert result["ok"] is True  # dropping the promise succeeds
    i = store.get_node("s1", "i")
    assert i.acceptance == ""    # gate was dropped
    r_after = store.get_node("s1", "r")
    # Ancestor "r" is untouched by the write: task_write was never called on it, and it still
    # carries the exact same judgement it was owed before the write.
    assert r_after.unjudged == "it is judged once the milestones under it hold"


def test_break_down_on_a_card_really_breaks_the_task_down(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from glyph import config, server
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        bp = BlueprintStore(resolve_blueprint_base("", server.project_dir(pid), sid))
        bp.write_node(sid, TaskNode(id="b", title="Task b", status="blocked"))

        async def _split(store, slug, node, **kw):
            store.decompose(slug, node.id, [TaskNode(id="b-1", title="Piece one"),
                                            TaskNode(id="b-2", title="Piece two")])
        monkeypatch.setattr(server.engine, "_architect_decompose", _split)
        server.engine._blocked_cards["card1"] = (sid, "b")
        server.approvals.note_prompt({"type": "blocked_task", "id": "card1", "task_id": "b", "session_id": sid})
        res = client.post("/api/blocked-tasks/card1", json={"action": "decompose"}).json()
        assert res["ok"] is True
        assert bp.get_node(sid, "b").children == ["b-1", "b-2"]
        assert _cards_in(server, sid) == []

        # and when nothing comes of it, the question still stands
        bp.write_node(sid, TaskNode(id="c", title="Task c", status="blocked"))
        server.engine._blocked_cards["card2"] = (sid, "c")
        server.approvals.note_prompt({"type": "blocked_task", "id": "card2", "task_id": "c", "session_id": sid})
        monkeypatch.setattr(server.engine, "_architect_decompose",
                            lambda store, slug, node, **kw: _nothing())
        res = client.post("/api/blocked-tasks/card2", json={"action": "decompose"}).json()
        assert res["ok"] is False and res["kept"] is True
        assert _cards_in(server, sid) == ["card2"] and bp.get_node(sid, "c").status == "blocked"


async def _nothing():
    return None


async def test_engine_a_task_that_starts_again_does_not_carry_an_older_attempts_verdict(
        db, tmp_path, monkeypatch):
    stats = {}
    passing = [{"type": "command", "name": "npm test", "command": "npm test", "passed": True, "output": ""}]
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats=stats,
        nodes=[TaskNode(id="t", title="Task t", check_results=list(passing))],
        acts={"Task t": lambda work: stats["engine"].request_stop("s1")},
        judge=lambda nid, acc: (True, "GODKENDT"))
    t = store.get_node("s1", "t")
    assert t.status == "todo" and t.check_results == []


def test_a_plan_finished_before_milestones_were_judged_still_reads_done(monkeypatch, tmp_path):
    # Nothing on such a milestone says anything: no verdict, no checks, no mark. Marking it would
    # turn every plan finished before this existed into "not judged", for ever.
    from fastapi.testclient import TestClient
    from glyph import config, server
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    with TestClient(server.app) as client:
        pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
        sid = client.post(f"/api/projects/{pid}/sessions", json={"title": "S"}).json()["id"]
        bp = BlueprintStore(resolve_blueprint_base("", server.project_dir(pid), sid))
        bp.write_node(sid, TaskNode(id="root", title="Root", children=["m", "x"], status="todo"))
        bp.write_node(sid, TaskNode(id="m", title="Milestone", parent="root", children=["a"],
                                    acceptance="The terrain rises.", status="done"))
        bp.write_node(sid, TaskNode(id="a", title="Task a", parent="m", status="done"))
        bp.write_node(sid, TaskNode(id="x", title="Task x", parent="root", status="blocked"))
        server.engine._blocked_cards["card1"] = (sid, "x")
        assert client.post("/api/blocked-tasks/card1", json={"action": "fix"}).json()["ok"] is True
        assert bp.get_node(sid, "m").unjudged == ""


async def test_a_pause_then_a_stop_over_a_milestone_that_does_not_hold_says_what_it_waits_for():
    outer = _Node("r", acceptance="The world is playable.", children=["i"])
    outer.unjudged = "the run was paused before it was judged"      # an earlier pause left this
    inner = _Node("i", parent="r", checks=[{"type": "command", "cmd": "sh gate.sh"}], children=["a"])
    tree = Tree([outer, inner, _Node("a", parent="i")])
    asks = {"n": 0}

    def should_stop():
        asks["n"] += 1
        return "stopped" if asks["n"] > 2 else ""

    await _sweep(tree, checks=lambda d: {"ran": 1, "results": [
        {"type": "command", "name": "sh gate.sh", "command": "sh gate.sh", "passed": False, "output": ""}]},
        verifier=_says("GODKENDT"), should_stop=should_stop)
    assert tree.get("r").unjudged == "it is judged once the milestones under it hold"


async def test_engine_a_milestone_is_owed_its_judgement_again_from_the_moment_a_task_is_redone(
        db, tmp_path, monkeypatch):
    # m holds, and a person puts b (under it) back in line. m stays done all through the run, so
    # nothing rolls up: what makes its YES old is b's new result, written when b finishes.
    seen = {}

    def on_asked(task, outcome):
        if outcome == "done" and task == "Task b":
            s = BlueprintStore(resolve_blueprint_base(str(tmp_path / "work"), str(tmp_path / "p")))
            seen["m"] = (s.get_node("s1", "m").status, s.get_node("s1", "m").unjudged)

    _the_coordinator(monkeypatch, lambda task, outcome: False, on_asked)

    def prepare(work):
        _unowned_repo(work)
        store = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p")))
        store.write_node("s1", TaskNode(id="m", title="Milestone", acceptance="The terrain rises.",
                                        children=["a", "b"], status="done"))
        store.write_node("s1", TaskNode(id="a", title="Task a", parent="m", status="done", result="a ran"))
        store.write_node("s1", TaskNode(id="b", title="Task b", parent="m", status="done", result="b ran"))
        _judged_yes(store)
        b = store.get_node("s1", "b")
        b.status = "todo"                                  # a person pressed Reset on it
        store.write_node("s1", b)

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare, stats={}, nodes=[],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert seen["m"] == ("done", "the run ended before it was judged")
    assert asked.count("m") == 1                           # and it really was judged again
    assert store.get_node("s1", "m").unjudged == ""


async def test_a_milestone_that_does_not_hold_keeps_saying_so_when_one_below_it_stops_holding():
    # Its own NO is about the milestone itself and is the newer fact. Marked "not judged" on top, it
    # dropped out of what the Plan tab reports as failing.
    outer = _Node("r", acceptance="The game plays.", children=["i"],
                  results=[_own(type="verdict", name="milestone verdict", passed=False, output="AFVIST")])
    inner = _Node("i", parent="r", acceptance="It rises.", children=["a"])
    tree = Tree([outer, inner, _Node("a", parent="i")])
    await _sweep(tree, verifier=_says("AFVIST"), should_stop=lambda: False)
    assert tree.get("r").unjudged == ""
    assert _does_not_hold_row(tree.get("r")) is True


def _does_not_hold_row(node) -> bool:
    return any(r.get("container") and r.get("passed") is False for r in (node.check_results or []))


async def test_engine_a_halt_that_finished_the_last_task_does_not_read_as_a_finished_plan(
        db, tmp_path, monkeypatch):
    # A halt at a split used to end the walk; now the task is settled first — and a rescue can close
    # the last one. Read as "complete", the run skipped the sweep and reported the plan done.
    from glyph import config

    class _Splitting(_Worker):
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None, **kw):
            await super().complete(messages, tools, on_token, on_reasoning, should_stop)
            return AssistantTurn(content=config.SPLIT_SENTINEL + " too big", tool_calls=[])

    import sys
    monkeypatch.setattr(sys.modules[__name__], "_Worker", _Splitting)   # this module, however imported
    _the_coordinator(monkeypatch, lambda task, outcome: outcome == "split")

    def prepare(work):
        _unowned_repo(work)
        (work / "gate.sh").write_text("exit 0\n")         # its acceptance passes: the rescue closes it
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "gate")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare, stats={},
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a"]),
               TaskNode(id="a", title="Terrain channel", parent="m",
                        checks=[{"type": "command", "cmd": "sh gate.sh", "name": "sh gate.sh"}])],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert store.get_node("s1", "a").status == "done"
    assert (await db.get_session("s1"))["status"] == "halted"
    m = store.get_node("s1", "m")
    assert m.status == "done" and m.unjudged                 # and the tree says nobody judged it


async def test_breaking_a_task_down_that_splits_into_nothing_is_not_an_ok(db, tmp_path, monkeypatch):
    from glyph.builtin.tools import DelegateTool
    from glyph.tools.base import ToolRegistry
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s1", TaskNode(id="b", title="Task b", status="blocked"))
    engine = Engine(db=db, llm_factory=lambda model=None: None,
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False, verify_enabled=lambda: True)

    async def _nothing_split(bp, slug, node, **kw):
        return None
    monkeypatch.setattr(engine, "_architect_decompose", _nothing_split)
    res = await engine.decompose_node("s1", "b")
    assert res["ok"] is False and "nothing was split out" in res["error"]
    assert store.get_node("s1", "b").status == "blocked"


# ═══ final review I1: a cancelled task is finished, never "done" ═════════════════════════════════

async def test_the_judge_reads_a_cancelled_task_as_cancelled_with_its_reason():
    calls = []
    a = _Node("a", title="Build it", parent="m", result="built")
    b = _Node("b", title="Port the old API", parent="m", status="cancelled")
    b.cancel_reason = "the old API is gone"
    c = _Node("c", title="Write docs", parent="m", status="cancelled")
    tree = Tree([_Node("m", acceptance="It works.", children=["a", "b", "c"]), a, b, c])
    await _sweep(tree, verifier=_says("GODKENDT", calls=calls))
    reported = calls[0][1]
    assert "✓ Build it — built" in reported
    assert "× Port the old API — cancelled: the old API is gone" in reported
    assert "× Write docs — cancelled (no reason recorded)" in reported
    assert "✓ Port the old API" not in reported and "✓ Write docs" not in reported


async def test_the_judges_claim_counts_the_cancelled_tasks(tmp_path):
    from glyph.agent.engine import Engine as _E
    store = BlueprintStore(str(tmp_path / "p"))
    store.write_node("s1", TaskNode(id="m", title="M", acceptance="It works.", children=["a", "b"]))
    store.write_node("s1", TaskNode(id="a", title="A", parent="m", status="done"))
    store.write_node("s1", TaskNode(id="b", title="B", parent="m", status="cancelled",
                                    cancel_reason="not needed"))
    said = []

    async def verifier_fn(history, **kw):
        said.append(history[0]["content"])
        return True, "APPROVED"

    judge = _E._milestone_verifier(None, verifier_fn, store, "s1")
    await judge("M", "It works.", "m", "✓ A\n× B — cancelled: not needed")
    assert said[0].startswith("Every task under this milestone is finished (1 done, 1 cancelled). "
                              "They reported:\n")
    assert "is done" not in said[0]
    store.write_node("s1", TaskNode(id="b", title="B", parent="m", status="done"))
    await judge("M", "It works.", "m", "✓ A\n✓ B")
    assert said[1].startswith("Every task under this milestone is done. They reported:\n")


async def test_engine_a_milestone_finished_by_a_cancel_is_not_said_to_be_done(db, tmp_path, monkeypatch):
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=_unowned_repo, stats={}, max_enqueues=0,
        nodes=[TaskNode(id="m", title="Milestone", acceptance="The terrain rises.", children=["a", "b"]),
               TaskNode(id="a", title="Terrain channel", parent="m"),
               TaskNode(id="b", title="Old renderer", parent="m", status="cancelled",
                        cancel_reason="replaced by the new renderer")],
        acts={}, judge=_always_no_for_milestones)
    fix = store.get_node("s1", "m-fix-1")
    assert fix is not None
    assert fix.body.startswith("Every task under this milestone is finished (1 done, 1 cancelled), "
                               "but its own promise does not hold.")
    notes = [m["content"] for m in await db.get_messages("s1") if m["role"] == "note"]
    assert any(n.startswith("⚠ Every task is finished (1 done, 1 cancelled), but 'Milestone' does "
                            "not hold yet") for n in notes), notes
    assert not any(n.startswith("⚠ Every task is done") for n in notes), notes


async def test_a_milestone_whose_tasks_were_all_cancelled_says_so_not_no_reason():
    # Residual R3: the reasons sit on its tasks; the milestone itself has none of its own.
    calls = []
    sub = _Node("sub", title="Old renderer", parent="m", status="cancelled", children=["s1"])
    s1 = _Node("s1", title="Port shaders", parent="sub", status="cancelled")
    s1.cancel_reason = "replaced"
    a = _Node("a", title="Build it", parent="m", result="built")
    tree = Tree([_Node("m", acceptance="It works.", children=["a", "sub"]), a, sub, s1])
    await _sweep(tree, verifier=_says("GODKENDT", calls=calls))
    reported = calls[0][1]
    assert "× Old renderer — all its tasks were cancelled" in reported
    assert "no reason recorded" not in reported
