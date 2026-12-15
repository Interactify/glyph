"""What a finished plan changed, read from every repository of the project — the evidence the
deliverable census judges "nothing was produced" by.

The census used to read it off `result_files`, and those are only filled from the commit Glyph makes
after a task. Measured on the install where it went wrong (session 8a388912): each sub-agent ran
`git commit` itself, Glyph's own commit then held nothing but the task tree, and a milestone whose code
was on disk and in the history was blocked with "no files were produced at all". A repository Glyph
does not commit to has no `result_files` at all.
"""
import calendar
import os
import subprocess
import time

from glyph.agent import dev_env
from glyph.knowledge.blueprint import TaskNode

from tests.backend.test_the_three_open_ends import _run_plan  # noqa: E402

WHEN = "2026-06-01 12:00:00 +0000"
_BEFORE = "2026-05-01T12:00:00+0000"
_AFTER = "2026-07-01T12:00:00+0000"


def _git(root, *args, date=None):
    env = dict(os.environ)
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=env)


def _repo(root, date=_BEFORE):
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    (root / "README.md").write_text("x\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base", date=date)
    return root


def _commit(root, rel, date):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"// {rel}\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", rel, date=date)


def _age(path, iso="2026-05-01 12:00:00"):
    t = calendar.timegm(time.strptime(iso, "%Y-%m-%d %H:%M:%S"))
    os.utime(path, (t, t))


# ═══ the history ═══════════════════════════════════════════════════════════════════════════════

async def test_a_commit_since_the_start_counts_in_every_repository(tmp_path):
    app, web = _repo(tmp_path / "app"), _repo(tmp_path / "web")
    _commit(app, "src/old.js", _BEFORE)
    _commit(app, "src/clock.js", _AFTER)
    _commit(web, "src/api.js", _AFTER)
    got = await dev_env.changed_since([str(app), str(web)], str(app), WHEN)
    assert got == ["../web/src/api.js", "src/clock.js"]


async def test_a_file_left_uncommitted_counts_only_when_written_since_the_start(tmp_path):
    app = _repo(tmp_path / "app")
    (app / "new.js").write_text("// written by the plan\n")
    (app / "stale.js").write_text("// was lying here before the plan\n")
    _age(app / "stale.js")
    (app / "README.md").unlink()                           # a deletion has no date to be older than
    got = await dev_env.changed_since([str(app)], str(app), WHEN)
    assert got == ["README.md", "new.js"]


async def test_bookkeeping_is_not_a_change(tmp_path):
    app = _repo(tmp_path / "app")
    _commit(app, ".glyph/blueprints/s/m4-01.md", _AFTER)
    assert await dev_env.changed_since([str(app)], str(app), WHEN) == []


async def test_what_cannot_be_read_is_unknown_not_nothing(tmp_path):
    app = _repo(tmp_path / "app")
    assert await dev_env.changed_since([str(app)], str(app), "last tuesday") is None
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "main.js").write_text("x")
    assert await dev_env.changed_since([str(plain)], str(plain), WHEN) is None


# ═══ through the engine ════════════════════════════════════════════════════════════════════════

CLOCK = "Creates `src/clock.js`, a world clock."


def _commits_its_own_work(work):
    (work / "src").mkdir(exist_ok=True)
    (work / "src" / "clock.js").write_text("export class Clock {}\n")
    _git(work, "add", "src")
    _git(work, "-c", "user.name=agent", "-c", "user.email=a@a", "commit", "-qm", "m4-01: clock.js")


async def test_engine_work_a_task_committed_itself_is_its_deliverable(db, tmp_path, monkeypatch):
    """Session 8a388912 through the real engine: Glyph owns the repository, the sub-agent commits."""
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch,
        nodes=[TaskNode(id="m4-01", title="World clock", acceptance=CLOCK)],
        acts={"World clock": _commits_its_own_work}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert (tmp_path / "work" / ".glyph" / "git-owned").is_file()
    assert store.get_node("s1", "m4-01").result_files == []    # the old evidence really was empty
    assert "Plan finished without its deliverable" not in [n["title"] for n in await db.list_notifications()]
    assert store.get_plan_record("s1") == {}
    assert (await db.get_session("s1"))["status"] == "done"


async def test_engine_a_finished_tree_that_recorded_nothing_is_judged_by_its_history(db, tmp_path, monkeypatch):
    """The tree 8a388912 left behind — every task done, nothing in `result_files` or `touched` —
    run again: the commits since its first task started are what it produced."""
    await db.add_delegation("d1", "s1", None, "World clock", title="World clock", node_id="m4-01")
    await db.conn.execute("UPDATE delegation SET created_at='2026-06-01 12:00:00' WHERE id='d1'")
    await db.conn.commit()

    def prepare(work):
        _repo(work, date=_BEFORE)
        (work / ".glyph").mkdir(exist_ok=True)
        (work / ".glyph" / "git-owned").write_text("glyph\n")
        _commit(work, "global-front/src/core/clock.js", _AFTER)

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch, prepare=prepare,
        nodes=[TaskNode(id="m4-01", title="World clock", status="done",
                        acceptance="src/core/clock.js (was a 1-line stub) exposes a real clock")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    assert "Plan finished without its deliverable" not in [n["title"] for n in await db.list_notifications()]
    assert (await db.get_session("s1"))["status"] == "done"


async def test_engine_a_plan_that_changed_nothing_anywhere_is_still_blocked(db, tmp_path, monkeypatch):
    """A real "nothing produced": the task did nothing, a verifier said yes anyway. Glyph's own
    baseline commit — made moments before the first task started — is not the plan's work."""
    store, asked = await _run_plan(
        db, tmp_path, monkeypatch,
        nodes=[TaskNode(id="a", title="World clock", acceptance="The world clock ticks once a day.")],
        acts={}, judge=lambda nid, acc: (True, "GODKENDT"))
    record = store.get_plan_record("s1")["census"]
    assert record["ok"] is False and "no files were produced" in record["reason"]
    assert (await db.get_session("s1"))["status"] == "blocked"


async def test_engine_a_promised_file_that_was_never_written_is_still_blocked(db, tmp_path, monkeypatch):
    """A real missing deliverable in a repository Glyph owns, with other work beside it."""
    def writes_something_else(work):
        (work / "src").mkdir(exist_ok=True)
        (work / "src" / "calendar.js").write_text("export {}\n")

    store, asked = await _run_plan(
        db, tmp_path, monkeypatch,
        nodes=[TaskNode(id="a", title="World clock", acceptance=CLOCK)],
        acts={"World clock": writes_something_else}, judge=lambda nid, acc: (True, "GODKENDT"))
    record = store.get_plan_record("s1")["census"]
    assert record["ok"] is False and record["missing"] == ["src/clock.js"]
    assert (await db.get_session("s1"))["status"] == "blocked"
