"""Glyph's own ignore rule: `.glyph/*` stays out of git EXCEPT what the repository declares about
itself — `dev-env.yaml`, `seams/` (and `journeys/`) — so a project carries its stand-ins and seam
tests. A rule in the person's own files that ignores them is NEVER edited: the exact line to change
is named, in the result and on the gap list."""
import subprocess

from glyph.glyph_ignore import NESTED, ignored_declarations, write_nested_ignore
from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.knowledge.gaps import GapStore
from glyph.tools.whole_system import run_check
from tests.backend.whole_fixtures import (Commands, api_repo, git, leftover, make_repo, marker_for,
                                          smoke, snapshot, stand_in_yaml, worker_files)

DECLARED = (".glyph/dev-env.yaml", ".glyph/seams/jobs.yaml", ".glyph/journeys/login.yaml")
GLYPHS_OWN = (".glyph/brief.md", ".glyph/git-owned", ".glyph/blueprints/s1/root.md")


def _ignored(root, rel) -> bool:
    return subprocess.run(["git", "-C", str(root), "check-ignore", "-q", rel]).returncode == 0


def _touch(root, rels):
    for rel in rels:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n")


def test_the_nested_rule_ignores_glyphs_files_and_keeps_the_declarations(tmp_path):
    make_repo(tmp_path, {"README.md": "r\n"})
    _touch(tmp_path, DECLARED + GLYPHS_OWN)
    assert write_nested_ignore(tmp_path / ".glyph") is True
    assert (tmp_path / ".glyph" / ".gitignore").read_text() == NESTED
    for rel in GLYPHS_OWN + (".glyph/.gitignore",):       # the rule hides itself, like the task tree's
        assert _ignored(tmp_path, rel), rel
    for rel in DECLARED:
        assert not _ignored(tmp_path, rel), rel
    status = git(tmp_path, "status", "--porcelain", "--untracked-files=all")
    assert sorted(ln[3:] for ln in status.splitlines()) == sorted(DECLARED)
    assert write_nested_ignore(tmp_path / ".glyph") is False          # already there


def test_a_hand_written_nested_rule_is_left_alone(tmp_path):
    make_repo(tmp_path, {".glyph/.gitignore": "# mine\n*.log\n"})
    assert write_nested_ignore(tmp_path / ".glyph") is False
    assert (tmp_path / ".glyph" / ".gitignore").read_text() == "# mine\n*.log\n"


def test_an_older_glyph_rule_is_brought_up_to_date(tmp_path):
    make_repo(tmp_path, {"README.md": "r\n"})
    (tmp_path / ".glyph").mkdir()
    (tmp_path / ".glyph" / ".gitignore").write_text(NESTED.split("\n", 1)[0] + "\n*\n")
    assert write_nested_ignore(tmp_path / ".glyph") is True
    assert (tmp_path / ".glyph" / ".gitignore").read_text() == NESTED


def test_a_wholesale_rule_in_the_persons_gitignore_is_named_never_edited(tmp_path):
    make_repo(tmp_path, {".gitignore": "node_modules/\n.glyph/\n*.log\n", "README.md": "r\n"})
    _touch(tmp_path, DECLARED + GLYPHS_OWN)
    before = snapshot(tmp_path)
    [found] = ignored_declarations(str(tmp_path))
    assert found["rule"] == ".gitignore:2" and found["pattern"] == ".glyph/"
    assert found["files"] == sorted(DECLARED)
    assert found["said"].startswith(".gitignore line 2 (`.glyph/`) makes git ignore "
                                    ".glyph/dev-env.yaml and 2 more, so it cannot be committed; "
                                    "change that line to `.glyph/*` followed by")
    assert found["said"].endswith("Glyph does not edit that file.")
    assert (tmp_path / ".gitignore").read_text() == "node_modules/\n.glyph/\n*.log\n"
    assert snapshot(tmp_path) == before                     # nothing written anywhere
    assert not (tmp_path / ".glyph" / ".gitignore").exists()


def test_the_named_change_works(tmp_path):
    for i, line in enumerate((".glyph", "/.glyph", "/.glyph/", ".glyph/**", "**/.glyph", ".glyph/*")):
        root = tmp_path / f"r{i}"
        make_repo(root, {".gitignore": f"{line}\n"})
        _touch(root, DECLARED)
        [found] = ignored_declarations(str(root))
        assert found["pattern"] == line
        # doing exactly what it says makes every declaration committable
        (root / ".gitignore").write_text(".glyph/*\n!.glyph/dev-env.yaml\n!.glyph/seams/\n"
                                         "!.glyph/journeys/\n")
        assert ignored_declarations(str(root)) == [], line


def test_an_ignore_outside_the_repository_file_is_named_not_changed(tmp_path):
    make_repo(tmp_path, {"README.md": "r\n"})
    (tmp_path / ".git" / "info").mkdir(exist_ok=True)
    (tmp_path / ".git" / "info" / "exclude").write_text(".glyph/\n")
    _touch(tmp_path, DECLARED)
    [found] = ignored_declarations(str(tmp_path))
    assert (tmp_path / ".git" / "info" / "exclude").read_text() == ".glyph/\n"
    assert found["rule"].endswith("info/exclude:1") and "Glyph does not edit" in found["said"]


def test_nothing_is_written_when_nothing_ignores_the_declarations(tmp_path):
    make_repo(tmp_path, {".glyph/dev-env.yaml": "services: []\n"})
    before = snapshot(tmp_path)
    assert ignored_declarations(str(tmp_path)) == []
    assert snapshot(tmp_path) == before
    assert ignored_declarations(str(tmp_path / "not-a-repo")) == []


def test_the_task_tree_writer_keeps_glyphs_own_files_out_of_git(tmp_path):
    make_repo(tmp_path, {"README.md": "r\n"})
    store = BlueprintStore(str(tmp_path / ".glyph"))
    store.write_node("s1", TaskNode(id="root", title="root"))
    assert (tmp_path / ".glyph" / ".gitignore").read_text() == NESTED
    assert (tmp_path / ".glyph" / "blueprints" / ".gitignore").read_text() == "*\n"
    _touch(tmp_path, DECLARED + (".glyph/brief.md",))
    assert _ignored(tmp_path, ".glyph/brief.md")
    for rel in DECLARED:
        assert not _ignored(tmp_path, rel), rel
    # a store in Glyph's own project dir (not a repository's .glyph) writes no such file
    own = BlueprintStore(str(tmp_path / "home" / "projects" / "p1"))
    own.write_node("s1", TaskNode(id="root", title="root"))
    assert not (tmp_path / "home" / "projects" / "p1" / ".gitignore").exists()


async def test_the_check_names_the_rule_and_the_gap_list_keeps_it(tmp_path):
    from glyph.knowledge.project_facts import ProjectFacts
    from glyph.whole.ask import allow_live
    m = marker_for(tmp_path)
    make_repo(tmp_path / "worker", {**worker_files(m, stand_in=False), ".gitignore": ".glyph/\n"})
    (tmp_path / "worker" / ".glyph").mkdir()
    (tmp_path / "worker" / ".glyph" / "dev-env.yaml").write_text(stand_in_yaml(m))
    parts = [("api", api_repo(tmp_path / "api", m)), ("worker", str(tmp_path / "worker"))]
    pdir = str(tmp_path / "pdir")
    allow_live(ProjectFacts(pdir), "said in this test")
    res = await run_check("p1", parts, project_dir=pdir, asker=None, smoke=smoke,
                          run_command=Commands())
    assert res["ok"] is True
    [said] = res["ignore"]
    assert said["part"] == "worker" and said["rule"] == ".gitignore:1"
    assert (tmp_path / "worker" / ".gitignore").read_text() == ".glyph/\n"      # never edited
    assert _ignored(tmp_path / "worker", ".glyph/dev-env.yaml")
    rows = {(g.kind, g.part, g.subject) for g in GapStore(pdir).open()}
    assert ("declaration_ignored", "worker", ".gitignore:1 `.glyph/`") in rows
    # the stand-in is still used, and still not carried
    by = {p["part"]: p for p in res["parts"]}
    assert by["worker"]["services"][0]["source"] == "stand-in"
    assert ("not_carried", "worker", "") in rows
    # once the person changes the line, the next check resolves the row
    (tmp_path / "worker" / ".gitignore").write_text(".glyph/*\n!.glyph/dev-env.yaml\n")
    res = await run_check("p1", parts, project_dir=pdir, asker=None, smoke=smoke,
                          run_command=Commands())
    assert res["ignore"] == []
    assert "declaration_ignored" not in {g.kind for g in GapStore(pdir).open()}
    assert leftover(m) == []
