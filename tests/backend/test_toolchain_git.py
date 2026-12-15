"""The git Glyph runs is checked at boot (2026-09-27: macOS 27 has no Rosetta, an Intel git came
first in PATH and died with "bad CPU type" on every call, and nothing said so)."""
import os
import stat

import pytest

from glyph import toolchain


def _prog(path, body: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _dead(dir_):   # an executable the OS refuses to start, as an Intel binary is without Rosetta
    return _prog(dir_ / "git", b"\xcf\xfa\xed\xfe\x07\x00\x00\x01garbage-not-a-real-binary")


def _alive(dir_):
    return _prog(dir_ / "git", b"#!/bin/sh\necho 'git version 9.9'\n")


def test_a_git_that_runs_is_fine(tmp_path):
    good = _alive(tmp_path / "a")
    found = toolchain.check_git(path=str(good.parent), fallbacks=())
    assert found.ok and found.first == str(good)


def test_a_dead_git_first_on_path_is_named_and_a_working_one_found(tmp_path):
    dead, good = _dead(tmp_path / "intel"), _alive(tmp_path / "arm")
    found = toolchain.check_git(path=f"{dead.parent}{os.pathsep}{good.parent}", fallbacks=())
    assert not found.ok
    assert found.first == str(dead) and found.error
    assert found.working == str(good)


def test_the_fallbacks_are_tried_when_path_has_no_working_one(tmp_path):
    dead, good = _dead(tmp_path / "intel"), _alive(tmp_path / "elsewhere")
    found = toolchain.check_git(path=str(dead.parent), fallbacks=(str(good),))
    assert found.working == str(good)


def test_no_git_at_all_says_so(tmp_path):
    found = toolchain.check_git(path=str(tmp_path / "empty"), fallbacks=())
    assert found == toolchain.GitCheck(ok=False, first="", error="there is no git on PATH", working="")


def test_glyph_uses_the_working_git_and_changes_nothing_else(tmp_path, monkeypatch):
    dead, good = _dead(tmp_path / "intel"), _alive(tmp_path / "arm")
    _alive(tmp_path / "arm").with_name("node").write_text("#!/bin/sh\n")   # a neighbour tool
    monkeypatch.setenv("PATH", f"{dead.parent}{os.pathsep}/usr/bin")
    found = toolchain.check_git(fallbacks=(str(good),))
    bin_dir = str(tmp_path / "toolchain-bin")
    assert toolchain.use_working_git(found, bin_dir) is True
    assert os.environ["PATH"].split(os.pathsep)[0] == bin_dir
    assert os.listdir(bin_dir) == ["git"]                    # only git, not the arm folder's node
    assert toolchain.check_git(fallbacks=()).ok               # Glyph's own git now runs
    # and again at the next boot: the link is replaced, the folder not put twice in PATH
    assert toolchain.use_working_git(found, bin_dir) is True
    assert os.environ["PATH"].split(os.pathsep).count(bin_dir) == 1


def test_the_notice_names_what_failed_what_glyph_uses_and_what_to_change(tmp_path):
    body = toolchain.notice_body(toolchain.GitCheck(
        ok=False, first="/usr/local/bin/git", error="Bad CPU type in executable",
        working="/opt/homebrew/bin/git"))
    assert "`/usr/local/bin/git` fails: Bad CPU type in executable." in body
    assert "Glyph uses `/opt/homebrew/bin/git`" in body
    assert "which -a git" in body and "restart Glyph" in body
    none = toolchain.notice_body(toolchain.GitCheck(ok=False, first="/x/git", error="e"))
    assert "found no git that runs" in none


async def test_boot_leaves_one_notice_until_it_is_read(tmp_path, monkeypatch):
    from glyph import config, server
    from glyph.persistence.db import Database
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "home"))     # never ~/.glyph
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))                 # restored afterwards
    good = _alive(tmp_path / "arm")
    broken = toolchain.GitCheck(ok=False, first="/usr/local/bin/git",
                                error="Bad CPU type in executable", working=str(good))
    fine = toolchain.GitCheck(ok=True, first="/opt/homebrew/bin/tmux")
    monkeypatch.setattr(toolchain, "check_tool", lambda name, *a, **k: broken if name == "git" else fine)
    db = await Database.connect(":memory:")
    await server._check_git_at_boot(db)
    await server._check_git_at_boot(db)                                   # a restart
    notes = [n for n in await db.list_notifications() if n["title"] == toolchain.NOTICE_TITLE]
    assert len(notes) == 1 and notes[0]["kind"] == "error"
    assert "Bad CPU type" in notes[0]["body"]
    await db.mark_notification_read(notes[0]["id"])
    await server._check_git_at_boot(db)                                   # read, still broken
    assert len([n for n in await db.list_notifications() if n["title"] == toolchain.NOTICE_TITLE]) == 2


async def test_a_working_git_says_nothing(tmp_path, monkeypatch):
    from glyph import server
    from glyph.persistence.db import Database
    monkeypatch.setattr(toolchain, "check_tool", lambda name, *a, **k: toolchain.GitCheck(ok=True, first="/g"))
    db = await Database.connect(":memory:")
    await server._check_git_at_boot(db)
    assert await db.list_notifications() == []


async def test_a_dead_tmux_is_named_with_what_it_breaks(tmp_path, monkeypatch):
    """26/9: tmux existed only as an Intel build — every dev server Glyph starts lives in it."""
    from glyph import config, server
    from glyph.persistence.db import Database
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    dead_tmux = toolchain.GitCheck(ok=False, first="/usr/local/bin/tmux",
                                   error="Bad CPU type in executable")
    monkeypatch.setattr(toolchain, "check_tool", lambda name, *a, **k:
                        dead_tmux if name == "tmux" else toolchain.GitCheck(ok=True, first="/g"))
    db = await Database.connect(":memory:")
    await server._check_git_at_boot(db)
    [note] = await db.list_notifications()
    assert note["title"] == "tmux on this Mac does not run"
    assert "dev servers" in note["body"] and "brew install tmux" in note["body"]


async def test_a_tmux_that_is_not_installed_is_not_this_checks_business(tmp_path, monkeypatch):
    from glyph import server
    from glyph.persistence.db import Database
    monkeypatch.setattr(toolchain, "check_tool", lambda name, *a, **k:
                        toolchain.GitCheck(ok=False, first="", error="there is no tmux on PATH")
                        if name == "tmux" else toolchain.GitCheck(ok=True, first="/g"))
    db = await Database.connect(":memory:")
    await server._check_git_at_boot(db)
    assert await db.list_notifications() == []
