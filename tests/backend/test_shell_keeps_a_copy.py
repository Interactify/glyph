"""Before a command runs, Glyph copies each file it names that git could not give back.

On 24/10 a shell Python edit emptied REMEDIATION_PLAN.md: `open(p, 'w')` truncated it and the
write raised. The file sat in no repository, Glyph had said so itself twice that evening, and nothing
had a copy. Now the command still runs exactly as written — the copy is taken first, and when a
named file came out empty or much smaller, the result says where the copy is."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from glyph import config
from glyph.builtin.tools import PythonArgs, PythonTool
from glyph.tools import keep_copies
from glyph.tools.shell import ShellArgs, ShellTool

PLAN = "# Remedieringsplan\n\n| 6.1 | Afklar | ⬜ |\n" * 40

# The incident's own command, emoji and all: the edit raises after open(p, 'w') has emptied it.
EMPTIES_IT = """cd {d} && python3 - <<'PY'
p='PLAN.md'
s=open(p, encoding='utf-8').read()
s=s.replace("Afklar", "Afklar \\ud83d\\udfe1")
open(p,'w', encoding='utf-8').write(s)
PY"""


def _git(cwd, *a):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


def _repo(d: Path) -> Path:
    d.mkdir()
    _git(d, "init", "-q")
    _git(d, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "0")
    return d


def _copies(session="s1"):
    root = Path(config.GLYPH_HOME) / "snapshots" / session
    return sorted(p.name for p in root.iterdir()) if root.exists() else []


def _shell(cwd, session="s1"):
    sh = ShellTool()
    sh.cwd, sh._session_id = str(cwd), session
    return sh


async def test_the_incident_emptied_file_is_kept_and_the_result_says_where(tmp_path):
    solution = tmp_path / "acme"          # the solution root: no repository
    solution.mkdir()
    plan = solution / "PLAN.md"
    plan.write_text(PLAN, encoding="utf-8")
    elsewhere = tmp_path / "acme.example"     # the session's folder is another one
    elsewhere.mkdir()
    out = await _shell(elsewhere).run(ShellArgs(command=EMPTIES_IT.format(d=solution)))
    assert out["ok"] is False and plan.read_bytes() == b""     # the command did what it did
    note = out["safety_copy"]
    assert str(plan) in note and "0 bytes" in note
    [name] = _copies()
    copy = Path(config.GLYPH_HOME) / "snapshots" / "s1" / name
    assert str(copy) in note
    assert copy.read_text(encoding="utf-8") == PLAN


async def test_a_command_that_leaves_the_file_whole_says_nothing(tmp_path):
    d = tmp_path / "notes"
    d.mkdir()
    (d / "PLAN.md").write_text(PLAN, encoding="utf-8")
    out = await _shell(d).run(ShellArgs(command="wc -l PLAN.md && echo more >> PLAN.md"))
    assert out["ok"] is True and "safety_copy" not in out


async def test_a_committed_unchanged_file_is_not_copied_git_has_it(tmp_path):
    repo = _repo(tmp_path / "api")
    (repo / "README.md").write_text(PLAN, encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "r")
    out = await _shell(repo).run(ShellArgs(command="cat README.md > /dev/null && : > README.md"))
    assert out["ok"] is True
    assert _copies() == [] and "safety_copy" not in out


async def test_changed_and_untracked_files_in_a_repository_are_copied(tmp_path):
    repo = _repo(tmp_path / "api")
    (repo / "tracked.md").write_text("v1\n", encoding="utf-8")
    _git(repo, "add", "tracked.md")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "t")
    (repo / "tracked.md").write_text(PLAN, encoding="utf-8")      # uncommitted change
    (repo / "settings.json").write_text('{"node": 1}', encoding="utf-8")   # untracked
    await _shell(repo).run(ShellArgs(command="cat tracked.md settings.json > /dev/null"))
    names = _copies()
    assert any(n.endswith("-tracked.md") for n in names)
    assert any(n.endswith("-settings.json") for n in names)


async def test_the_same_content_is_kept_once(tmp_path):
    d = tmp_path / "notes"
    d.mkdir()
    (d / "PLAN.md").write_text(PLAN, encoding="utf-8")
    sh = _shell(d)
    for _ in range(3):
        await sh.run(ShellArgs(command="head -1 PLAN.md"))
    assert len(_copies()) == 1


async def test_a_large_file_is_not_copied(tmp_path, monkeypatch):
    monkeypatch.setattr(keep_copies, "MAX_BYTES", 100)
    d = tmp_path / "notes"
    d.mkdir()
    (d / "big.log").write_text("x" * 101, encoding="utf-8")
    await _shell(d).run(ShellArgs(command="head -1 big.log"))
    assert _copies() == []


async def test_a_python_snippet_is_covered_too(tmp_path):
    d = tmp_path / "notes"
    d.mkdir()
    plan = d / "PLAN.md"
    plan.write_text(PLAN, encoding="utf-8")
    py = PythonTool()
    py.cwd = str(d)
    out = await py.run(PythonArgs(code="open('PLAN.md', 'w').write('')"))
    assert out["ok"] is True and plan.read_bytes() == b""
    assert str(plan) in out["safety_copy"]


def test_copies_older_than_the_keep_window_are_removed(tmp_path):
    root = Path(config.GLYPH_HOME) / "snapshots"
    old, new = root / "old-session", root / "new-session"
    for s in (old, new):
        s.mkdir(parents=True)
        (s / "abc-PLAN.md").write_text("x")
    long_ago = time.time() - keep_copies.KEEP_DAYS * 86400 - 60
    os.utime(old, (long_ago, long_ago))
    keep_copies.prune(force=True)
    assert not old.exists() and new.exists()
