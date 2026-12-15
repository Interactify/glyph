"""Parallel C3, Task 4: a landed leaf is judged on what it LANDED.

After a landing the checkout is clean, and four of the verdict's inputs read "nothing happened":
the boundary gate (`git status`), the regression baseline (a stash of a clean tree), what the task
touched (counted from a baseline taken at launch, before a sibling landed), and the idempotency
guard (a tree snapshot with no HEAD). Real git under tmp_path, real engine plan runs."""
import json
import subprocess
from pathlib import Path

from glyph.agent import accept_runner
from tests.backend.test_parallel_leaves import _Leaves, _git, _plan_run, _repo, _tree


def _checks(monkeypatch, script: Path, body: str):
    """The project's own check, as `detect_project_checks` would find it: `sh <script>`, run in the
    checkout."""
    script.write_text(body)
    cmd = f"sh {script}"
    monkeypatch.setattr(accept_runner, "detect_project_checks",
                        lambda wd: [{"type": "command", "cmd": cmd, "name": "project check"}])
    return cmd


async def test_a_landed_leaf_that_crossed_its_component_is_rejected(tmp_path):
    repo = _repo(tmp_path / "repo")
    bp = _tree(repo, [("a", "ui", "DO: SHELL api/z=Z"), ("b", "api", "DO: WRITE api/y=Y")])
    await _plan_run(_Leaves(), repo)
    a = bp.get_node("s1", "a")
    assert a.status == "blocked"
    assert bp.get_node("s1", "b").status == "done"


async def test_touched_holds_only_the_leafs_own_landing(tmp_path):
    repo = _repo(tmp_path / "repo")
    bp = _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    llm = _Leaves(barrier=2)
    await _plan_run(llm, repo)
    assert llm.peak == 2
    a, b = bp.get_node("s1", "a"), bp.get_node("s1", "b")
    assert a.status == "done" and b.status == "done"
    assert "ui/x" in a.touched
    assert "api/y" in b.touched and "ui/x" not in b.touched


async def test_a_check_green_before_the_landing_and_red_after_is_a_regression(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    _checks(monkeypatch, tmp_path / "check.sh", "test ! -e api/y\n")
    bp = _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    await _plan_run(_Leaves(), repo)
    assert bp.get_node("s1", "a").status == "done"
    b = bp.get_node("s1", "b")
    assert b.status == "blocked"
    assert any("REGRESSION" in (r.get("output") or "") for r in b.check_results)


async def test_a_check_already_red_before_the_landing_is_not_this_leafs(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    _checks(monkeypatch, tmp_path / "check.sh", "exit 1\n")
    bp = _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    await _plan_run(_Leaves(), repo)
    for nid in ("a", "b"):
        n = bp.get_node("s1", nid)
        assert n.status == "done"
        outs = [r.get("output") or "" for r in n.check_results]
        assert outs and all("also failed on baseline" in o for o in outs), outs


async def test_the_pre_landing_run_happens_once_per_head(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    base = _git("rev-parse", "HEAD", cwd=repo)
    runs = tmp_path / "runs.txt"
    _checks(monkeypatch, tmp_path / "check.sh", f"git rev-parse HEAD >> {runs}\n")
    bp = _tree(repo, [("a", "ui", "DO: WRITE ui/x=X"), ("b", "api", "DO: WRITE api/y=Y")])
    await _plan_run(_Leaves(), repo)
    assert bp.get_node("s1", "a").status == "done" and bp.get_node("s1", "b").status == "done"
    heads = runs.read_text().split()
    assert base in heads                          # the baseline, taken on the clean checkout at pre
    assert len(heads) == len(set(heads)), heads   # never twice at one head


async def test_a_retry_that_landed_a_commit_is_not_cut_off_by_the_idempotency_guard(tmp_path):
    repo = _repo(tmp_path / "repo")
    bp = _tree(repo, [("a", "ui", "DO: WRITE ui/x=@"), ("b", "api", "DO: WRITE api/y=Y")])
    a = bp.get_node("s1", "a")
    a.checks = [{"type": "command", "cmd": "grep -q three ui/x"}]
    bp.write_node("s1", a)
    llm = _Leaves(seq={"ui/x": ["one", "two", "three"]})
    await _plan_run(llm, repo)
    assert llm.attempts["ui/x"] == ["one", "two", "three"]
    assert bp.get_node("s1", "a").status == "done"
    assert (repo / "ui" / "x").read_text() == "three\n"


async def test_a_retry_that_landed_nothing_is_cut_off_by_the_idempotency_guard(tmp_path):
    repo = _repo(tmp_path / "repo")
    bp = _tree(repo, [("a", "ui", "DO: WRITE ui/x=@"), ("b", "api", "DO: WRITE api/y=Y")])
    a = bp.get_node("s1", "a")
    a.checks = [{"type": "command", "cmd": "grep -q three ui/x"}]
    bp.write_node("s1", a)
    llm = _Leaves(seq={"ui/x": ["one", "one", "three"]})
    await _plan_run(llm, repo)
    assert llm.attempts["ui/x"] == ["one", "one"]          # the same tree twice: no third attempt
    assert bp.get_node("s1", "a").status == "blocked"


def _ignore_only_the_marker(repo):
    (repo / ".gitignore").write_text(".glyph/git-owned\n.glyph/blueprints/\n")
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", "ignore", cwd=repo)


async def _result_files(tmp_path, owned):
    repo = _repo(tmp_path / "repo")
    _ignore_only_the_marker(repo)
    if owned:
        (repo / ".glyph").mkdir(exist_ok=True)
        (repo / ".glyph" / "git-owned").write_text("glyph\n")
    bp = _tree(repo, [("a", "ui", "DO: WRITE ui/x=X\nDO: WRITE .glyph/notes=N"),
                      ("b", "api", "DO: WRITE api/y=Y")])
    llm = _Leaves()
    await _plan_run(llm, repo)
    return repo, bp


async def test_result_files_are_the_landed_paths_in_an_owned_repo(tmp_path):
    repo, bp = await _result_files(tmp_path, owned=True)
    assert bp.get_node("s1", "a").result_files == ["ui/x"]
    assert bp.get_node("s1", "b").result_files == ["api/y"]


async def test_result_files_are_the_landed_paths_in_a_person_repo(tmp_path):
    repo, bp = await _result_files(tmp_path, owned=False)
    assert bp.get_node("s1", "a").result_files == ["ui/x"]
    assert bp.get_node("s1", "b").result_files == ["api/y"]
