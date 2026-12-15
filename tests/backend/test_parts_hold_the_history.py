"""`dev_env.parts_hold_the_history`: a project whose parts are separate git repositories under a
parent folder that is none of them keeps its history in those repositories, so a plan run in that
parent must never `git init` it; and a tree written before tasks carried their repository gets it
at plan start, read off each task's own checks (`task_part.backfill_parts`). A real `Engine._run` over tmp_path git repositories; the sub-agents
are the scripted `_Leaves` of the parallel C3 tests."""
import subprocess

from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.persistence.db import Database
from tests.backend.test_parallel_leaves import _Leaves, _plan_run


def _git(*argv, cwd):
    return subprocess.run(["git", *argv], cwd=str(cwd), check=True, capture_output=True,
                          text=True).stdout.strip()


def _repo(path):
    path.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "-b", "master", cwd=path)
    _git("config", "user.email", "t@t", cwd=path)
    _git("config", "user.name", "t", cwd=path)
    _git("config", "commit.gpgsign", "false", cwd=path)
    (path / "README.md").write_text("r\n")
    (path / ".gitignore").write_text(".glyph/\n")
    _git("add", "-A", cwd=path)
    _git("commit", "-qm", "base", cwd=path)
    return path


async def _project(tmp_path, names=("web", "api")):
    """A project whose parts are sibling git repositories under a parent folder that is not one."""
    parent = tmp_path / "proj"
    parent.mkdir()
    roots = {n: _repo(parent / n) for n in names}
    d = await Database.connect(":memory:")
    await d.create_project("p1", "P")
    for n, r in roots.items():
        await d.create_part("p1", n, str(r))
    return d, parent, roots


def _tree(base, leaves):
    """`leaves`: [(id, part, body, checks)] under one root, in that order; the tree lives where the
    run's working folder `base` puts it."""
    bp = BlueprintStore(str(base / ".glyph"))
    bp.write_node("s1", TaskNode(id="root", title="Root", children=[leaf[0] for leaf in leaves]))
    for nid, part, body, checks in leaves:
        bp.write_node("s1", TaskNode(id=nid, title=f"Task {nid}", parent="root", body=body,
                                     part=part, checks=list(checks), acceptance="it is written"))
    return bp


def test_the_parts_hold_the_history_only_for_a_folder_that_is_none_of_them(tmp_path):
    from glyph.agent.dev_env import parts_hold_the_history
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    assert parts_hold_the_history(str(tmp_path), [a, b]) is True
    assert parts_hold_the_history(a, [a, b]) is False              # the folder IS a part
    assert parts_hold_the_history(str(tmp_path), [a]) is False     # one part: as before
    assert parts_hold_the_history("", [a, b]) is False
    assert parts_hold_the_history(str(tmp_path), [a, a]) is False  # one folder under two names


async def test_a_plan_run_in_the_parent_of_several_repositories_does_not_make_it_one(tmp_path):
    d, parent, _ = await _project(tmp_path)
    bp = _tree(parent, [("a", "", "DO: WRITE notes.txt=N", [])])
    await _plan_run(_Leaves(), parent, db=d)
    assert not (parent / ".git").exists()
    assert bp.get_node("s1", "a").status == "done"


async def test_a_tree_written_before_tasks_had_a_part_is_addressed_from_its_checks(tmp_path):
    d, parent, roots = await _project(tmp_path)
    bp = _tree(parent, [
        ("a", "", "DO: WRITE x.txt=A", [{"type": "command", "command": f"cd {roots['web']} && test -f x.txt"}]),
        ("b", "", "DO: WRITE y.txt=B", [{"type": "command", "command": f"cd {roots['api']} && test -f y.txt"}])])
    await _plan_run(_Leaves(), parent, db=d)
    assert bp.get_node("s1", "a").part == "web" and bp.get_node("s1", "b").part == "api"
