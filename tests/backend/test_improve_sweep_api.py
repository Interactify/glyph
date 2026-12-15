"""Server wiring for sweep markers: the human-action endpoint that records one, the improve/scan
endpoint computing changed files from a marker and passing them into scan_project/scan_solution,
and the visibility/undo endpoints (list markers, clear one).

Markers are keyed by (part, category) — a project is often several repositories, and a commit sha
only ever identifies a state in ONE of them. `part == ""` is the single-repository case.

Most tests here fake `_run_command`/`_run_command_checked` — precise, fast, deterministic. But
`_sweep_changed_files` runs REAL git plumbing in production (`git diff --name-only`,
`git ls-files --others --exclude-standard`, `git rev-parse --show-toplevel`), and a fake can assert
whatever shape it's told to return. The `Real git repository` section at the bottom runs the actual
git binary against a real repo in `tmp_path` — that is what caught, and now guards, two real bugs
that every mocked test structurally could not see: an untracked file is invisible to `git diff`
(C1), and `git diff` reports paths relative to the repository's top level, not the scanned directory
(C2) — a project rooted at a monorepo subdirectory suppressed every finding, forever, once swept."""
import json
import subprocess
import pytest
from glyph.persistence.db import Database


async def _setup(tmp_path, monkeypatch):
    from glyph import server
    code = tmp_path / "code"
    code.mkdir()
    (code / "pyproject.toml").write_text("")
    (code / "a.py").write_text("import os\n")
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    return server, code


async def _setup_solution(tmp_path, monkeypatch):
    """A project with two repositories ("api", "site") — the shape a solution has, as opposed to
    `_setup`'s single-repository project."""
    from glyph import server
    api = tmp_path / "api"; api.mkdir(); (api / "pyproject.toml").write_text("")
    site = tmp_path / "site"; site.mkdir(); (site / "pyproject.toml").write_text("")
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(api))
    await db.create_part("p1", "site", str(site))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    return server, api, site


def _ruff_finding(code, name="a.py"):
    return json.dumps([{"code": "F401", "message": "m", "filename": str(code / name),
                        "location": {"row": 1, "column": 1}}])


def _checked(fake_run, fail_on: frozenset = frozenset()):
    """Wrap a plain `fake_run(argv, cwd) -> str` into the `(ok, str)` shape `_run_command_checked`
    needs, for a test that wants every checked command to "succeed" except ones named in `fail_on`
    (matched on the command's first two argv tokens, e.g. `("git", "diff")`) — the shape a real
    failed `git diff`/`git ls-files` takes (see I3: a failure must degrade like a bad commit, never
    read as an empty, successful result)."""
    async def checked(argv, cwd):
        out = await fake_run(argv, cwd)
        return tuple(argv[:2]) not in fail_on, out
    return checked


def _patch_git(monkeypatch, server, fake_run, fail_on: frozenset = frozenset()):
    """`_sweep_changed_files` runs every one of its four git calls through `_run_command_checked`
    (rev-parse --show-toplevel, rev-parse --verify, diff, ls-files) — a spawn failure must degrade
    a marker there the same way a bad ref does, never raise past it (see server.py's
    `_run_command_checked` docstring). `_run_command` (unchecked) still covers everything ELSE this
    module shells out to — ruff/npm scanning, `rev-parse HEAD` for the sweep endpoint itself — so
    both are patched from the one `fake_run`, kept consistent via `_checked`."""
    monkeypatch.setattr(server, "_run_command", fake_run)
    monkeypatch.setattr(server, "_run_command_checked", _checked(fake_run, fail_on))


def _toplevel_is_root(argv, root) -> str | None:
    """The ordinary case in every mocked test below: the scanned root IS the repository's top
    level, so `git rev-parse --show-toplevel` just echoes it back. Returns None for any other
    command so callers can fall through to their own handling."""
    if argv[:3] == ["git", "rev-parse", "--show-toplevel"]:
        return str(root) + "\n"
    if argv[:2] == ["git", "ls-files"]:
        return ""                          # no untracked files, unless a test says otherwise
    return None


# --- POST .../improve/sweep — the explicit human action ----------------------------------------

@pytest.mark.asyncio
async def test_sweep_rejects_a_stream_category(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    async def fake_run(argv, cwd):
        raise AssertionError("must not shell out for a rejected category")
    monkeypatch.setattr(server, "_run_command", fake_run)
    res = await server.improve_sweep("p1", server.SweepMark(category="dependencies"))
    assert res["ok"] is False and "error" in res
    from glyph.improve.sweeps import SweepStore
    assert SweepStore(server.project_dir("p1")).load() == {}


@pytest.mark.asyncio
async def test_sweep_records_the_current_commit_as_the_single_repo_case(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    async def fake_run(argv, cwd):
        if argv[:2] == ["git", "rev-parse"] and argv[-1] == "HEAD":
            return "cafef00d\n"
        raise AssertionError(f"unexpected command {argv}")
    monkeypatch.setattr(server, "_run_command", fake_run)
    res = await server.improve_sweep("p1", server.SweepMark(category="bugfix"))
    assert res == {"ok": True, "category": "bugfix", "part": "", "commit": "cafef00d"}
    from glyph.improve.sweeps import SweepStore
    marker = SweepStore(server.project_dir("p1")).load()[("", "bugfix")]
    assert marker.commit == "cafef00d" and marker.part == ""


@pytest.mark.asyncio
async def test_sweep_errors_cleanly_when_head_cannot_be_resolved(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    async def fake_run(argv, cwd):
        return ""                                       # not a git repo / no commits
    monkeypatch.setattr(server, "_run_command", fake_run)
    res = await server.improve_sweep("p1", server.SweepMark(category="bugfix"))
    assert res["ok"] is False
    from glyph.improve.sweeps import SweepStore
    assert SweepStore(server.project_dir("p1")).load() == {}


@pytest.mark.asyncio
async def test_sweep_on_a_solution_requires_a_part(tmp_path, monkeypatch):
    server, api, site = await _setup_solution(tmp_path, monkeypatch)
    async def fake_run(argv, cwd):
        raise AssertionError("must not shell out without knowing which repository")
    monkeypatch.setattr(server, "_run_command", fake_run)
    res = await server.improve_sweep("p1", server.SweepMark(category="bugfix"))    # no part given
    assert res["ok"] is False
    from glyph.improve.sweeps import SweepStore
    assert SweepStore(server.project_dir("p1")).load() == {}


@pytest.mark.asyncio
async def test_sweep_on_a_solution_rejects_an_unknown_part(tmp_path, monkeypatch):
    server, api, site = await _setup_solution(tmp_path, monkeypatch)
    async def fake_run(argv, cwd):
        raise AssertionError("must not shell out for an unknown part")
    monkeypatch.setattr(server, "_run_command", fake_run)
    res = await server.improve_sweep("p1", server.SweepMark(category="bugfix", part="nope"))
    assert res["ok"] is False


@pytest.mark.asyncio
async def test_sweep_on_a_solution_records_the_named_parts_own_commit(tmp_path, monkeypatch):
    server, api, site = await _setup_solution(tmp_path, monkeypatch)
    async def fake_run(argv, cwd):
        if argv[:2] == ["git", "rev-parse"] and argv[-1] == "HEAD":
            return ("api-commit\n" if cwd == str(api) else "site-commit\n")
        raise AssertionError(f"unexpected command {argv} in {cwd}")
    monkeypatch.setattr(server, "_run_command", fake_run)
    res = await server.improve_sweep("p1", server.SweepMark(category="bugfix", part="api"))
    assert res == {"ok": True, "category": "bugfix", "part": "api", "commit": "api-commit"}
    from glyph.improve.sweeps import SweepStore
    markers = SweepStore(server.project_dir("p1")).load()
    assert markers[("api", "bugfix")].commit == "api-commit"
    assert ("site", "bugfix") not in markers            # sweeping api never touches site


# --- GET/DELETE .../improve/sweep — seeing and undoing a marker (I6) ---------------------------

@pytest.mark.asyncio
async def test_sweep_markers_lists_what_is_currently_swept(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "cafef00d")
    res = await server.improve_sweep_markers("p1")
    assert res["markers"] == [{"category": "bugfix", "part": "", "commit": "cafef00d",
                               "swept_at": res["markers"][0]["swept_at"]}]
    assert res["markers"][0]["swept_at"]                # stamped, not empty


@pytest.mark.asyncio
async def test_sweep_markers_is_empty_for_a_project_with_none(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    assert await server.improve_sweep_markers("p1") == {"markers": []}


@pytest.mark.asyncio
async def test_unsweep_clears_the_marker_so_scanning_reports_everything_again(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "cafef00d")

    res = await server.improve_unsweep("p1", "bugfix", part="")
    assert res["ok"] is True
    assert SweepStore(server.project_dir("p1")).load() == {}

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code)
        raise AssertionError(f"unexpected command {argv} — the marker was cleared, nothing should shell to git")
    monkeypatch.setattr(server, "_run_command", fake_run)
    scan = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert len(scan["proposals"]) == 1
    assert scan["scanned"]["dropped_swept"] == 0


@pytest.mark.asyncio
async def test_unsweep_rejects_a_stream_category(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    res = await server.improve_unsweep("p1", "dependencies", part="")
    assert res["ok"] is False


# --- improve/scan honoring an existing marker (single-repository project) ----------------------

@pytest.mark.asyncio
async def test_scan_with_no_marker_reports_everything_exactly_as_today(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code)
        raise AssertionError(f"unexpected command {argv} — no marker exists, nothing should shell to git")
    monkeypatch.setattr(server, "_run_command", fake_run)
    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"] and len(res["proposals"]) == 1
    assert res["scanned"]["dropped_swept"] == 0


@pytest.mark.asyncio
async def test_scan_suppresses_a_finding_unchanged_since_the_sweep(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "cafef00d")     # part="" (default)

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code)
        got = _toplevel_is_root(argv, code)
        if got is not None:
            return got
        if argv[:3] == ["git", "rev-parse", "--verify"]:
            return "cafef00d\n"                          # the marker commit still resolves
        if argv[:2] == ["git", "diff"]:
            return ""                                     # nothing has changed since it
        raise AssertionError(f"unexpected command {argv}")
    _patch_git(monkeypatch, server, fake_run)

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    assert res["proposals"] == []
    assert res["scanned"]["dropped_swept"] == 1
    assert res["scanned"]["total"] == 1


@pytest.mark.asyncio
async def test_scan_reports_a_finding_changed_since_the_sweep(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "cafef00d")

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code)
        got = _toplevel_is_root(argv, code)
        if got is not None:
            return got
        if argv[:3] == ["git", "rev-parse", "--verify"]:
            return "cafef00d\n"
        if argv[:2] == ["git", "diff"]:
            return "a.py\x00"                              # a.py was touched since the marker (-z, NUL-sep)
        raise AssertionError(f"unexpected command {argv}")
    _patch_git(monkeypatch, server, fake_run)

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    assert len(res["proposals"]) == 1
    assert res["scanned"]["dropped_swept"] == 0


@pytest.mark.asyncio
async def test_scan_degrades_to_no_marker_when_the_commit_is_gone(tmp_path, monkeypatch):
    """A rebased/GC'd sha must never crash the scan and must never be read as an empty diff (which
    would suppress everything) — it must report exactly as if there were no marker at all."""
    server, code = await _setup(tmp_path, monkeypatch)
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "gone-forever")

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code)
        got = _toplevel_is_root(argv, code)
        if got is not None:
            return got
        if argv[:3] == ["git", "rev-parse", "--verify"]:
            return ""                                     # the commit no longer resolves
        if argv[:2] == ["git", "diff"]:
            raise AssertionError("must not diff against a commit that failed verification")
        raise AssertionError(f"unexpected command {argv}")
    _patch_git(monkeypatch, server, fake_run)

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    assert len(res["proposals"]) == 1                     # reported, not suppressed
    assert res["scanned"]["dropped_swept"] == 0


@pytest.mark.asyncio
async def test_scan_degrades_to_no_marker_when_toplevel_cannot_be_resolved(tmp_path, monkeypatch):
    """Not a git repository at all (or the command fails outright): can't safely rebase diffed
    paths, so the whole category must degrade rather than guess."""
    server, code = await _setup(tmp_path, monkeypatch)
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "cafef00d")

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code)
        if argv[:3] == ["git", "rev-parse", "--show-toplevel"]:
            return ""                                     # not a git repository
        if argv[:2] in (["git", "ls-files"], ["git", "diff"]):
            raise AssertionError("must not diff/list files without a resolved toplevel")
        raise AssertionError(f"unexpected command {argv}")
    _patch_git(monkeypatch, server, fake_run)

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    assert len(res["proposals"]) == 1
    assert res["scanned"]["dropped_swept"] == 0


@pytest.mark.asyncio
async def test_scan_degrades_when_the_diff_command_itself_fails(tmp_path, monkeypatch):
    """I3: `_run_command` discards exit codes, so a failed `git diff` (index lock, timeout, a
    corrupted worktree) returns the same "" a genuinely empty diff does. Read as "nothing changed",
    that suppresses everything in the category on a git hiccup — the opposite of refusing to judge.
    `_run_command_checked` is what lets `_sweep_changed_files` tell the two apart."""
    server, code = await _setup(tmp_path, monkeypatch)
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "cafef00d")

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code)
        got = _toplevel_is_root(argv, code)
        if got is not None:
            return got
        if argv[:3] == ["git", "rev-parse", "--verify"]:
            return "cafef00d\n"
        if argv[:2] == ["git", "diff"]:
            return ""                                     # what a failed diff ALSO returns
        raise AssertionError(f"unexpected command {argv}")
    _patch_git(monkeypatch, server, fake_run, fail_on=frozenset({("git", "diff")}))

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    assert len(res["proposals"]) == 1                     # reported, not suppressed by a failure
    assert res["scanned"]["dropped_swept"] == 0


@pytest.mark.asyncio
async def test_scan_degrades_when_ls_files_itself_fails(tmp_path, monkeypatch):
    """The same failure/empty ambiguity as `git diff`, for `git ls-files` — a failure must not be
    read as "no untracked files", because that silently drops exactly the files C1 exists to add."""
    server, code = await _setup(tmp_path, monkeypatch)
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "cafef00d")

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code)
        if argv[:3] == ["git", "rev-parse", "--show-toplevel"]:
            return str(code) + "\n"
        if argv[:2] == ["git", "ls-files"]:
            return ""                                     # what a failed ls-files ALSO returns
        if argv[:3] == ["git", "rev-parse", "--verify"]:
            raise AssertionError("must not verify a commit once ls-files has already failed")
        raise AssertionError(f"unexpected command {argv}")
    _patch_git(monkeypatch, server, fake_run, fail_on=frozenset({("git", "ls-files")}))

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    assert len(res["proposals"]) == 1
    assert res["scanned"]["dropped_swept"] == 0


@pytest.mark.asyncio
async def test_scan_reports_an_untracked_file_even_though_diff_says_nothing_changed(tmp_path, monkeypatch):
    """C1 at the unit level (see the real-git version below for the end-to-end version): `git diff`
    never lists a file that was never committed. A module written after the sweep and left
    uncommitted must still be reported — union `git ls-files --others --exclude-standard` in."""
    server, code = await _setup(tmp_path, monkeypatch)
    (code / "new_module.py").write_text("import os\n")
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "cafef00d")

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code, "new_module.py")
        if argv[:3] == ["git", "rev-parse", "--show-toplevel"]:
            return str(code) + "\n"
        if argv[:2] == ["git", "ls-files"]:
            return "new_module.py\x00"                     # untracked — never committed (-z, NUL-sep)
        if argv[:3] == ["git", "rev-parse", "--verify"]:
            return "cafef00d\n"
        if argv[:2] == ["git", "diff"]:
            return ""                                     # a diff literally cannot see it
        raise AssertionError(f"unexpected command {argv}")
    _patch_git(monkeypatch, server, fake_run)

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    assert len(res["proposals"]) == 1                     # reported, not suppressed
    assert res["scanned"]["dropped_swept"] == 0


@pytest.mark.asyncio
async def test_scan_rebases_a_repo_root_relative_diff_path_onto_a_subdirectory_root(tmp_path, monkeypatch):
    """C2 at the unit level: `git diff --name-only` always reports paths relative to the
    repository's TOP LEVEL, never the cwd it ran from, while a Finding's `file` is relative to the
    SCANNED root. Scanned at `repo/backend`, a diff line `backend/a.py` must translate to `a.py`
    (matching the finding) — not be compared raw, which would never match and suppress forever."""
    from glyph import server
    toplevel = tmp_path / "repo"
    backend = toplevel / "backend"
    backend.mkdir(parents=True)
    (backend / "pyproject.toml").write_text("")
    (backend / "a.py").write_text("import os\n")
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(backend))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "cafef00d")

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(backend)
        if argv[:3] == ["git", "rev-parse", "--show-toplevel"]:
            return str(toplevel) + "\n"                   # the repo root is ONE LEVEL ABOVE `backend`
        if argv[:2] == ["git", "ls-files"]:
            return ""
        if argv[:3] == ["git", "rev-parse", "--verify"]:
            return "cafef00d\n"
        if argv[:2] == ["git", "diff"]:
            return "backend/a.py\x00"                      # repo-root-relative, NOT "a.py" (-z, NUL-sep)
        raise AssertionError(f"unexpected command {argv}")
    _patch_git(monkeypatch, server, fake_run)

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    assert len(res["proposals"]) == 1                     # correctly matched after rebasing
    assert res["scanned"]["dropped_swept"] == 0


@pytest.mark.asyncio
async def test_scan_never_suppresses_dependencies_even_with_a_marker(tmp_path, monkeypatch):
    """dependencies is a STREAM category — sweeps.STOCK_CATEGORIES excludes it, so even if a marker
    somehow existed under that name it must never suppress anything. The sweep endpoint itself
    already refuses to write one; this pins the scan-side belt-and-suspenders."""
    server, code = await _setup(tmp_path, monkeypatch)
    (code / "package.json").write_text("{}")
    (code / "package-lock.json").write_text("{}")
    from glyph.improve.sweeps import SweepStore, SweepMarker
    store = SweepStore(server.project_dir("p1"))
    store.save({("", "dependencies"): SweepMarker(category="dependencies", part="", commit="cafef00d")})

    async def fake_run(argv, cwd):
        if argv[:1] == ["npm"]:
            return json.dumps({"vulnerabilities": {
                "left-pad": {"severity": "high", "via": [{"title": "bad", "url": "u"}],
                             "range": "<1", "nodes": ["node_modules/left-pad"]}}})
        got = _toplevel_is_root(argv, code)
        if got is not None:
            return got
        if argv[:3] == ["git", "rev-parse", "--verify"]:
            return "cafef00d\n"
        if argv[:2] == ["git", "diff"]:
            return ""                                     # "nothing changed" — must still be inert
        return ""
    _patch_git(monkeypatch, server, fake_run)

    res = await server.improve_scan("p1", server.ImproveScan(categories=["dependencies"]))
    assert res["ok"]
    assert len(res["proposals"]) == 1
    assert res["scanned"]["dropped_swept"] == 0


@pytest.mark.asyncio
async def test_a_marker_written_before_part_keying_still_suppresses(tmp_path, monkeypatch):
    """Migration: a sweeps.json in the old flat shape (no part level) must still work through the
    full scan endpoint, not just at the SweepStore unit level."""
    server, code = await _setup(tmp_path, monkeypatch)
    improve_dir = tmp_path / "app" / "p1" / "improve"
    improve_dir.mkdir(parents=True)
    (improve_dir / "sweeps.json").write_text(json.dumps(
        {"markers": {"bugfix": {"commit": "cafef00d", "swept_at": "2026-01-01T00:00:00+00:00"}}}))

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code)
        got = _toplevel_is_root(argv, code)
        if got is not None:
            return got
        if argv[:3] == ["git", "rev-parse", "--verify"]:
            return "cafef00d\n"
        if argv[:2] == ["git", "diff"]:
            return ""
        raise AssertionError(f"unexpected command {argv}")
    _patch_git(monkeypatch, server, fake_run)

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    assert res["proposals"] == []
    assert res["scanned"]["dropped_swept"] == 1


# --- improve/scan honoring markers on a multi-repository solution ------------------------------

@pytest.mark.asyncio
async def test_scan_solution_a_swept_part_is_suppressed_and_the_other_is_not(tmp_path, monkeypatch):
    server, api, site = await _setup_solution(tmp_path, monkeypatch)
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "api-commit", part="api")

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(api if cwd == str(api) else site)
        if argv[:3] == ["git", "rev-parse", "--show-toplevel"]:
            return cwd + "\n"
        if argv[:2] == ["git", "ls-files"]:
            return ""
        if argv[:3] == ["git", "rev-parse", "--verify"]:
            return "api-commit\n" if cwd == str(api) else ""    # only resolves in api's own repo
        if argv[:2] == ["git", "diff"]:
            return ""                                            # a.py unchanged in api
        return ""
    _patch_git(monkeypatch, server, fake_run)

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    parts_shown = {p["part"] for p in res["proposals"]}
    assert parts_shown == {"site"}                # api suppressed, site reported
    assert res["scanned"]["dropped_swept"] == 1


@pytest.mark.asyncio
async def test_scan_solution_a_marker_in_one_part_never_suppresses_the_other(tmp_path, monkeypatch):
    """The exact bug being fixed: before part-keying, one project-wide marker either suppressed both
    parts' identically-shaped finding or (after the safe degrade) neither. Now each part is judged
    against its OWN marker."""
    server, api, site = await _setup_solution(tmp_path, monkeypatch)
    from glyph.improve.sweeps import SweepStore
    store = SweepStore(server.project_dir("p1"))
    store.set_marker("bugfix", "api-commit", part="api")
    store.set_marker("bugfix", "site-commit", part="site")

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(api if cwd == str(api) else site)
        if argv[:3] == ["git", "rev-parse", "--show-toplevel"]:
            return cwd + "\n"
        if argv[:2] == ["git", "ls-files"]:
            return ""
        if argv[:3] == ["git", "rev-parse", "--verify"]:
            return "api-commit\n" if cwd == str(api) else "site-commit\n"
        if argv[:2] == ["git", "diff"]:
            # a.py unchanged in api since api's marker, but CHANGED in site since site's marker —
            # each part's verdict must come from its own commit, not the other's.
            return "" if cwd == str(api) else "a.py\x00"
        return ""
    _patch_git(monkeypatch, server, fake_run)

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    parts_shown = {p["part"] for p in res["proposals"]}
    assert parts_shown == {"site"}                # api suppressed by its own marker, site reported
    assert res["scanned"]["dropped_swept"] == 1


# --- autopilot's own re-scan (refill()) must honor the marker too, or a swept pile comes straight
# back the next time the board empties, which is the exact scenario this feature exists to stop ----

@pytest.mark.asyncio
async def test_autopilot_refill_honors_a_sweep_marker(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    await server.app.state.db.set_autopilot("p1", categories=["bugfix"])
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "cafef00d")

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code)
        got = _toplevel_is_root(argv, code)
        if got is not None:
            return got
        if argv[:3] == ["git", "rev-parse", "--verify"]:
            return "cafef00d\n"
        if argv[:2] == ["git", "diff"]:
            return ""                                     # nothing changed since the marker
        return ""
    _patch_git(monkeypatch, server, fake_run)

    _, _, _, _, _, refill, _, _, _ = server._autopilot_deps("p1", str(code))
    await refill()
    from glyph.knowledge.improve import ProposalStore
    assert ProposalStore(server.project_dir("p1")).load() == []      # suppressed, not resurfaced


@pytest.mark.asyncio
async def test_autopilot_refill_logs_the_suppressed_count(tmp_path, monkeypatch):
    """I5: an unattended shift is exactly where a sweep's suppression matters most — nobody is
    watching the board interactively — so the refill log line is the only window into it."""
    server, code = await _setup(tmp_path, monkeypatch)
    await server.app.state.db.set_autopilot("p1", categories=["bugfix"])
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "cafef00d")

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code)
        got = _toplevel_is_root(argv, code)
        if got is not None:
            return got
        if argv[:3] == ["git", "rev-parse", "--verify"]:
            return "cafef00d\n"
        if argv[:2] == ["git", "diff"]:
            return ""
        return ""
    _patch_git(monkeypatch, server, fake_run)

    _, _, _, _, _, refill, _, _, _ = server._autopilot_deps("p1", str(code))
    await refill()
    lines = [l["text"] for l in server._autopilot_logs.get("p1", [])]
    assert any("suppressed by a sweep marker" in l for l in lines), lines


# =================================================================================================
# Real git repository — no `_run_command`/`_run_command_checked` mock at all. This is the test the
# review asked for: every test above fakes the git plumbing, so nothing in the suite ever ran a
# real `git diff --name-only`, and both C1 (untracked files) and C2 (a scanned root inside a larger
# repo) shipped anyway. These build an actual repo with `git`, sweep it, and assert what a real scan
# reports — ruff runs for real too (backend/.venv has it, same as any other scan.py test).
# =================================================================================================

def _git(*args: str, cwd: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


def _init_repo(root: str) -> str:
    _git("init", "-q", cwd=root)
    _git("config", "user.email", "t@example.com", cwd=root)
    _git("config", "user.name", "t", cwd=root)
    _git("add", "-A", cwd=root)
    _git("commit", "-q", "-m", "init", cwd=root)
    return _git("rev-parse", "HEAD", cwd=root).strip()


@pytest.mark.asyncio
async def test_real_git_reports_a_committed_change_and_suppresses_an_untouched_file(tmp_path, monkeypatch):
    from glyph import server
    code = tmp_path / "code"
    code.mkdir()
    (code / "pyproject.toml").write_text("[tool.ruff]\n")
    (code / "a.py").write_text("import os\n")     # will be touched after the sweep
    (code / "b.py").write_text("import sys\n")    # will be left alone
    marker = _init_repo(str(code))

    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", marker)

    (code / "a.py").write_text("import os\nprint(os)\n")
    _git("add", "-A", cwd=str(code))
    _git("commit", "-q", "-m", "touch a", cwd=str(code))

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    files = {p["source"]["file"] for p in res["proposals"]}
    assert files == {"a.py"}                      # b.py's identical-shaped finding is suppressed
    assert res["scanned"]["dropped_swept"] == 1


@pytest.mark.asyncio
async def test_real_git_reports_an_untracked_file_added_after_the_sweep(tmp_path, monkeypatch):
    """C1, end to end: `git diff --name-only` genuinely never lists an untracked file — this is the
    scenario `test_scan_reports_an_untracked_file_even_though_diff_says_nothing_changed` mocks,
    proven here against the real git binary."""
    from glyph import server
    code = tmp_path / "code"
    code.mkdir()
    (code / "pyproject.toml").write_text("[tool.ruff]\n")
    (code / "a.py").write_text("import os\n")
    marker = _init_repo(str(code))

    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", marker)

    (code / "new_module.py").write_text("import sys\n")   # written after the sweep, never committed

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    files = {p["source"]["file"] for p in res["proposals"]}
    assert "new_module.py" in files                # reported despite `git diff` never seeing it
    assert "a.py" not in files                      # unchanged, tracked file — still suppressed


@pytest.mark.asyncio
async def test_real_git_scanned_root_inside_a_larger_repo(tmp_path, monkeypatch):
    """C2, end to end: the git repository's top level is ABOVE the scanned directory (a monorepo
    part, or a session working_dir one level inside the checkout). Without rebasing, EVERY diffed
    path silently fails to match a finding's root-relative file, and the swept category never
    reports another finding again."""
    from glyph import server
    repo = tmp_path / "repo"
    backend = repo / "backend"
    backend.mkdir(parents=True)
    (repo / "README.md").write_text("top level file\n")
    (backend / "pyproject.toml").write_text("[tool.ruff]\n")
    (backend / "a.py").write_text("import os\n")
    (backend / "b.py").write_text("import sys\n")
    marker = _init_repo(str(repo))

    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(backend))    # rooted at the SUBDIRECTORY
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", marker)

    (backend / "a.py").write_text("import os\nprint(os)\n")
    _git("add", "-A", cwd=str(repo))
    _git("commit", "-q", "-m", "touch backend/a.py", cwd=str(repo))

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    files = {p["source"]["file"] for p in res["proposals"]}
    assert files == {"a.py"}                        # correctly rebased "backend/a.py" -> "a.py"
    assert res["scanned"]["dropped_swept"] == 1      # b.py, untouched, is still suppressed


@pytest.mark.asyncio
async def test_real_git_reports_non_ascii_and_quoted_filenames(tmp_path, monkeypatch):
    """R1: `git diff --name-only`/`git ls-files --others` C-QUOTE any path containing a non-ASCII
    byte, a `"`, or a `\\` — mærke.py comes back as the quoted, octal-escaped literal
    `"m\\303\\246rke.py"`, not the real filename. Adding that verbatim can never match the finding's actual
    (unquoted) `file`, so it is suppressed. Covers a changed+committed non-ASCII file AND an
    untracked one with a literal `"` in its name, both real, both via the real git binary."""
    from glyph import server
    code = tmp_path / "code"
    code.mkdir()
    (code / "pyproject.toml").write_text("[tool.ruff]\n")
    (code / "mærke.py").write_text("import os\n")          # will be touched after the sweep
    (code / "b.py").write_text("import sys\n")             # left alone — stays suppressed
    marker = _init_repo(str(code))

    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", marker)

    (code / "mærke.py").write_text("import os\nprint(os)\n")
    (code / 'quote"file.py').write_text("import sys\n")    # untracked, quote in the name
    _git("add", "mærke.py", cwd=str(code))
    _git("commit", "-q", "-m", "touch mærke.py", cwd=str(code))

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))
    assert res["ok"]
    files = {p["source"]["file"] for p in res["proposals"]}
    assert "mærke.py" in files                    # committed change, non-ASCII — reported
    assert 'quote"file.py' in files                # untracked, quoted — reported
    assert "b.py" not in files                     # untouched — still suppressed


# --- a git spawn failure inside _sweep_changed_files must degrade, not raise -------------------

@pytest.mark.asyncio
async def test_scan_degrades_rather_than_raises_when_git_cannot_be_spawned(tmp_path, monkeypatch):
    """`_sweep_changed_files`'s two rev-parse calls (`--show-toplevel`, `--verify`) must go through
    `_run_command_checked`, not the raising `_run_command` — a SPAWN failure (git missing, a broken
    PATH) has to degrade the marker exactly like a bad ref does. Through `_run_command` it would
    propagate out of `_sweep_changed_files` and out of `improve_scan` itself: an unhandled 500 on
    what should be a normal, if unswept, scan."""
    server, code = await _setup(tmp_path, monkeypatch)
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "cafef00d")

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code)
        raise FileNotFoundError("git: command not found")     # every git call fails to spawn

    async def fake_run_checked(argv, cwd):
        # Mirrors the REAL _run_command_checked's own try/except around subprocess creation —
        # unlike `_checked()` above (which assumes `fake_run` never raises), this test is
        # specifically about the raise/no-raise distinction between the two seams.
        try:
            return True, await fake_run(argv, cwd)
        except Exception:
            return False, ""
    monkeypatch.setattr(server, "_run_command", fake_run)
    monkeypatch.setattr(server, "_run_command_checked", fake_run_checked)

    res = await server.improve_scan("p1", server.ImproveScan(categories=["bugfix"]))   # must not raise
    assert res["ok"]
    assert len(res["proposals"]) == 1          # degraded to "no marker" — reported, not suppressed
    assert res["scanned"]["dropped_swept"] == 0


@pytest.mark.asyncio
async def test_autopilot_refill_does_not_silently_skip_the_whole_scan_when_git_cannot_be_spawned(tmp_path, monkeypatch):
    """The other half of the same bug: refill()'s verifiable-category scan sits inside a
    pre-existing `except Exception: pass`. A raise from `_sweep_changed_files` used to abort BEFORE
    scan_project/scan_solution ever ran, so a fresh, unswept finding went unreported and the feed
    said "nothing new" — fail-quiet, on the one feature whose job is not hiding problems."""
    server, code = await _setup(tmp_path, monkeypatch)
    await server.app.state.db.set_autopilot("p1", categories=["bugfix"])
    from glyph.improve.sweeps import SweepStore
    SweepStore(server.project_dir("p1")).set_marker("bugfix", "cafef00d")

    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return _ruff_finding(code)
        raise FileNotFoundError("git: command not found")

    async def fake_run_checked(argv, cwd):
        try:
            return True, await fake_run(argv, cwd)
        except Exception:
            return False, ""
    monkeypatch.setattr(server, "_run_command", fake_run)
    monkeypatch.setattr(server, "_run_command_checked", fake_run_checked)

    _, _, _, _, _, refill, _, _, _ = server._autopilot_deps("p1", str(code))
    added = await refill()
    assert added == 1
    from glyph.knowledge.improve import ProposalStore
    assert len(ProposalStore(server.project_dir("p1")).load()) == 1
