"""Parallel C3, the final review's fix round: I1 (the verifier is told the work is committed), I2 (an
install a leaf ran in its worktree is run again in the checkout, or branch mode ends), I3 (the landing
is on record before the landing lock is released), and the guards no test held (mutants that
survived the review). Real git under tmp_path, real engine plan runs, a scripted model."""
import asyncio
import json
from pathlib import Path

from glyph import model_servers as _ms
from glyph.agent import accept_runner
from glyph.agent import worktrees as wtmod
from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from tests.backend.test_parallel_leaves import (_Leaves, _git, _plan_run, _repo, _server, _tree)


def _component(repo, cid):
    (repo / cid).mkdir(exist_ok=True)
    (repo / cid / ".keep").write_text("")
    m = repo / "docs" / "components" / "manifest.json"
    data = json.loads(m.read_text())
    data["components"].append({"id": cid, "name": cid.upper(), "paths": [cid]})
    m.write_text(json.dumps(data))


def _commit(repo, msg="more"):
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", msg, cwd=repo)


def _two_waves(repo, first, second):
    """root → g1 → `first`, root → g2 → `second`; each a list of (id, component, body). The leaves
    of a group may run together (`after=[]`); g2 waits for g1 (`after=["g1"]`)."""
    bp = BlueprintStore(str(repo / ".glyph"))
    bp.write_node("s1", TaskNode(id="root", title="Root", children=["g1", "g2"]))
    for gid, leaves, wait in (("g1", first, []), ("g2", second, ["g1"])):
        bp.write_node("s1", TaskNode(id=gid, title=gid.upper(), parent="root",
                                     children=[i for i, _, _ in leaves], after=wait))
        for nid, comp, body in leaves:
            bp.write_node("s1", TaskNode(id=nid, title=f"Task {nid}", parent=gid, body=body,
                                         components=[comp], acceptance="it is written", after=[]))
    return bp


def _branch_of(events):
    """node id → the branch its (first) sub-agent ran on, None for one in the checkout."""
    out = {}
    for e in events:
        if e.get("type") == "delegation_started" and e.get("node_id") and e["node_id"] not in out:
            out[e["node_id"]] = e.get("branch")
    return out


def _notices(events):
    return [e.get("message", "") for e in events if e.get("type") == "notice"]


def _check(monkeypatch, script: Path, body: str):
    script.write_text(body)
    cmd = f"sh {script}"
    monkeypatch.setattr(accept_runner, "detect_project_checks",
                        lambda wd: [{"type": "command", "cmd": cmd, "name": "project check"}])


# ── I1 ─────────────────────────────────────────────────────────────────────────────────────────


async def test_a_landed_leafs_verifier_is_told_the_work_is_committed(tmp_path):
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    bp = _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    # A verifier that follows the playbook: a clean `git diff` is no change — unless it is told
    # where the change is.
    llm = _Leaves(barrier=2, verdict=lambda system, first: (
        "The work is there.\nGODKENDT" if "THE WORK IS COMMITTED" in system
        else "git diff is empty: nothing was changed.\nAFVIST"))
    await _plan_run(llm, repo, verify_enabled=lambda: True)
    assert bp.get_node("s1", "a").status == "done", llm.verifier_prompts[:1]
    assert bp.get_node("s1", "b").status == "done"
    leaf_prompts = [p for p in llm.verifier_prompts if "THE WORK IS COMMITTED" in p]
    assert any(f"git diff {base}..HEAD" in p for p in leaf_prompts)   # a's range starts at base


# ── I2 ─────────────────────────────────────────────────────────────────────────────────────────


def _ignore_node_modules(repo):
    (repo / ".gitignore").write_text(".glyph/\nnode_modules/\n")
    _commit(repo, "ignore node_modules")


_INSTALL = "mkdir -p node_modules/zod && echo module > node_modules/zod/index.js"


async def test_an_install_the_leaf_ran_in_its_worktree_is_run_in_the_checkout_before_its_verdict(
        tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    _ignore_node_modules(repo)
    _check(monkeypatch, tmp_path / "check.sh",
           "if grep -q zod package.json 2>/dev/null; then test -f node_modules/zod/index.js; fi\n")
    bp = _tree(repo, [("a", "ui", 'DO: RUN ' + _INSTALL + '\nDO: WRITE package.json={"zod":"1"}'),
                      ("b", "api", "DO: WRITE api/y=Y")])
    llm = _Leaves(barrier=2)
    _, events, _ = await _plan_run(llm, repo)
    assert llm.peak == 2
    a = bp.get_node("s1", "a")
    assert a.status == "done", a.check_results
    assert (repo / "node_modules" / "zod" / "index.js").is_file()
    assert _git("status", "--porcelain", cwd=repo) == ""
    assert any(_INSTALL in n for n in _notices(events))


async def test_a_manifest_changed_with_no_install_seen_ends_branch_mode(tmp_path):
    repo = _repo(tmp_path / "repo")
    _component(repo, "db")
    _component(repo, "q")
    _commit(repo)
    bp = _two_waves(repo, [("a", "ui", 'DO: WRITE package.json={"zod":"1"}'),
                           ("b", "api", "DO: WRITE api/y=Y")],
                    [("c", "db", "DO: WRITE db/z=Z"), ("d", "q", "DO: WRITE q/w=W")])
    llm = _Leaves(barrier=2)
    _, events, _ = await _plan_run(llm, repo)
    branches = _branch_of(events)
    assert branches["a"] and branches["b"]                     # the first wave ran on branches
    assert branches["c"] is None and branches["d"] is None     # the rest one at a time
    assert any("package.json" in n and "one at a time" in n for n in _notices(events))
    status = _git("status", "--porcelain", cwd=repo)
    assert "db/" in status and "q/" in status                  # in the checkout, as a sequential run


# ── I3 ─────────────────────────────────────────────────────────────────────────────────────────


async def test_a_brief_made_after_a_slow_landing_names_what_the_worktree_holds(tmp_path, monkeypatch):
    """Width 2, four tasks that wait for nothing. `a` finishes at once and its landing is slow; `b`
    finishes while it lands and waits in line — no task starts while one is settled. `c` and `d`
    start once both have: `d`'s brief is made against a checkout that holds `a`, must say `a` is
    done, and name `c` as running."""
    repo = _repo(tmp_path / "repo")
    for cid in ("db", "q"):
        _component(repo, cid)
    _commit(repo)
    bp = BlueprintStore(str(repo / ".glyph"))
    bp.write_node("s1", TaskNode(id="root", title="Root", children=["p0", "a", "b", "c", "d"]))
    bp.write_node("s1", TaskNode(id="p0", title="Task p0", parent="root", status="done",
                                 result="set up"))
    for nid, comp, body in (("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y"),
                            ("c", "db", "DO: WRITE db/z=Z"), ("d", "q", "DO: WRITE q/w=W")):
        bp.write_node("s1", TaskNode(id=nid, title=f"Task {nid}", parent="root", body=body,
                                     components=[comp], acceptance="it is written", after=[]))

    real_land = wtmod._check_landing          # a copy's landing, under its lock (`land_all`)
    calls = {"n": 0}
    landing = asyncio.Event()

    async def slow_land(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            landing.set()
            await asyncio.sleep(3)                   # a's landing, holding the landing lock
        return await real_land(*a, **k)
    monkeypatch.setattr(wtmod, "_check_landing", slow_land)

    looked = asyncio.Event()
    seen: dict = {}

    async def on_wait(path):
        if path == "api/y":
            try:
                async with asyncio.timeout(15):
                    await landing.wait()             # b finishes while a is landing
            except TimeoutError:
                pass
        elif path == "db/z":
            try:
                async with asyncio.timeout(15):
                    await looked.wait()              # c runs until d has looked
            except TimeoutError:
                pass
        elif path == "q/w":
            import re
            wt = re.search(r"fresh git worktree at (\S+?), on the branch", llm.system[path]).group(1)
            seen["brief"] = llm.prompts[path]
            seen["ui/x"] = (Path(wt) / "ui" / "x").exists()
            seen["db/z"] = (Path(wt) / "db" / "z").exists()
            looked.set()

    llm = _Leaves(parallel=2, on_wait=on_wait)
    await _plan_run(llm, repo)
    assert landing.is_set()                            # the slow landing really happened
    lines = seen["brief"].splitlines()
    running = next((ln for ln in lines if ln.startswith("Running at the same time")), "")
    assert seen["ui/x"] is True, seen["brief"]         # a's work is in d's worktree…
    assert any(ln.startswith("  ✓ Task a") for ln in lines), seen["brief"]   # …and the brief says so
    assert "Task a" not in running, seen["brief"]
    assert "Task c" in running and seen["db/z"] is False
    assert all(bp.get_node("s1", i).status == "done" for i in "abcd")


# ── the guards no test held ────────────────────────────────────────────────────────────────────


async def test_a_checkout_changed_mid_run_ends_branch_mode_and_says_what_changed(tmp_path):
    repo = _repo(tmp_path / "repo")
    for cid in ("db", "q"):
        _component(repo, cid)
    _commit(repo)
    _two_waves(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")],
               [("c", "db", "DO: WRITE db/z=Z"), ("d", "q", "DO: WRITE q/w=W")])

    async def on_wait(path):
        if path == "ui/x":
            (repo / "scratch.txt").write_text("the person's own edit\n")

    llm = _Leaves(barrier=2, on_wait=on_wait)
    _, events, _ = await _plan_run(llm, repo)
    branches = _branch_of(events)
    assert branches["a"] and branches["b"]
    assert branches["c"] is None and branches["d"] is None
    notice = next(n for n in _notices(events) if "one at a time" in n)
    assert "scratch.txt" in notice and "not from Glyph's own checks" in notice
    assert "Your checkout changed" not in notice


async def test_a_file_glyphs_own_check_leaves_is_named_as_glyphs(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    for cid in ("db", "q"):
        _component(repo, cid)
    _commit(repo)
    _check(monkeypatch, tmp_path / "check.sh", "echo ran > check-output.txt\n")
    _two_waves(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")],
               [("c", "db", "DO: WRITE db/z=Z"), ("d", "q", "DO: WRITE q/w=W")])
    _, events, _ = await _plan_run(_Leaves(barrier=2), repo)
    notice = next(n for n in _notices(events) if "one at a time" in n)
    assert "left by Glyph's own checks: check-output.txt" in notice
    assert "not from Glyph's own checks" not in notice


async def test_a_stop_during_the_pre_landing_checks_lands_nothing(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    marker = tmp_path / "checking"
    _check(monkeypatch, tmp_path / "check.sh", f"touch {marker}\nsleep 1\n")
    bp = _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])

    async def until(task, eng):
        async with asyncio.timeout(20):
            while not marker.exists():
                await asyncio.sleep(0.02)
        eng.request_stop("s1")                       # while the project's checks run before a lands

    d, _, _ = await _plan_run(_Leaves(barrier=2), repo, until=until)
    assert _git("rev-parse", "HEAD", cwd=repo) == base
    assert bp.get_node("s1", "a").status == "todo" and bp.get_node("s1", "b").status == "todo"
    rows = await d.list_delegations("s1")
    assert rows and all(r["status"] == "stopped" for r in rows)


async def test_a_worktree_that_cannot_be_made_ends_branch_mode(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    for cid in ("db", "q"):
        _component(repo, cid)
    _commit(repo)
    _two_waves(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")],
               [("c", "db", "DO: WRITE db/z=Z"), ("d", "q", "DO: WRITE q/w=W")])
    real = wtmod.prepare
    calls = {"n": 0}

    async def failing_once(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("disk full")
        return await real(*a, **k)
    monkeypatch.setattr(wtmod, "prepare", failing_once)
    _, events, _ = await _plan_run(_Leaves(barrier=2), repo)
    branches = _branch_of(events)
    assert branches["c"] is None and branches["d"] is None
    assert any("disk full" in n and "one at a time" in n for n in _notices(events))


# ── Minor 9: a refusal is not a check result ───────────────────────────────────────────────────


class _RefuseFirst:
    """A person who refuses the first `n` approvals and allows the rest."""

    def __init__(self, n):
        self.n = n
        self.asked = 0

    async def request(self, aid, *a, **k):
        self.asked += 1
        return self.asked > self.n

    def deny_session(self, session_id):
        pass


async def test_a_refused_check_is_never_the_next_leafs_baseline(tmp_path, monkeypatch):
    """a's check is refused (twice: its verdict and its retry), at the head b then lands on. That
    refusal is not what the check says about that head: b's real regression must still be one."""
    repo = _repo(tmp_path / "repo")
    script = tmp_path / "check.sh"
    script.write_text("test ! -e api/y\n")                  # red once b's work is there
    cmd = f"cat {script} | sh"                              # risky: it asks
    monkeypatch.setattr(accept_runner, "detect_project_checks",
                        lambda wd: [{"type": "command", "cmd": cmd, "name": "project check"}])
    bp = _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    approvals = _RefuseFirst(2)
    await _plan_run(_Leaves(), repo, approvals=approvals)
    assert approvals.asked >= 3
    b = bp.get_node("s1", "b")
    assert b.status == "blocked", b.check_results
    assert any("REGRESSION" in (r.get("output") or "") for r in b.check_results), b.check_results


# ── Minor 4: finished, not landed, is not "running" ────────────────────────────────────────────


async def test_a_finished_leaf_waiting_to_land_does_not_read_running(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    real_land = wtmod._check_landing          # a copy's landing, under its lock (`land_all`)
    seen: dict = {}
    box: dict = {}

    async def watching_land(*a, **k):
        # While a lands, b has finished too and waits its turn: read both rows as they stand.
        if "rows" not in seen:
            await asyncio.sleep(0.3)
            seen["rows"] = {r["node_id"]: r for r in await box["db"].list_delegations("s1")}
        return await real_land(*a, **k)
    monkeypatch.setattr(wtmod, "_check_landing", watching_land)

    from glyph.persistence.db import Database
    d = await Database.connect(":memory:")
    box["db"] = d
    llm = _Leaves(barrier=2)
    _, events, _ = await _plan_run(llm, repo, db=d)
    rows = seen["rows"]
    assert rows["a"]["status"] == "landing" and rows["b"]["status"] == "landing", \
        {k: v["status"] for k, v in rows.items()}
    assert "wrote" in (rows["b"]["result"] or "")          # its report is on the row meanwhile
    kinds = [(e.get("type"), e.get("id")) for e in events
             if e.get("type") in ("delegation_landing", "delegation_complete")]
    for r in rows.values():
        assert kinds.index(("delegation_landing", r["id"])) < kinds.index(("delegation_complete", r["id"]))
    final = {r["node_id"]: r["status"] for r in await d.list_delegations("s1")}
    assert final == {"a": "done", "b": "done"}


async def test_a_landing_row_left_by_a_dead_run_is_settled(tmp_path):
    from glyph.persistence.db import Database
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "S")
    await d.add_delegation("x1", "s1", None, "t", title="t")
    await d.set_delegation_result("x1", "landing", "wrote it")
    assert await d.settle_running_delegations("s1") == 1
    assert (await d.list_delegations("s1"))[0]["status"] == "stopped"
