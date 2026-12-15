"""A server running stale code says so.

2026-09-23: the server ran from this checkout while the checkout was switched to a branch that
deleted a module the server had not loaded yet. Every run after that could fail at the moment it
first imported it — and nothing said why. The server now remembers the commit its checkout was at
when it started, and the first run after that commit changes says: restart Glyph.
"""
import subprocess
import tempfile
import unittest.mock
from pathlib import Path

import glyph.agent.code_version as code_version
import glyph.agent.engine as engine_mod
from glyph.agent.engine import Engine
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry

RESTART = "restart Glyph to run the new code"


async def _answer(task, llm, registry, store, emit, **kw):
    emit(engine_mod.ev.AssistantMessageComplete(content="done"))
    return [{"role": "assistant", "content": "done"}]


async def _two_runs(monkeypatch, heads):
    """Start the engine while the checkout is at heads[0]; run once at heads[1], once at heads[2]."""
    at = {"head": heads[0]}
    monkeypatch.setattr(code_version, "checkout_head", lambda path=None: at["head"])
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        db = await Database.connect(str(tmp_path / "t.db"))
        try:
            await db.create_project("p1", "P")
            await db.create_session("s1", "p1", "S")
            await db.create_session("s2", "p1", "S2")
            seen: list = []
            with unittest.mock.patch.object(engine_mod, "run_task", _answer):
                e = Engine(db=db, llm_factory=lambda m=None: object(),
                           registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                           store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"),
                                                                    str(tmp_path / f"p_{pid}")),
                           broadcast=seen.append, reflect_enabled=lambda: False)
                e.start()
                for sid, head in (("s1", heads[1]), ("s2", heads[2])):
                    at["head"] = head
                    await e.enqueue(sid, "p1", "go")
                    await e.resume(); await e.queue_idle()
            notes = {sid: [m["content"] for m in await db.get_messages(sid) if m["role"] == "note"
                           and RESTART in m["content"]] for sid in ("s1", "s2")}
            inbox = [n for n in await db.list_notifications() if RESTART in (n.get("body") or "")]
            statuses = [(await db.get_session(s))["status"] for s in ("s1", "s2")]
            return notes, inbox, statuses
        finally:
            await db.close()


async def test_unchanged_code_says_nothing(monkeypatch):
    notes, inbox, statuses = await _two_runs(monkeypatch, ["abc", "abc", "abc"])
    assert notes == {"s1": [], "s2": []} and inbox == []
    assert statuses == ["done", "done"]


async def test_changed_code_is_said_once_on_the_first_run_and_not_again(monkeypatch):
    notes, inbox, statuses = await _two_runs(monkeypatch, ["abc", "def", "def"])
    assert len(notes["s1"]) == 1, notes
    assert "changed on disk since the server started" in notes["s1"][0]
    assert notes["s2"] == []
    assert len(inbox) == 1
    assert statuses == ["done", "done"]


async def test_no_git_says_nothing_and_breaks_nothing(monkeypatch):
    notes, inbox, statuses = await _two_runs(monkeypatch, [None, None, None])
    assert notes == {"s1": [], "s2": []} and inbox == []
    assert statuses == ["done", "done"]


async def test_git_that_stops_answering_says_nothing(monkeypatch):
    notes, inbox, statuses = await _two_runs(monkeypatch, ["abc", None, None])
    assert notes == {"s1": [], "s2": []} and inbox == []


def test_the_head_is_read_off_the_checkout_and_none_outside_one(tmp_path):
    assert code_version.checkout_head(str(tmp_path)) is None
    repo = tmp_path / "r"
    repo.mkdir()
    for args in (["init", "-q"], ["-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q",
                                  "--allow-empty", "-m", "x"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    tree = subprocess.run(["git", "rev-parse", "HEAD:./"], cwd=repo, capture_output=True,
                          text=True).stdout.strip()
    assert code_version.checkout_head(str(repo)) == tree


def test_a_commit_outside_the_code_leaves_it_the_same_and_one_inside_changes_it(tmp_path):
    """26/9: a frontend-only merge told a running session to restart Glyph."""
    repo = tmp_path / "r"
    code = repo / "backend" / "glyph"
    code.mkdir(parents=True)
    (repo / "frontend").mkdir()
    git = lambda *a: subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", *a],
                                    cwd=repo, check=True, capture_output=True)
    git("init", "-q")
    (code / "engine.py").write_text("x = 1\n")
    (repo / "frontend" / "TopBar.tsx").write_text("a\n")
    git("add", "-A"); git("commit", "-qm", "one")
    before = code_version.checkout_head(str(code))
    (repo / "frontend" / "TopBar.tsx").write_text("b\n")
    git("commit", "-qam", "frontend only")
    assert code_version.checkout_head(str(code)) == before
    (code / "engine.py").write_text("x = 2\n")
    git("commit", "-qam", "backend")
    assert code_version.checkout_head(str(code)) not in (before, None)


def test_by_default_it_is_the_checkout_glyph_is_imported_from():
    import glyph
    assert code_version.code_dir() == str(Path(glyph.__file__).resolve().parent)
