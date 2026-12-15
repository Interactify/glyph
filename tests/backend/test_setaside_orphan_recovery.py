"""A killed Glyph must not take a person's uncommitted work out of sight with it.

`b9d2270` covers every exit that reaches Python: a run that returns gives the work back, and a run
that RAISES is caught by the queue worker, which calls `restore_after_crash`. A process that is
KILLED reaches none of them — SIGKILL, a machine losing power, quitting Glyph mid-run. The stash
entry survives, which is the good part, and nothing whatsoever says it exists. The person restarts
Glyph, sees a clean tree, and their work is simply gone from view; getting it back means `git stash
list` in a terminal, which is exactly the "I have to leave the app" problem this whole change was
built to remove.

Losing sight of the work is the same harm as losing it. So the next start notices its own orphaned
set-aside — they carry the `glyph-set-aside` token, which is what makes them identifiable as Glyph's
rather than the user's — puts it back, and says so in the one place the user will see. Where it
cannot be put back, the entry STAYS and is named, exactly as everywhere else.

This lives beside `release_stuck_fixes`, the start-up recovery seam that already answers the same
shape of problem (a restart left work mid-flight); a second, separate one would drift from it.
"""
import subprocess

import pytest

from glyph.improve.recover import project_roots, recover_set_aside_work
from glyph.improve.setaside import set_aside
from glyph.improve.sourcecontrol import describe_repo, put_back, set_work_aside


async def _rc(argv, cwd):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout


def _out(code, *a):
    return subprocess.run(["git", *a], cwd=code, capture_output=True, text=True).stdout.strip()


def _repo(tmp_path, name="code"):
    code = tmp_path / name; code.mkdir()

    def g(*a):
        subprocess.run(["git", *a], cwd=code, check=True, capture_output=True)
    g("init", "-q", "-b", "main"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (code / "a.py").write_text("line1\nline2\n")
    g("add", "-A"); g("commit", "-qm", "base")
    return code, g


async def _killed_mid_fix(code):
    """What a SIGKILL leaves behind: the work set aside, and nothing left running to give it back."""
    (code / "a.py").write_text("line1\nUSER WAS HERE\n")
    (code / "scratch.txt").write_text("half a thought\n")
    aside = await set_aside(str(code), run_command=_rc, why="the run on improve/fix-p1")
    assert aside["stashed"], "the fixture failed to set the work aside"
    return aside


@pytest.mark.asyncio
async def test_a_killed_glyph_gives_the_work_back_on_the_next_start(db, tmp_path):
    code, _g = _repo(tmp_path)
    await _killed_mid_fix(code)
    await db.create_project("p1", "P", root_dir=str(code))

    out = await recover_set_aside_work(db, "p1", [str(code)], run_command=_rc)

    assert len(out) == 1 and out[0]["restored"] is True
    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n"
    assert (code / "scratch.txt").exists(), (
        "the untracked file was not given back — a brand-new file is the commonest shape of WIP")
    assert _out(code, "stash", "list") == "", "the entry was left behind after a clean restore"


@pytest.mark.asyncio
async def test_the_person_is_told_in_glyph_that_their_work_came_back(db, tmp_path):
    """Silently restoring is better than losing it and still not good enough: the person left Glyph
    mid-fix believing their edits were in the tree, and the only honest thing is to say what
    happened to them."""
    code, _g = _repo(tmp_path)
    await _killed_mid_fix(code)
    await db.create_project("p1", "P", root_dir=str(code))

    await recover_set_aside_work(db, "p1", [str(code)], run_command=_rc)

    notes = await db.list_notifications()
    assert len(notes) == 1, "a recovered set-aside must be announced, not done in silence"
    assert notes[0]["project_id"] == "p1"
    said = (notes[0]["title"] + " " + notes[0]["body"]).lower()
    assert "set aside" in said or "uncommitted" in said
    assert str(code) in notes[0]["body"], "the notification must say which repository"


@pytest.mark.asyncio
async def test_an_orphan_that_cannot_be_restored_is_kept_and_named(db, tmp_path):
    """The tree moved on while Glyph was dead — here the branch itself has changed the same line —
    so the pop conflicts. Unavoidable. What must never happen is a drop, and what must never happen
    NEXT is silence: the notification has to name the entry the person is going to have to recover."""
    code, g = _repo(tmp_path)
    await _killed_mid_fix(code)
    g("checkout", "-q", "-b", "improve/fix-p1")        # where a killed run leaves the checkout
    (code / "a.py").write_text("line1\nTHE FIX MOVED IT\n")
    g("add", "-A"); g("commit", "-qm", "the half-done fix")
    await db.create_project("p1", "P", root_dir=str(code))

    out = await recover_set_aside_work(db, "p1", [str(code)], run_command=_rc)

    assert out and out[0]["restored"] is False and out[0]["kept"] is True
    stash = _out(code, "stash", "list")
    assert "glyph-set-aside" in stash, "a conflicting pop must LEAVE the work in the stash"
    notes = await db.list_notifications()
    assert len(notes) == 1
    assert notes[0]["kind"] == "error", "work the person has to rescue by hand is not an FYI"
    assert "stash@{" in notes[0]["body"], "the notification must name the entry"


@pytest.mark.asyncio
async def test_a_stash_the_person_made_themselves_is_never_touched(db, tmp_path):
    """A person is free to `git stash` their own work, and a startup that pops whatever it finds
    would drop it into a tree they did not expect it in — or, on a conflict, mangle it. Only Glyph's
    own entries carry the token, and only those are Glyph's to give back."""
    code, g = _repo(tmp_path)
    (code / "a.py").write_text("line1\nMINE\n")
    g("stash", "push", "-q", "-m", "my own half-finished thing")
    await db.create_project("p1", "P", root_dir=str(code))

    out = await recover_set_aside_work(db, "p1", [str(code)], run_command=_rc)

    assert out == []
    assert "my own half-finished thing" in _out(code, "stash", "list")
    assert (code / "a.py").read_text() == "line1\nline2\n", "someone else's stash was popped"
    assert await db.list_notifications() == []


@pytest.mark.asyncio
async def test_an_ordinary_start_says_nothing(db, tmp_path):
    """This runs on every single start. A notification when there is nothing to report trains the
    person to ignore the one that matters."""
    code, _g = _repo(tmp_path)
    await db.create_project("p1", "P", root_dir=str(code))

    assert await recover_set_aside_work(db, "p1", [str(code)], run_command=_rc) == []
    assert await db.list_notifications() == []


@pytest.mark.asyncio
async def test_a_directory_that_is_not_a_repository_is_not_an_error(db, tmp_path):
    """One unreadable project must never stop the server starting — the same rule the stuck-fix
    release next to this one already follows."""
    plain = tmp_path / "not-a-repo"; plain.mkdir()
    await db.create_project("p1", "P", root_dir=str(plain))

    assert await recover_set_aside_work(db, "p1", [str(plain), "", "/nope/nowhere"],
                                        run_command=_rc) == []


@pytest.mark.asyncio
async def test_every_repository_of_a_multi_repo_project_is_looked_at(db, tmp_path):
    """A fix runs in the PART's repository, not the project's default root, so a scan of the root
    alone would miss exactly the trees fixes are set aside in."""
    root, _g = _repo(tmp_path, "root")
    api, _g2 = _repo(tmp_path, "api")
    await db.create_project("p1", "P", root_dir=str(root))
    await db.create_part("p1", "api", str(api))
    await _killed_mid_fix(api)

    roots = await project_roots(db, {"id": "p1", "root_dir": str(root)})
    assert str(api) in roots and str(root) in roots

    out = await recover_set_aside_work(db, "p1", roots, run_command=_rc)
    assert len(out) == 1 and out[0]["restored"] is True
    assert (api / "scratch.txt").exists()


@pytest.mark.asyncio
async def test_a_project_with_no_root_is_swept_where_its_sessions_actually_worked(db, tmp_path):
    """`dispatch._root_for` falls back to a session's working directory when the project has neither
    parts nor a `root_dir`. A sweep that does not follow it there looks in a place no fix ever ran."""
    code, _g = _repo(tmp_path)
    await db.create_project("p1", "P")                  # no root_dir at all
    await db.create_session("s1", "p1", "a session")
    await db.set_session_working_dir("s1", str(code))
    await _killed_mid_fix(code)

    roots = await project_roots(db, {"id": "p1", "root_dir": ""})
    assert str(code) in roots

    out = await recover_set_aside_work(db, "p1", roots, run_command=_rc)
    assert len(out) == 1 and out[0]["restored"] is True


@pytest.mark.asyncio
async def test_a_restored_orphan_stops_being_recorded_on_its_proposal(db, tmp_path):
    """`prepare_fix` writes the set-aside onto the proposal so a later call can give it back. Once
    the work IS back, leaving the record there means a later `restore_after_crash` reports on a
    stash that no longer exists — noise about work that is safely on disk."""
    from glyph.knowledge.improve import Proposal, ProposalStore

    code, _g = _repo(tmp_path)
    aside = await _killed_mid_fix(code)
    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save([Proposal(
        id="p1", category="bugfix", area="a.py", title="t", rationale="r", planned_change="c",
        tier="verifiable", source={"set_aside": aside}, est_risk="low", status="in_progress")])
    await db.create_project("p1", "P", root_dir=str(code))

    await recover_set_aside_work(db, "p1", [str(code)], run_command=_rc,
                                 project_dir=str(pdir))

    assert "set_aside" not in (ProposalStore(str(pdir)).load()[0].source or {})


def test_it_actually_runs_when_glyph_starts(tmp_path):
    """The wiring, not the function. `release_stuck_fixes` is called from the server's lifespan for
    every project, and this belongs in the same sweep — a recovery nothing invokes is not a
    recovery. Synchronous on purpose: `TestClient` drives the lifespan on its own event loop."""
    import asyncio

    from fastapi.testclient import TestClient

    from glyph import config, server
    from glyph.persistence.db import Database

    code, _g = _repo(tmp_path)

    async def _seed():
        d = await Database.connect(config.DB_PATH)
        await d.create_project("p1", "P", root_dir=str(code))
        await d.close()
        await _killed_mid_fix(code)
    asyncio.run(_seed())

    with TestClient(server.app) as client:
        client.get("/health")

    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n", (
        "starting Glyph left the person's work in a stash nobody will ever mention again")
    assert _out(code, "stash", "list") == ""
    assert (code / "scratch.txt").exists()


# --- and the one thing the sweep must NOT take -----------------------------------------------------

@pytest.mark.asyncio
async def test_a_set_aside_the_person_made_by_hand_is_not_swept_up_at_the_next_start(db, tmp_path):
    """The two features are each right and interacted wrongly.

    The source-control bar's Set aside writes the same marked stash a fix run's bracket writes, and
    the reason ("you set it aside yourself") sat in free text that nothing read. So the startup sweep
    — which exists to rescue work a KILLED run abandoned — popped it, and a person who used the bar
    exactly as its own text tells them to found their changes back in the tree after a restart, undone
    without being told.

    A deliberate set-aside is not abandoned work. Nobody is coming back for the orphan; the person IS
    coming back for this one, on their own schedule.
    """
    code, _g = _repo(tmp_path)
    (code / "a.py").write_text("line1\nUSER WAS HERE\n")
    (code / "scratch.txt").write_text("half a thought\n")
    aside = await set_work_aside(str(code), run_command=_rc)
    assert aside["ok"], aside
    assert _out(code, "status", "--porcelain", "-uall") == "", "the fixture failed to clean the tree"
    await db.create_project("p1", "P", root_dir=str(code))

    out = await recover_set_aside_work(db, "p1", [str(code)], run_command=_rc)

    assert out == [], "the startup sweep touched work the person set aside on purpose"
    assert _out(code, "status", "--porcelain", "-uall") == "", "their changes were put back uninvited"
    assert "glyph-set-aside" in _out(code, "stash", "list"), "and the entry must still be there"


@pytest.mark.asyncio
async def test_an_abandoned_set_aside_next_to_a_by_hand_one_is_still_rescued(db, tmp_path):
    """The distinction has to be per-ENTRY, not per-repository. The plausible wrong fix is a flag
    that switches the sweep off wherever a by-hand entry exists — which silently gives up the
    rescue this module was written for, in exactly the repository someone is working in."""
    code, _g = _repo(tmp_path)
    (code / "a.py").write_text("line1\nBY HAND\n")
    by_hand = await set_work_aside(str(code), run_command=_rc)
    assert by_hand["ok"], by_hand
    (code / "b.py").write_text("written by the agent\n")
    killed = await set_aside(str(code), run_command=_rc, why="the run on improve/fix-p1")
    assert killed["stashed"], killed
    await db.create_project("p1", "P", root_dir=str(code))

    out = await recover_set_aside_work(db, "p1", [str(code)], run_command=_rc)

    assert [o["token"] for o in out] == [killed["token"]]
    assert out[0]["restored"] is True
    assert _out(code, "status", "--porcelain", "-uall") == "?? b.py"      # the run's, back
    assert by_hand["ref"] and "glyph-set-aside" in _out(code, "stash", "list")   # theirs, untouched


@pytest.mark.asyncio
async def test_the_person_can_take_their_own_set_aside_back_on_purpose(tmp_path):
    """The other half of not sweeping it up: if the startup sweep no longer hands it back, the app
    has to. Otherwise the fix would simply make the work invisible instead of returning it uninvited
    — and out of sight is the same harm as lost, one restart later.

    Real git rather than a double, because everything here rests on what `git stash pop` actually
    does to the list, and `run_command` cannot see an exit code to check it by."""
    code, _g = _repo(tmp_path)
    (code / "a.py").write_text("line1\nUSER WAS HERE\n")
    (code / "scratch.txt").write_text("half a thought\n")
    res = await set_work_aside(str(code), run_command=_rc)
    assert res["ok"], res

    repo = await describe_repo(str(code), "", run_command=_rc)
    assert repo["files"] == [] and repo["set_aside"], "their work is not listed anywhere"
    token = repo["set_aside"][0]["token"]

    back = await put_back(str(code), token, run_command=_rc)

    assert back["ok"] is True and back["restored"] is True
    # Read raw rather than through `_out`, which strips: the leading space of " M" is the column
    # that says the change is in the WORKING TREE and not staged, which is where it left from.
    status = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=code,
                            capture_output=True, text=True).stdout
    assert sorted(status.splitlines()) == [" M a.py", "?? scratch.txt"]
    assert (code / "a.py").read_text() == "line1\nUSER WAS HERE\n"
    assert "glyph-set-aside" not in _out(code, "stash", "list")
