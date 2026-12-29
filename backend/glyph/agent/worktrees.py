"""Worktree lifecycle for concurrent writing sub-agents (C2 Task 1).

A qualifying turn gives each sub-agent its own git worktree, on its own branch, off the checkout's
HEAD, so several can write at once without stepping on each other or on the person's own uncommitted
work. A worktree holds the checkout's tracked files and its small ignored top-level files — never its
ignored directories, which the sub-agent installs for itself. This module is the lifecycle alone —
qualifying (`branching_blocker`), creating (`prepare`), collecting (`collect`), landing (`land`,
`land_branch`), cleaning up (`discard`) and, on boot, what a crash left behind (`sweep`). It knows nothing about the
engine's turn loop, the delegate tool, or playbooks; Task 2 wires it in and owns those decisions
(when to call `prepare`, what `keep_branch` should be after a given `land` result, and so on).
The one piece of turn state here is `LandingChain`: the order a concurrent turn's branches land in,
handed to each branch's run through a context variable (`set_landing_slot` / `take_landing_slot`).

Every git subprocess runs with `asyncio.create_subprocess_exec` against a fixed `cwd` — no shell
strings, ever — so nothing here can run against the wrong tree by accident.

A landing is built in an integration worktree of Glyph's own (detached at the checkout's HEAD); a
conflict or any failure there is thrown away with that worktree. Only a clean result reaches the
checkout, by `git merge --ff-only`. That fast-forward is NOT atomic: git writes the files, then the
index, then moves the branch, so a held ref lock, a folder it cannot write, a full disk or a kill
part-way leaves the checkout holding part of the landing with HEAD still at the old commit. Nothing
of the person's is lost there (the checks before it proved every path it writes held only what HEAD
has), but the checkout is half-changed. So a landing writes an INTENT (its id, the repository, the
branch, the old and new commit, its paths) under the data directory before the fast-forward and
removes it after. While an intent's landing is unsettled — HEAD still at the old commit and some of
its paths changed — Glyph says so, with the exact commands to settle it by hand, and lands nothing
else into that checkout. It never runs those commands, and never repairs the checkout itself. The
boot sweep never runs anything in the checkout.

Identity: a commit Glyph makes uses whatever identity git already has configured (global or local).
Only when NEITHER is set does it fall back to ``-c user.name=Glyph -c user.email=glyph@localhost``,
and only for that one command — it never writes that fallback into any config file.
"""
from __future__ import annotations

import asyncio
import dataclasses
import inspect
import contextvars
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Worktree:
    """A prepared worktree. `path` is where it lives on disk; `branch` is `glyph/sub/<key>`;
    `base` is the HEAD sha of `repo` it was branched from; `repo` is the person's checkout that
    `prepare` read but never modified (resolved to an absolute path). `copied` are the checkout's
    ignored files `prepare` copied in (`.env`): never committed, whatever the sub-agent does to
    `.gitignore`."""
    path: str
    branch: str
    base: str
    repo: str
    copied: tuple[str, ...] = ()


@dataclass(frozen=True)
class Landed:
    """`land` landed `shas` on the checkout's current branch, in order: cherry-picked in Glyph's
    integration worktree, then fast-forwarded onto the checkout. `landed` are the commits that made
    (a cherry-pick is a NEW commit, so these — not `shas` — are what the person's history now
    holds), and `onto` is that branch's name.
    `already` are the branch's commits whose change was ALREADY on the checkout (two sub-agents
    made the same fix): nothing new was made for them, and they count as landed."""
    shas: list[str]
    landed: list[str] = field(default_factory=list)
    onto: str = ""
    already: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Conflict:
    """`land` hit a conflict in its integration worktree: the checkout was never touched.
    `files` are the paths that conflicted; `branch` still holds the commits that did not land;
    `onto` is the checkout's branch it was to land on. `in_repo` and `landed_before` are set only
    by `land_all` for a copy of several repositories (see `describe_not_landed`)."""
    files: list[str]
    branch: str
    onto: str = field(default="", compare=False)
    in_repo: str = field(default="", compare=False)
    landed_before: str = field(default="", compare=False)


@dataclass(frozen=True)
class Blocked:
    """The branch did not land, and the checkout was never touched. Not a conflict — each `kind` has
    its own cause, wording and remedy:

    - "untracked":  the landing would add, delete or change the type of a path where the checkout
      has an untracked or ignored file — at the path, above it, or inside a folder the branch
      replaces (`files`). Git keeps no copy of those, and counts ignored ones as expendable.
    - "symlink":    the branch adds a symbolic link (`files`). Glyph does not land those.
    - "dirty":      tracked files of the checkout have uncommitted changes (`files`).
    - "busy":       another git process holds the repository (`index.lock`). Retryable.
    - "detached":   the checkout is not on a branch.
    - "inprogress": the checkout is in the middle of a merge, cherry-pick, revert, rebase or bisect
      (`detail` names it).
    - "moved":      the checkout's HEAD moved while the landing was being built (a commit, a reset).
    - "switched":   the checkout is on another branch than the one it was to land on
      (`detail` = "<expected> → <now>").
    - "merge":      the branch holds a merge commit, which a cherry-pick cannot land.
    - "submodule":  the landing adds, deletes or changes a submodule (a gitlink), or a path at or
      under one (`files`). Glyph does not land those.
    - "hidden":     tracked files the landing changes hold local edits git is told to ignore
      (skip-worktree or assume-unchanged) (`files`).
    - "git":        git refused for another reason; `detail` is what it said.

    Two kinds are about a fast-forward that did not finish (`_unsettled`). The checkout then holds
    part of a landing; `commands` are what the person can run by hand to settle it (Glyph never
    runs them), and `landing` is that landing's id:
    - "interrupted": this branch's landing stopped part-way (`files` = its paths that differ from
      the old commit).
    - "unfinished":  an EARLIER landing of another branch (`detail`) into this checkout stopped
      part-way and is not settled; nothing lands on top of it until it is.

    In a copy of several repositories (`land_all`), `in_repo` names the repository that refused,
    and `landed_before` the ones that had already landed when a fast-forward failed part-way.
    They are fields of their own, not part of `detail`: several kinds read `detail` as data.
    """
    kind: str
    files: list[str]
    branch: str
    detail: str = ""
    onto: str = field(default="", compare=False)
    commands: tuple[str, ...] = field(default=(), compare=False)
    landing: str = field(default="", compare=False)
    in_repo: str = field(default="", compare=False)
    landed_before: str = field(default="", compare=False)


@dataclass(frozen=True)
class Nothing:
    """There was nothing to land — the worktree's branch has no commits since its base."""


def describe_landed(out: Landed) -> str:
    """The line a landing's result ends with: `Landed on <branch>: <n> commit(s) <8-char shas>`,
    or — when every change was already there — that it was, and nothing new was made."""
    onto = out.onto or "the current branch"
    if not out.landed:
        return f"Already on {onto}: the same change had landed before it; nothing new to land"
    line = f"Landed on {onto}: {len(out.landed)} commit(s) {' '.join(x[:8] for x in out.landed)}"
    if out.already:
        line += f" ({len(out.already)} already there)"
    return line


def describe_not_landed(out: "Conflict | Blocked") -> str:
    """Why a branch did not land, as the clause after "did not land — ". In a copy of several
    repositories it starts "in <repository>: " and, when a fast-forward failed after others had
    landed, ends "(already landed: <repositories>)"."""
    line = _why_not_landed(out)
    if out.in_repo:
        line = f"in {out.in_repo}: {line}"
    if out.landed_before:
        line += f" (already landed: {out.landed_before})"
    return line


def _why_not_landed(out: "Conflict | Blocked") -> str:
    files = ", ".join(out.files)
    if isinstance(out, Conflict):
        return f"it conflicts with earlier work in {files or 'the same files'}"
    kind, detail = out.kind, (out.detail or "").strip()
    if kind == "untracked":
        return (f"it would overwrite files in your checkout that git does not track: "
                f"{files or detail or 'unknown'}")
    if kind == "symlink":
        return f"it adds a symbolic link ({files}), which Glyph does not land"
    if kind == "dirty":
        return (f"your checkout has uncommitted changes in {files or 'tracked files'}; commit or "
                f"stash them, then try again")
    if kind == "busy":
        return "another git process was using the repository; try again when it has finished"
    if kind == "detached":
        return "the checkout is not on a branch (detached HEAD)"
    if kind == "inprogress":
        return (f"your checkout is in the middle of a {detail or 'git operation'}; finish it, "
                f"then try again")
    if kind == "moved":
        return ("your checkout's HEAD moved while it was being landed (a commit or a reset); "
                "nothing was changed — try again to land it on top")
    if kind == "switched":
        was, _, now = detail.partition(" → ")
        return (f"your checkout is on branch {now or 'another branch'}, not {was or 'the one'} "
                f"it was to land on; nothing was changed — switch back to {was or 'that branch'} "
                f"and try again")
    if kind == "merge":
        return "it contains a merge commit, which Glyph cannot land by cherry-pick"
    if kind == "submodule":
        return f"it changes a submodule ({files}), which Glyph does not land"
    if kind == "hidden":
        return (f"your checkout has local edits git is told to ignore (skip-worktree or "
                f"assume-unchanged) in {files}; landing would overwrite them")
    if kind == "interrupted":
        return (f"its landing onto {out.onto or 'your branch'} was interrupted part-way"
                f"{f' ({detail.splitlines()[0]})' if detail else ''}: {files or 'some files'} "
                f"hold part of it. Glyph will not repair that itself — the commands to put those "
                f"files back, and then land it, are shown")
    if kind == "unfinished":
        return (f"an earlier landing of {detail or 'another branch'} into this checkout was "
                f"interrupted part-way and is not settled ({files or 'some files'} hold part of "
                f"it) — run the commands shown to settle it, then try again")
    return f"git refused: {detail.splitlines()[0] if detail else 'no reason given'}"


# ---------------------------------------------------------------------------
# git subprocess helper
# ---------------------------------------------------------------------------

async def _git(*args: str, cwd: str, stdin: str | bytes | None = None,
               detach: bool = False) -> tuple[int, str, str]:
    """Run `git <args>` in `cwd`, asynchronously, with no shell involved. Returns
    (returncode, stdout, stderr), decoded leniently — callers judge success by returncode, never by
    parsing stderr text. `stdin` is fed to it; `detach` starts it in its own session, so a signal
    to the server's process group (a Ctrl-C in its terminal) does not cut it off half-way."""
    proc = await asyncio.create_subprocess_exec(
        "git", *args, cwd=cwd,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=detach,
    )
    data = stdin.encode("utf-8", "surrogateescape") if isinstance(stdin, str) else stdin
    out, err = await proc.communicate(data)
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


#: `-c core.hooksPath=<nothing>`: git in Glyph's own worktrees runs none of the person's hooks —
#: `worktree add`, the integration's cherry-picks and collect's commit. A `post-checkout` that exits
#: non-zero (LFS hooks without git-lfs installed) failed every prepare and every landing as "git
#: refused", and a `prepare-commit-msg` demanding a ticket id failed every collect. (The person's own
#: fast-forward in their checkout still runs their hooks.)
_NO_HOOKS = ("-c", f"core.hooksPath={os.devnull}")


async def _has_identity(repo: str) -> bool:
    code, out, _ = await _git("config", "user.email", cwd=repo)
    return code == 0 and out.strip() != ""


async def _commit_args(repo: str) -> list[str]:
    """The `-c` prefix a commit made BY Glyph in `repo` needs: none when git already resolves an
    identity there (global or local config), else Glyph's own fallback for that command alone."""
    if await _has_identity(repo):
        return []
    return ["-c", "user.name=Glyph", "-c", "user.email=glyph@localhost"]


# ---------------------------------------------------------------------------
# Qualifying (sync — a quick local gate, never awaited by callers that just want a yes/no)
# ---------------------------------------------------------------------------

def _is_glyph_meta(path: str) -> bool:
    """Whether `path` (from git porcelain output) is Glyph's own per-repo metadata folder."""
    p = (path or "").strip().strip('"').replace("\\", "/")
    return p == ".glyph" or p.startswith(".glyph/")


def _non_glyph_porcelain(porcelain: str) -> list[str]:
    """Paths from `git status --porcelain` excluding `.glyph/` metadata (e.g. Living Plan files
    updated mid-run by the `plan` tool, which must never block worktree branching or landing)."""
    out: list[str] = []
    for ln in (porcelain or "").splitlines():
        if len(ln) < 4:
            continue
        p = ln[3:]
        if " -> " in p:
            p = p.split(" -> ", 1)[1]
        if not _is_glyph_meta(p):
            out.append(p)
    return out


def branching_blocker(work_dir: str, part_roots: list[str]) -> str | None:
    """`None` when branching may be used for this turn's `work_dir`; else a one-line reason:
    "not a git repo", "the working tree has uncommitted changes", "more than one repository", or
    "detached HEAD"."""
    if len([r for r in (part_roots or []) if r]) > 1:
        return "more than one repository"

    if not work_dir or not os.path.isdir(work_dir):
        return "not a git repo"

    try:
        inside = subprocess.run(
            ["git", "-C", work_dir, "rev-parse", "--is-inside-work-tree"],
            capture_output=True, text=True,
        )
    except OSError:
        return "not a git repo"
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return "not a git repo"

    branch = subprocess.run(
        ["git", "-C", work_dir, "symbolic-ref", "-q", "--short", "HEAD"],
        capture_output=True, text=True,
    )
    if branch.returncode != 0:
        return "detached HEAD"

    status = subprocess.run(
        ["git", "-C", work_dir, "status", "--porcelain"],
        capture_output=True, text=True,
    )
    if status.returncode != 0:
        return "not a git repo"
    if _non_glyph_porcelain(status.stdout):
        return "the working tree has uncommitted changes"

    return None


def _toplevel(path: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", path, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True)
    except OSError:
        return None
    top = out.stdout.strip()
    return os.path.realpath(top) if out.returncode == 0 and top else None


def _repos_of(work_dir: str, repos: list[str]) -> list[str]:
    """The repositories a copy holds: the project's repositories that are git toplevels, else the
    toplevel `work_dir` sits in. Real paths, no duplicates, in the order given."""
    tops = [t for t in (_toplevel(r) for r in (repos or []) if r and os.path.isdir(r)) if t]
    if not tops and work_dir and os.path.isdir(work_dir):
        t = _toplevel(work_dir)
        tops = [t] if t else []
    return list(dict.fromkeys(tops))


def layout_root(work_dir: str, repos: list[str]) -> str:
    """The nearest folder holding every repository of the copy and the session's working folder."""
    tops = _repos_of(work_dir, repos)
    paths = tops + ([os.path.realpath(work_dir)] if work_dir else [])
    return os.path.commonpath(paths) if paths else ""


def copy_blocker(work_dir: str, repos: list[str]) -> str | None:
    """None when every task of a plan run can work in a copy of the project; else why not, in one
    line that names what was seen. Local and synchronous, like branching_blocker."""
    tops = _repos_of(work_dir, repos)
    if not tops:
        return "not a git repository"
    for t in tops:
        for o in tops:
            if o != t and (t + os.sep).startswith(o + os.sep):
                return f"the repository {t} is inside another one ({o})"
    for t in tops:
        name = os.path.basename(t)
        br = subprocess.run(["git", "-C", t, "symbolic-ref", "-q", "--short", "HEAD"],
                            capture_output=True, text=True)
        if br.returncode != 0:
            return f"{name} is on a detached HEAD"
        st = subprocess.run(["git", "-C", t, "status", "--porcelain"], capture_output=True, text=True)
        if st.returncode != 0:
            return f"{name} could not be read by git"
        if _non_glyph_porcelain(st.stdout):
            return f"{name} has uncommitted changes"
    root = layout_root(work_dir, repos)
    if root and root not in tops:
        stray = []
        for entry in sorted(os.listdir(root)):
            if entry.startswith("."):
                continue
            full = os.path.realpath(os.path.join(root, entry))
            if any(full == t or (t + os.sep).startswith(full + os.sep) for t in tops):
                continue
            stray.append(entry)
        if stray:
            shown = ", ".join(stray[:5]) + (f" and {len(stray) - 5} more" if len(stray) > 5 else "")
            return f"{root} holds files outside every repository ({shown})"
    return None


# ---------------------------------------------------------------------------
# prepare
# ---------------------------------------------------------------------------

def _folds_case(repo: str) -> bool:
    """Whether the filesystem `repo` lives on folds case (the macOS and Windows defaults): does its
    `.git` answer to `.GIT`? A read-only probe. There, two spellings are one file, so paths must be
    compared case-folded; on a case-sensitive one they are two files, and git writing one never
    touches the other."""
    try:
        return os.path.samefile(os.path.join(repo, ".git"), os.path.join(repo, ".GIT"))
    except OSError:
        return False


def _repo_key(repo: str) -> str:
    """A short, filesystem-safe, stable identifier for the checkout `repo`, distinct across
    repositories sharing one data directory: one key per checkout, derived only from its real path
    (links resolved), case-folded where the filesystem folds case — `…/r` and `…/R` there are one
    checkout, and got two keys."""
    real = os.path.realpath(repo)
    if _folds_case(real):
        real = real.casefold()
    digest = hashlib.sha256(real.encode("utf-8")).hexdigest()[:12]
    base = Path(real).name or "repo"
    safe = "".join(c if (c.isalnum() or c in "-_.") else "-" for c in base)
    return f"{safe}-{digest}"


#: The largest ignored top-level FILE copied into a worktree (`.env`, a local config). Ignored
#: DIRECTORIES are never linked or copied: a link to `node_modules/` is a file to git, so a
#: `node_modules/` pattern does not ignore it — it was committed, and landing it replaced the
#: person's real directory with a link to itself. And a linked `.venv` imports the checkout's code,
#: so a branch's own tests tested the wrong tree.
MAX_COPIED_FILE = 1 << 20


async def _copy_ignored_files(repo: str, wt_path: Path) -> list[str]:
    """Copy each top-level ignored FILE of `repo` (up to `MAX_COPIED_FILE`) into `wt_path`, so
    machine-local config (.env) is there, and return their names. Directories are left out (see
    `MAX_COPIED_FILE`); the sub-agent installs what it needs in its own worktree."""
    copied: list[str] = []
    code, out, _ = await _git(
        "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", cwd=repo,
    )
    if code != 0:
        return copied
    for line in out.splitlines():
        entry = line.strip()
        if not entry or entry.endswith("/") or "/" in entry:
            continue                       # a directory, or not top-level
        if entry in (".git", ".glyph"):
            continue
        src = Path(repo) / entry
        dst = wt_path / entry
        try:
            if not src.is_file() or src.stat().st_size > MAX_COPIED_FILE:
                continue
            if dst.exists() or dst.is_symlink():
                continue
            shutil.copy2(src, dst)
            copied.append(entry)
        except OSError:
            pass    # best-effort: a missing/unreadable ignored file must not fail prepare()
    return copied


# ---------------------------------------------------------------------------
# liveness — which of Glyph's worktrees a running process still holds
# ---------------------------------------------------------------------------

try:
    import fcntl as _fcntl
except ImportError:                                   # pragma: no cover — no flock on this system
    _fcntl = None

#: The fd of the lock this process holds for each of its live worktrees, by worktree path.
_live: dict[str, int] = {}


#: The shape `_repo_key` gives a folder under `<data>/worktrees`: a name, then 12 hex.
_REPO_KEY_SHAPE = re.compile(r"^.+-[0-9a-f]{12}$")


def _in_worktrees(p: Path) -> bool:
    """Whether `p` has the shape of `<data>/worktrees/<repo-key>/<name>`."""
    return p.parent.parent.name == "worktrees" and bool(_REPO_KEY_SHAPE.match(p.parent.name))


def _copy_place(wt_path: str) -> "tuple[Path, str, str] | None":
    """`(<data>/copies, key, rel)` for a worktree of a copy at `<data>/copies/<key>/<rel>` — rel
    "." when the worktree IS the copy's root (a one-repository copy) — else None. The nearest
    folder named `copies` decides, so a data dir that itself sits under one still works; a path
    shaped like `<data>/worktrees/<repo-key>/<name>` is never a copy's."""
    p = Path(wt_path)
    if _in_worktrees(p):
        return None
    for up in (p, *p.parents):
        if up.parent.name == "copies" and _KEY.match(up.name):
            return up.parent, up.name, p.relative_to(up).as_posix()
    return None


def _rel_name(rel: str) -> str:
    """A copy worktree's `rel` as one file name, reversibly ("." included)."""
    return "%2E" if rel == "." else quote(rel, safe="")


def _lock_path(wt_path: str) -> Path:
    """`<data>/worktrees.live/<repo-key>/<name>.lock` for `<data>/worktrees/<repo-key>/<name>`, and
    `<data>/copies.live/<key>/<rel>.lock` for a copy's `<data>/copies/<key>/<rel>`: beside the
    worktrees, never among them."""
    p = Path(wt_path)
    place = _copy_place(wt_path)
    if place is not None:
        copies, key, rel = place
        return copies.parent / "copies.live" / key / f"{_rel_name(rel)}.lock"
    return p.parent.parent.parent / "worktrees.live" / p.parent.name / f"{p.name}.lock"


def _hold(wt_path: str, note: dict | None = None) -> None:
    """Mark `wt_path` live until `_release`, or until this process ends: an exclusive `flock` on its
    lock file. A process that dies lets go of it by itself — which is how the boot sweep tells a
    crashed run's worktree from a live one, whichever Glyph holds it. Best-effort: without flock,
    or on any OS error, nothing is held (the worktree is then only as safe as before)."""
    if _fcntl is None or wt_path in _live:
        return
    lp = _lock_path(wt_path)
    try:
        lp.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lp, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return
    try:
        _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return
    _live[wt_path] = fd
    if note is not None:
        _write_note(wt_path, note)


def _write_note(wt_path: str, note: dict) -> None:
    """What the sweep needs to know about a worktree it finds after a crash (the copied files),
    kept in its lock file."""
    fd = _live.get(wt_path)
    if fd is None:
        return
    try:
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps(note).encode(), 0)
    except OSError:
        pass


def _read_note(wt_path: str) -> dict:
    try:
        data = json.loads(_lock_path(wt_path).read_text() or "{}")
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _release(wt_path: str) -> None:
    """`wt_path` is gone: drop its lock and its lock file."""
    fd = _live.pop(wt_path, None)
    if fd is None:
        return
    try:
        os.unlink(_lock_path(wt_path))               # while still held: no one can claim it first
    except OSError:
        pass
    os.close(fd)


def _drop_liveness() -> None:
    """Let go of every lock this process holds, cleaning nothing up — exactly what this process
    ending does. Tests use it to stand for a crash."""
    for fd in _live.values():
        try:
            os.close(fd)
        except OSError:
            pass
    _live.clear()


def _claim(wt_path: str) -> int | None:
    """The sweep's question: does any live process hold `wt_path`? None when one does (this one
    included). Otherwise the sweep now holds it, and gets the fd to hand to `_unclaim` (-1 when
    there is no flock here)."""
    if _fcntl is None:
        return -1
    if wt_path in _live:
        return None
    lp = _lock_path(wt_path)
    try:
        lp.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lp, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return -1
    try:
        _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def _unclaim(wt_path: str, fd: int) -> None:
    if fd < 0:
        return
    try:
        os.unlink(_lock_path(wt_path))
    except OSError:
        pass
    os.close(fd)


#: What a `prepare` key may be. It names a directory and a git ref component, so nothing that can
#: climb out of either (`/`, `..`, a dot), and nothing a ref refuses.
_KEY = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


async def _to_the_end(coro):
    """Run `coro` to its end whatever cancels the caller; return its result, then pass on any
    cancel that arrived meanwhile."""
    step = asyncio.ensure_future(coro)
    again = False
    while not step.done():
        try:
            await asyncio.shield(step)
        except asyncio.CancelledError:
            again = True
    if again:
        if not step.cancelled() and step.exception() is None:
            return step.result(), True
        raise asyncio.CancelledError
    return step.result(), False


async def prepare(repo: str, key: str, data_dir: Path, at: Path | None = None,
                  note: dict | None = None) -> Worktree:
    """Create a worktree for `repo` at `<data_dir>/worktrees/<repo-key>/<key>`, on a fresh branch
    `glyph/sub/<key>` off `repo`'s current HEAD, with ignored top-level FILES copied in.
    `key` is the caller's delegation id — it names the branch and the worktree directory, so it
    must be stable and unique per sub-agent, and match `^[A-Za-z0-9_-]{1,64}$` (else ValueError).

    All or nothing, whatever cancels it: a Stop that lands while git is still checking out the
    worktree waits for that to finish, removes the worktree and its branch, and is then passed on.
    Left there, both sat in the person's repository with nothing naming them, and the branch could
    not be deleted while the worktree held it.

    `at`, when given, is where the worktree goes instead (a copy of the project puts each of its
    repositories there); `note` is added to what the sweep is told about it."""
    if not isinstance(key, str) or not _KEY.match(key):
        raise ValueError(f"prepare: key must match {_KEY.pattern}, got {key!r}")
    wt, cancelled = await _to_the_end(_prepare(repo, key, data_dir, at=at, note=note))
    if cancelled:
        await _to_the_end(discard(wt, keep_branch=False))
        raise asyncio.CancelledError
    return wt


async def _prepare(repo: str, key: str, data_dir: Path, at: Path | None = None,
                   note: dict | None = None) -> Worktree:
    repo_abs = str(Path(repo).resolve())
    extra = dict(note or {})

    code, head, err = await _git("rev-parse", "HEAD", cwd=repo_abs)
    if code != 0:
        raise RuntimeError(f"prepare: cannot resolve HEAD of {repo!r}: {err.strip()}")
    head = head.strip()

    wt_path = (Path(at) if at is not None
               else Path(data_dir) / "worktrees" / _repo_key(repo_abs) / key)
    wt_path.parent.mkdir(parents=True, exist_ok=True)
    if wt_path.exists():
        shutil.rmtree(wt_path)

    branch = f"glyph/sub/{key}"
    # Best-effort cleanup of a stale branch/worktree left by an interrupted previous attempt with
    # the same key (a crash between prepare() and discard()) — start clean rather than fail.
    await _forget(repo_abs, str(wt_path))
    await _git("branch", "-D", branch, cwd=repo_abs)

    # Live from before it exists: the sweep never takes it. The note names the repository, so a
    # sweep after a crash can find the registration even when the folder is gone.
    _hold(str(wt_path), {"repo": repo_abs, **extra})
    code, _, err = await _git(
        *_NO_HOOKS, "worktree", "add", "-b", branch, str(wt_path), head, cwd=repo_abs,
    )
    wt = Worktree(path=str(wt_path), branch=branch, base=head, repo=repo_abs)
    if code != 0:
        await discard(wt, keep_branch=False)     # whatever half of it git made
        raise RuntimeError(f"prepare: git worktree add failed: {err.strip()}")
    try:
        copied = list(await _copy_ignored_files(repo_abs, wt_path) or ())
    except BaseException:
        await discard(wt, keep_branch=False)
        raise
    _write_note(str(wt_path), {"repo": repo_abs, "copied": copied, **extra})
    return Worktree(path=wt.path, branch=branch, base=head, repo=repo_abs, copied=tuple(copied))


# ---------------------------------------------------------------------------
# collect
# ---------------------------------------------------------------------------

async def _range(repo: str, base: str, branch: str) -> list[str]:
    code, out, _ = await _git("rev-list", "--reverse", f"{base}..{branch}", cwd=repo)
    if code != 0 or not out.strip():
        return []
    return out.split()


async def _commits_since_base(wt: Worktree) -> list[str]:
    return await _range(wt.path, wt.base, wt.branch)


#: Ignored folders a package manager installs a project's dependencies INTO, inside the project.
#: A plan leaf on a branch that made one in its worktree ran an install there; the same command is
#: run again in the checkout once its work lands (engine), because that is where its work is judged.
DEPENDENCY_DIRS = frozenset({"node_modules", ".venv", "venv", "vendor", "bower_components", "Pods"})

#: Manifests of package managers that install INTO the project (one of `DEPENDENCY_DIRS`). A landed
#: change to one with no install seen in the worktree means the checkout may lack what the work
#: needs. Go and Cargo are absent on purpose: their dependencies live outside the project.
DEPENDENCY_MANIFESTS = frozenset({
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
    "pyproject.toml", "poetry.lock", "uv.lock", "Pipfile", "Pipfile.lock", "setup.py", "setup.cfg",
    "composer.json", "composer.lock", "Gemfile", "Gemfile.lock", "Podfile", "Podfile.lock",
    "bower.json"})


def is_dependency_manifest(path: str) -> bool:
    name = (path or "").replace("\\", "/").rsplit("/", 1)[-1]
    return name in DEPENDENCY_MANIFESTS or (name.startswith("requirements") and name.endswith(".txt"))


async def dependency_dirs(path: str) -> set[str]:
    """The ignored dependency folders (`DEPENDENCY_DIRS`) present in the worktree or checkout at
    `path`, as paths relative to it ending in "/". Read-only; an empty set on any git error."""
    code, out, _ = await _git("status", "--porcelain", "--ignored", "-z", cwd=path)
    if code != 0:
        return set()
    found = set()
    for entry in out.split("\0"):
        if not entry.startswith("!! ") or not entry.endswith("/"):
            continue
        rel = entry[3:]
        if rel.rstrip("/").rsplit("/", 1)[-1] in DEPENDENCY_DIRS:
            found.add(rel)
    return found


#: Folders a sub-agent makes to RUN things — the preamble tells it to install what it needs in its
#: worktree — and never its work. Left out of Glyph's commit unless the repository already tracks
#: something in them: committed, a virtualenv's links refused the whole landing.
_TOOL_DIRS = (".venv", "node_modules", ".glyph")


async def _left_out(path: str, copied) -> list[str]:
    """The `:(exclude)` pathspecs for Glyph's commit in the worktree at `path`: the files `prepare`
    copied in (a `.env` the sub-agent's own `.gitignore` edit exposed is still never committed),
    and each of `_TOOL_DIRS` the repository does not track anything in."""
    out = [f":(exclude,literal){name}" for name in copied or ()]
    for name in _TOOL_DIRS:
        code, listed, _ = await _git("ls-files", "--", f":(glob)**/{name}/**", cwd=path)
        if code == 0 and not listed.strip():
            out.append(f":(exclude,glob)**/{name}/**")
    return out


async def _commit_leftovers(path: str, message: str, trailer: str, copied=()) -> bool:
    """Commit what is uncommitted in the worktree at `path` (subject `message`, `trailer` as a
    footer), leaving out `_left_out`. False when there was nothing of that to commit."""
    code, status, _ = await _git("status", "--porcelain", cwd=path)
    if code != 0 or not status.strip():
        return False
    # A sparse checkout's worktree inherits its cone, and a plain `add -A` skips what the sub-agent
    # wrote outside it: the work was dropped and the row said Landed. `--sparse` stages it (and,
    # tried, never stages the absent out-of-cone files as deletions).
    _, sparse, _ = await _git("config", "--bool", "core.sparseCheckout", cwd=path)
    wide = ("--sparse",) if sparse.strip() == "true" else ()
    await _git("add", "-A", *wide, "--", ".", *(await _left_out(path, copied)), cwd=path)
    if copied:          # staged by the sub-agent itself (`git add -f`): still not Glyph's to commit
        await _git("--literal-pathspecs", "reset", "-q", "--", *copied, cwd=path)
    staged, _, _ = await _git("diff", "--cached", "--quiet", cwd=path)
    if staged == 0:
        return False                         # only what is left out
    commit_args = await _commit_args(path)
    # `message` is the task's first line, in whatever language it was written; the commit is English.
    from glyph.tools.english_check import english_subject
    message = english_subject(message, "Sub-agent work")
    full_message = f"{message}\n\n{trailer}" if trailer else message
    from glyph.github.coauthor import with_trailer
    full_message = with_trailer(full_message)        # the bot account named beside the author
    code2, _, err2 = await _git(
        *_NO_HOOKS, *commit_args, "commit", "-m", full_message, "--no-verify", cwd=path,
    )
    if code2 != 0:
        raise RuntimeError(f"collect: commit failed: {err2.strip()}")
    return True


async def collect(wt: Worktree, message: str, trailer: str) -> list[str]:
    """Commit whatever the sub-agent left uncommitted in `wt` (subject `message`, with `trailer`
    appended as a footer), then return every commit sha on `wt.branch` since `wt.base`, oldest
    first. `[]` means the sub-agent produced no work at all — nothing to commit and nothing it had
    already committed itself. The files `prepare` copied in and the sub-agent's installs are never
    part of Glyph's commit (`_left_out`)."""
    await _commit_leftovers(wt.path, message, trailer, wt.copied)
    return await _commits_since_base(wt)


# ---------------------------------------------------------------------------
# land
# ---------------------------------------------------------------------------

async def _conflicted_files(repo: str) -> list[str]:
    code, out, _ = await _git("diff", "--name-only", "--diff-filter=U", cwd=repo)
    if code != 0 or not out.strip():
        return []
    return out.split()


async def _git_path(repo: str, name: str) -> Path:
    """Where `name` (index.lock, CHERRY_PICK_HEAD, …) lives in `repo`'s git dir."""
    _, out, _ = await _git("rev-parse", "--git-path", name, cwd=repo)
    p = Path(out.strip() or name)
    return p if p.is_absolute() else Path(repo) / p


@dataclass(frozen=True)
class _Row:
    """One path that differs between two commits. An absent side has mode "000000"."""
    status: str
    old_mode: str
    new_mode: str
    old_sha: str
    new_sha: str
    path: str


_ABSENT = "000000"
_GITLINK = "160000"
_LINK = "120000"


def _parse_raw(out: str) -> list[_Row]:
    """`git diff-tree/diff-index -r -z` raw output (never with renames) as rows."""
    parts = out.split("\0")
    rows, i = [], 0
    while i < len(parts) - 1:
        head = parts[i].strip()
        if head.startswith(":"):
            fields = head[1:].split()
            if len(fields) >= 5:
                rows.append(_Row(fields[4][:1], fields[0], fields[1], fields[2], fields[3],
                                 parts[i + 1]))
            i += 2
        else:
            i += 1
    return rows


async def _changes(repo: str, old: str, new: str) -> list[_Row]:
    """Every path that differs between commits `old` and `new`, each side as it is. Never with
    rename detection: a rename is read as a delete and an add, so the path it moves ONTO is checked
    like any other (with renames, a rename onto the person's ignored file was never looked at, and
    the landing overwrote it)."""
    _, out, _ = await _git("diff-tree", "-r", "-z", "--no-renames", old, new, cwd=repo)
    return _parse_raw(out)


#: A git operation the person may be in the middle of, by the file that says so in the git dir.
_OPERATIONS = (("MERGE_HEAD", "merge"), ("CHERRY_PICK_HEAD", "cherry-pick"),
               ("REVERT_HEAD", "revert"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase"),
               ("sequencer", "cherry-pick or revert"), ("BISECT_LOG", "bisect"))


async def _operation(repo: str) -> str:
    for name, what in _OPERATIONS:
        if (await _git_path(repo, name)).exists():
            return what
    return ""


async def _checkout_now(repo: str, branch: str) -> "Blocked | tuple[str, str, str]":
    """The checkout as it is now — (symbolic ref, branch name, HEAD sha) — or why nothing may land
    on it: another git holds its index, it is not on a branch, it is in the middle of an
    operation, or tracked files have changes. Only reads."""
    if (await _git_path(repo, "index.lock")).exists():
        return Blocked("busy", [], branch, "index.lock exists")
    code, ref, _ = await _git("symbolic-ref", "-q", "HEAD", cwd=repo)
    if code != 0:
        return Blocked("detached", [], branch)
    ref = ref.strip()
    name = ref.removeprefix("refs/heads/")
    # Another git updating the branch (or a stale lock one left): the fast-forward would write the
    # files and the index, then fail to move the branch — half a landing.
    for lock in ("HEAD.lock", f"{ref}.lock"):
        if (await _git_path(repo, lock)).exists():
            return Blocked("busy", [], branch, f"{lock} exists", onto=name)
    code, head, err = await _git("rev-parse", "HEAD", cwd=repo)
    if code != 0:
        return Blocked("git", [], branch, err.strip(), onto=name)
    op = await _operation(repo)
    if op:
        return Blocked("inprogress", [], branch, op, onto=name)
    code, dirty, err = await _git("status", "--porcelain", "--untracked-files=no", cwd=repo)
    if code != 0:
        return Blocked("busy" if "index.lock" in err else "git", [], branch, err.strip(), onto=name)
    dirty_paths = _non_glyph_porcelain(dirty)
    if dirty_paths:
        return Blocked("dirty", dirty_paths, branch, onto=name)
    return ref, name, head.strip()


def _holds_untracked(repo: str, actual: str, tracked: set[str], key) -> bool:
    """Whether the real folder `actual` holds anything — a file or a link, at any depth — that is
    not a tracked path. Decided from the filesystem, not a pathspec: a pathspec is case-sensitive
    and never descends into a submodule, so both hid the person's data. Links are not followed."""
    for root, dirs, names in os.walk(os.path.join(repo, actual)):
        for n in names + [d for d in dirs if os.path.islink(os.path.join(root, d))]:
            rel = os.path.relpath(os.path.join(root, n), repo).replace(os.sep, "/")
            if key(rel) not in tracked:
                return True
    return False


async def _in_the_way(repo: str, rows: list[_Row]) -> list[str]:
    """The paths where a fast-forward over `rows` would overwrite or delete something git keeps no
    copy of: an untracked or ignored file (or link) at a path the landing adds, deletes or changes;
    one at a folder above such a path (a file the landing must turn into a folder); and a folder
    the landing turns into a file that holds any untracked or ignored file. Git counts ignored
    files as expendable, so it would not refuse any of these itself. Every folder above a path the
    landing DELETES counts too: a link there (the person's folder moved elsewhere and linked back)
    leads outside the checkout.

    Where the filesystem folds case (`_folds_case`), names that differ only in case are the same
    path: an ignored `Build/` is in the way of a file `build` (the filesystem finds one for the
    other), and a tracked `Readme.md` is not in the way of the `README.md` it is renamed to."""
    key = str.casefold if _folds_case(repo) else str
    _, listed, _ = await _git("ls-files", "-z", cwd=repo)
    tracked = {key(p) for p in listed.split("\0") if p}
    changed = {r.path for r in rows}
    candidates = set(changed)
    for path in changed:
        parts = path.split("/")
        candidates.update("/".join(parts[:n]) for n in range(1, len(parts)))
    found: list[str] = []
    for path in sorted(candidates):
        full = os.path.join(repo, path)
        if not os.path.lexists(full):
            continue
        if os.path.isdir(full) and not os.path.islink(full):
            # A folder here. Where the landing puts a file (or nothing) in its place, anything
            # untracked or ignored in it would go; one a path only goes through is fine.
            if path in changed and _holds_untracked(repo, path, tracked, key):
                found.append(path)
            continue
        if key(path) not in tracked:
            found.append(path)
    return sorted(set(found))


def _gitlinks(rows: list[_Row]) -> list[str]:
    """The paths of `rows` that are or replace a submodule (a gitlink). A pathspec never descends
    into one, so no check here can see the person's files inside it; such a landing is refused
    whole. (A path UNDER a gitlink cannot differ without the gitlink itself being a row — one tree
    cannot hold both — and a gitlink staged but not committed is a tracked change, refused as such.)"""
    return sorted(r.path for r in rows if _GITLINK in (r.old_mode, r.new_mode))


async def _hash_files(repo: str, paths: list[str]) -> dict[str, str]:
    """The blob each regular file at `paths` would be if added now (git's own clean filters and
    line endings applied, by path). A path that cannot be read is left out."""
    shas: dict[str, str] = {}
    plain = [p for p in paths if "\n" not in p]
    if plain:
        code, out, _ = await _git("hash-object", "--stdin-paths", cwd=repo,
                                  stdin="\n".join(plain) + "\n")
        got = out.split()
        if code == 0 and len(got) == len(plain):
            shas.update(zip(plain, got))
    for p in paths:
        if p not in shas:
            code, out, _ = await _git("hash-object", "--path", p, "--", p, cwd=repo)
            if code == 0 and out.strip():
                shas[p] = out.strip()
    return shas


async def _hidden_edits(repo: str, rows: list[_Row]) -> list[str]:
    """Tracked paths the landing changes whose file holds a local edit git is told not to look at
    (skip-worktree or assume-unchanged): `status` says clean, and the fast-forward refuses with
    "would be overwritten" — which read as untracked files."""
    paths = [r.path for r in rows if r.old_mode not in (_ABSENT, _GITLINK)]
    flagged: list[str] = []
    for i in range(0, len(paths), 256):
        _, out, _ = await _git("--literal-pathspecs", "ls-files", "-v", "-z", "--",
                               *paths[i:i + 256], cwd=repo)
        for e in out.split("\0"):
            if len(e) > 2 and (e[0] == "S" or e[0].islower()):
                flagged.append(e[2:])
    if not flagged:
        return []
    old = {r.path: r.old_sha for r in rows}
    real = [p for p in flagged if os.path.isfile(os.path.join(repo, p))
            and not os.path.islink(os.path.join(repo, p))]
    shas = await _hash_files(repo, real)
    return sorted(p for p in real if shas.get(p) != old.get(p))


async def _ready(repo: str, ref: str, name: str, head: str, rows: list[_Row],
                 branch: str) -> "Blocked | None":
    """Immediately before the fast-forward, under the lock: is the checkout still exactly what the
    landing was built on (`rows` = what it changes), and would the fast-forward lose nothing? None
    when it may go."""
    now = await _checkout_now(repo, branch)
    if isinstance(now, Blocked):
        return Blocked(now.kind, now.files, branch, now.detail, onto=name)
    now_ref, now_name, now_head = now
    if now_ref != ref:
        return Blocked("switched", [], branch, f"{name} → {now_name}", onto=name)
    if now_head != head:
        return Blocked("moved", [], branch, f"{head[:8]} → {now_head[:8]}", onto=name)
    # A link the landing adds, retargets, or turns a file into: never landed.
    links = sorted({r.path for r in rows if r.status != "D" and r.new_mode == _LINK})
    if links:
        return Blocked("symlink", links, branch, onto=name)
    subs = _gitlinks(rows)
    if subs:
        return Blocked("submodule", subs, branch, onto=name)
    hidden = await _hidden_edits(repo, rows)
    if hidden:
        return Blocked("hidden", hidden, branch, onto=name)
    in_the_way = await _in_the_way(repo, rows)
    if in_the_way:
        return Blocked("untracked", in_the_way, branch, onto=name)
    return None


async def _integrate(repo: str, path: str, head: str, shas: list[str], branch: str
                     ) -> "Conflict | Blocked | tuple[str, list[str]]":
    """Build the landing in Glyph's integration worktree at `path`: detached at `head`, `shas`
    cherry-picked in order. Returns (the result's sha, the shas whose change was already there) —
    or the conflict / refusal. Nothing here touches the person's checkout; what fails here is thrown
    away with the worktree."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    if Path(path).exists():
        shutil.rmtree(path, ignore_errors=True)
    code, _, err = await _git(*_NO_HOOKS, "worktree", "add", "-q", "--detach", path, head,
                              cwd=repo)
    if code != 0:
        return Blocked("git", [], branch, err.strip())
    commit_args = await _commit_args(repo)
    already: list[str] = []
    for sha in shas:
        code, _, err = await _git(*_NO_HOOKS, *commit_args, "cherry-pick", sha, cwd=path)
        if code == 0:
            continue
        if (await _git_path(path, "CHERRY_PICK_HEAD")).exists():
            files = await _conflicted_files(path)
            if files:
                return Conflict(files=files, branch=branch)
            _, staged, _ = await _git("status", "--porcelain", "--untracked-files=no", cwd=path)
            if not staged.strip():
                # Nothing left of it: the same change is already on the checkout.
                await _git("cherry-pick", "--skip", cwd=path)
                already.append(sha)
                continue
        return Blocked("git", [], branch, err.strip())
    code, result, err = await _git("rev-parse", "HEAD", cwd=path)
    if code != 0:
        return Blocked("git", [], branch, err.strip())
    return result.strip(), already


async def _fast_forward(repo: str, sha: str) -> tuple[int, str]:
    """`git merge --ff-only <sha>` in the person's checkout. It refuses before writing anything
    when it cannot fast-forward or an untracked file is in the way; past that it writes the files,
    then the index, then moves the branch — and a failure or a kill in between leaves part of the
    landing there (the caller says what it left). Its git runs in its own session, so a
    Ctrl-C to the server does not reach it; the caller runs it to its end whatever cancels."""
    code, _, err = await _git(
        "merge", "--ff-only", "--no-autostash", "--no-verify-signatures", "-q", sha, cwd=repo,
        detach=True)
    return code, err


async def _remove_integration(repo: str, path: str) -> None:
    await _remove_worktree(repo, path)


def _default_data_dir() -> Path:
    from glyph import config                          # not at import time: tests repoint it
    return Path(config.GLYPH_HOME)


def _data_dir_of(wt: Worktree) -> Path | None:
    """The data dir `prepare` put `wt` under, when it is one of its worktrees."""
    p = Path(wt.path)
    return p.parents[2] if len(p.parents) > 2 and p.parents[1].name == "worktrees" else None


async def _land(repo: str, shas: list[str], branch: str, data_dir: Path,
                onto: str | None = None, meta: dict | None = None
                ) -> "Landed | Conflict | Blocked":
    """Land `shas` (of `branch`) on `repo`'s current branch. The caller holds the lock.

    0. An earlier landing into this checkout that is not settled (`_unsettled`) → refused, naming it
       and with the commands to settle it: nothing lands on top of it, and the checkout's changes
       are not called the person's ("commit or stash them").
    1. Read the checkout: its branch and HEAD; refuse a busy index or ref, a detached HEAD, an
       operation in progress, tracked changes — and, when `onto` is given, a branch other than
       `onto`.
    2. Refuse a merge commit (a cherry-pick cannot land it).
    3. Build the landing in a fresh integration worktree of Glyph's own, detached at that HEAD.
       Any failure there — a conflict, an empty pick (counted as already there), a git error — is
       said and thrown away with the worktree. The checkout has not been touched.
    4. Immediately before landing, check the checkout again (`_ready`): the same branch, the same
       HEAD, no tracked change, no link, no submodule and no hidden local edit among what it
       changes, and nothing untracked or ignored in the way of any path the landing adds, deletes
       or changes the type of, or of any folder above one (compared case-folded where the
       filesystem folds case).
    5. Write the landing's intent, then `git merge --ff-only <result>`, then remove the intent. A
       fast-forward that fails is looked at (`_ff_and_settle`): one that changed nothing is refused
       as before; one that left part of the landing says so ("interrupted"), with the commands,
       and the intent stays. Step 5 runs to its end whatever cancels.
    The integration worktree is always removed, whatever happens.

    Steps 0–4 are `_check_landing` (read-only against the checkout), step 5 `_commit_landing`."""
    got = await _check_landing(repo, shas, branch, data_dir, onto=onto, meta=meta)
    if not isinstance(got, tuple):
        return got
    intent, path = got
    try:
        return await _commit_landing(Path(data_dir), intent)
    finally:
        await _drop_integration(repo, path)


async def _drop_integration(repo: str, path: str) -> None:
    """Remove the integration worktree at `path`, to its end whatever cancels; then pass the
    cancel on."""
    _, cancelled = await _to_the_end(_remove_integration(repo, path))
    _release(path)
    if cancelled:
        raise asyncio.CancelledError


async def _check_landing(repo: str, shas: list[str], branch: str, data_dir: Path,
                         onto: str | None = None, meta: dict | None = None
                         ) -> "tuple[dict, str] | Landed | Conflict | Blocked":
    """`_land`'s steps 0–4: everything up to the fast-forward, read-only against the checkout.
    `(intent, integration_path)` when the checkout is clear to fast-forward to `intent["new"]`;
    the caller then owns the integration worktree at that path and removes it
    (`_drop_integration`). Any other return is final, and the integration worktree is already
    gone."""
    pending = await _unfinished(repo, branch, Path(data_dir))
    if pending is not None:
        return pending
    now = await _checkout_now(repo, branch)
    if isinstance(now, Blocked):
        return now
    ref, name, head = now
    if onto and name != onto:
        return Blocked("switched", [], branch, f"{onto} → {name}", onto=onto)
    _, merges, _ = await _git("rev-list", "--no-walk", "--merges", *shas, cwd=repo)
    if any(s in merges.split() for s in shas):
        return Blocked("merge", [], branch, onto=name)

    landing = os.urandom(6).hex()
    path = str(Path(data_dir) / "worktrees" / _repo_key(repo) / f"land-{landing}")
    _hold(path, {"repo": repo})
    handed = False
    try:
        made = await _integrate(repo, path, head, shas, branch)
        if isinstance(made, Conflict):
            return Conflict(files=made.files, branch=branch, onto=name)
        if isinstance(made, Blocked):
            return Blocked(made.kind, made.files, branch, made.detail, onto=name)
        result, already = made
        if result == head:                      # every change was already there: nothing to move
            return Landed(shas=shas, landed=[], onto=name, already=already)
        rows = await _changes(repo, head, result)
        refused = await _ready(repo, ref, name, head, rows, branch)
        if refused is not None:
            return refused
        intent = {"id": landing, "key": _repo_key(repo), "repo": repo, "onto": name,
                  "branch": branch, "old": head, "new": result, "shas": list(shas),
                  "already": list(already), "meta": dict(meta or {}),
                  "paths": [r.path for r in rows],
                  "added": [r.path for r in rows if r.old_mode == _ABSENT]}
        handed = True
        return intent, path
    finally:
        if not handed:
            await _drop_integration(repo, path)


async def _commit_landing(data_dir: Path, intent: dict) -> "Landed | Blocked":
    """`_land`'s step 5, the one step that changes the checkout: record the intent, then the
    fast-forward (run to its end whatever cancels; the cancel is passed on after)."""
    try:
        _write_intent(Path(data_dir), intent)
    except OSError as exc:
        # No record of it, no way to say later what it left: do not start it.
        return Blocked("git", [], intent["branch"],
                       f"could not record the landing before it: {exc}", onto=intent["onto"])
    out, cancelled = await _to_the_end(_ff_and_settle(Path(data_dir), intent))
    if cancelled:
        raise asyncio.CancelledError
    return out


async def _ff_and_settle(data_dir: Path, intent: dict) -> "Landed | Blocked":
    """The fast-forward and what it left, as one step. Done → the intent goes, `Landed`. Failed
    and settled (nothing of it written) → the intent goes, refused as git said. Failed part-way →
    the intent stays, and it says so ("interrupted"), with the commands."""
    repo, branch, name = intent["repo"], intent["branch"], intent["onto"]
    try:
        code, err = await _fast_forward(repo, intent["new"])
    except Exception:
        if await _unsettled(intent) is None:
            _drop_intent(data_dir, intent["id"])
        raise
    if code == 0:
        _drop_intent(data_dir, intent["id"])
        return await _landed_by(intent)
    left = await _unsettled(intent)
    if left is not None:
        return _as_blocked(intent, left, branch, err)
    _drop_intent(data_dir, intent["id"])
    _, head, _ = await _git("rev-parse", "HEAD", cwd=repo)
    if head.strip() == intent["new"]:              # it moved the branch, then failed
        return await _landed_by(intent)
    kind = "busy" if ".lock" in err else "untracked" if "would be overwritten" in err else "git"
    return Blocked(kind, [], branch, err.strip(), onto=name)


async def _landed_by(intent: dict) -> Landed:
    _, new, _ = await _git("rev-list", "--reverse", f"{intent['old']}..{intent['new']}",
                           cwd=intent["repo"])
    return Landed(shas=list(intent.get("shas") or []), landed=new.split(),
                  onto=intent.get("onto", ""), already=list(intent.get("already") or []))


async def land(wt: Worktree, lock, data_dir: Path | None = None, meta: dict | None = None,
               on_landed=None) -> Landed | Conflict | Blocked | Nothing:
    """Under `lock` (anything usable as `async with lock:` — a plain `asyncio.Lock` or the engine's
    reentrant one), land every commit on `wt.branch` since `wt.base` onto `wt.repo`'s current
    branch, in order (see `_land`). Never switches branches, never pushes, never rewrites an
    existing commit. `data_dir` is where the integration worktree and the landing's intent go; by
    default the one `prepare` put `wt` under. `meta` is kept with the intent (the session and the
    task), so a card about an interrupted landing can be raised again after a restart.

    `on_landed(out)` (sync or async) runs on a `Landed` result while `lock` is still held: whoever
    reads what has landed under the same lock (a plan leaf's brief, made with its worktree) then
    never sees the checkout ahead of the record of it."""
    shas = await _commits_since_base(wt)
    if not shas:
        return Nothing()
    where = data_dir if data_dir is not None else (_data_dir_of(wt) or _default_data_dir())
    async with lock:
        out = await _land(wt.repo, shas, wt.branch, Path(where), meta=meta)
        if on_landed is not None and isinstance(out, Landed):
            done = on_landed(out)
            if inspect.isawaitable(done):
                await done
        return out


async def branch_exists(repo: str, branch: str) -> bool:
    code, _, _ = await _git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", cwd=repo)
    return code == 0


async def land_branch(repo: str, branch: str, base: str, lock, data_dir: Path | None = None,
                      onto: str | None = None, meta: dict | None = None
                      ) -> Landed | Conflict | Blocked | Nothing:
    """`land`, for a branch whose worktree is gone: a kept branch the person asks to land again
    later (the conflict card's "Try landing it again"). The commits `base..branch` are read from
    `repo` itself and landed the same way, under `lock`, with the same guarantees. `onto`, when
    given, is the branch the card said it lands on: a checkout on another branch is refused.
    LookupError when `branch` no longer exists."""
    repo = str(Path(repo).resolve())
    if not await branch_exists(repo, branch):
        raise LookupError(f"the branch {branch} no longer exists")
    async with lock:
        shas = await _range(repo, base, branch)
        if not shas:
            return Nothing()
        return await _land(repo, shas, branch, Path(data_dir or _default_data_dir()), onto=onto,
                           meta=meta)


# ---------------------------------------------------------------------------
# a fast-forward that did not finish
# ---------------------------------------------------------------------------
#
# Glyph never repairs one: five review rounds showed an automatic repair of the person's checkout
# growing edge cases faster than it closed them. What it keeps is the record. While a landing is
# unsettled — the checkout's HEAD still at its old commit, and some of its paths changed — every
# landing into that checkout is refused with the same explanation and the exact commands to settle
# it by hand, and a restart raises its card again. It is settled, and its intent goes, the moment
# HEAD is anywhere else (the person finished it, committed, reset or switched) or none of its paths
# differ from the old commit any more (they put it back).

def _landings(data_dir: Path) -> Path:
    return Path(data_dir) / "landings"


def _write_intent(data_dir: Path, intent: dict) -> None:
    """Record a landing before its fast-forward, as `<data>/landings/<landing id>.json`: durably
    (fsync, then an atomic rename), so a crash in the middle of the fast-forward still finds it."""
    f = _landings(data_dir) / f"{intent['id']}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(intent, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, f)
    try:
        fd = os.open(f.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _read_intents(data_dir: Path) -> list[dict]:
    """Every landing recorded under `data_dir` (each file names its own id)."""
    found = []
    for f in sorted(_landings(data_dir).glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (isinstance(data, dict) and data.get("id") == f.stem
                and all(isinstance(data.get(k), str)
                        for k in ("key", "repo", "onto", "branch", "old", "new"))
                and isinstance(data.get("paths"), list)):
            found.append(data)
    return found


def _drop_intent(data_dir: Path, landing: str) -> None:
    try:
        (_landings(data_dir) / f"{landing}.json").unlink()
    except OSError:
        pass


async def _unsettled(intent: dict) -> list[str] | None:
    """The landing's paths that differ from its old commit — in the index, on disk, or as an
    untracked or ignored file at a path it adds — while the checkout's HEAD is still that commit.
    None when the landing is settled: HEAD is elsewhere, none of its paths differ, or the checkout
    is gone. Reads only: git's own `status` (file modes and link targets included), taking no lock,
    and nothing else."""
    repo = intent["repo"]
    paths = [p for p in intent["paths"] if isinstance(p, str)]
    if not os.path.isdir(repo):
        return None
    code, head, _ = await _git("rev-parse", "HEAD", cwd=repo)
    if code != 0 or head.strip() != intent["old"]:
        return None
    changed: set[str] = set()
    for i in range(0, len(paths), 256):
        code, out, _ = await _git(
            "--no-optional-locks", "--literal-pathspecs", "status", "--porcelain", "-z",
            "--untracked-files=all", "--ignored=traditional", "--no-renames", "--",
            *paths[i:i + 256], cwd=repo)
        if code != 0:                     # git cannot say: not settled (the commands will say why)
            return sorted(paths)
        changed.update(e[3:] for e in out.split("\0") if len(e) > 3)
    return sorted(changed) or None


def _commands(intent: dict) -> tuple[str, ...]:
    """The exact commands that settle the landing `intent` by hand: put its paths back as they were
    at the old commit (the paths it adds are removed first, so on a case-folding filesystem the one
    a case-only rename adds is gone before the old spelling is written back), then — to land it
    after all — fast-forward. Shown, never run by Glyph."""
    q = shlex.quote
    old, new, onto = intent["old"], intent["new"], intent["onto"]
    added = set(intent.get("added") or ())
    adds = [p for p in intent["paths"] if p in added]
    back = [p for p in intent["paths"] if p not in added]

    def paths(items):
        return " ".join(q(p) for p in items)
    lines = [f"# The landing of {intent['branch']} onto {onto} stopped part-way: {onto} is still "
             f"at {old[:8]}, and some of its files hold the landing. Glyph will not touch them.",
             f"cd {q(intent['repo'])}",
             "git status    # look first: the commands below overwrite these paths",
             "# To put its files back as they were:"]
    if adds:
        lines += [f"git rm -q --cached --ignore-unmatch -- {paths(adds)}",
                  f"rm -f -- {paths(adds)}"]
    if back:
        lines.append(f"git checkout {old} -- {paths(back)}")
    lines += ["# Then, to land it after all:", f"git merge --ff-only {new}"]
    return tuple(lines)


def _as_blocked(intent: dict, paths: list[str], branch: str, err: str = "") -> Blocked:
    """What a landing of `branch` answers while `intent`'s landing is unsettled (`paths` differ)."""
    onto = intent.get("onto", "")
    if branch != intent["branch"]:
        return Blocked("unfinished", paths, branch, intent["branch"], onto=onto,
                       commands=_commands(intent), landing=intent["id"])
    detail = err.strip().splitlines()[0] if err.strip() else ""
    return Blocked("interrupted", paths, branch, detail, onto=onto, commands=_commands(intent),
                   landing=intent["id"])


async def _unfinished(repo: str, branch: str, data_dir: Path) -> Blocked | None:
    """An earlier landing into `repo` that is not settled, as the refusal of this one — or None.
    Every settled one found on the way is forgotten."""
    key = _repo_key(repo)
    for intent in _read_intents(data_dir):
        if intent["key"] != key:
            continue
        left = await _unsettled(intent)
        if left is None:
            _drop_intent(data_dir, intent["id"])
            continue
        return _as_blocked(intent, left, branch)
    return None


async def interrupted_landings(data_dir: Path) -> list[tuple[dict, Blocked]]:
    """On boot: every landing a crash cut short that is still unsettled, as (its intent, what its
    card says). A settled one is forgotten. Reads only, apart from Glyph's own intent files."""
    found: list[tuple[dict, Blocked]] = []
    for intent in _read_intents(data_dir):
        left = await _unsettled(intent)
        if left is None:
            _drop_intent(data_dir, intent["id"])
        else:
            found.append((intent, _as_blocked(intent, left, intent["branch"])))
    return found


async def delete_branch(repo: str, branch: str) -> None:
    """Delete `branch` in `repo`. One already gone is not an error; one still there after the
    delete is (RuntimeError, with git's reason)."""
    code, _, err = await _git("branch", "-D", branch, cwd=repo)
    if code == 0:
        return
    gone, _, _ = await _git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", cwd=repo)
    if gone != 0:
        return
    raise RuntimeError(f"could not delete {branch}: {err.strip()}")


async def has_work(wt: Worktree) -> bool:
    """Whether `wt.branch` holds any commit since its base."""
    return bool(await _range(wt.repo, wt.base, wt.branch))


async def settle_branch(repo: str, branch: str, base: str = "") -> str:
    """Check whether a deferred `glyph/sub/*` branch was already integrated into `HEAD` during
    the run, and delete the temporary branch if so.

    Returns:
      - ``"gone"``: branch no longer exists (already deleted or landed).
      - ``"merged"``: branch is an ancestor of ``HEAD`` or every patch on it is already in ``HEAD``
        (via ``git cherry``); the temporary branch has been deleted.
      - ``"unmerged"``: branch still holds commits not present in ``HEAD``.
    """
    if not branch:
        return "gone"
    rc_ref, _, _ = await _git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", cwd=repo)
    if rc_ref != 0:
        return "gone"
    is_glyph_branch = branch.startswith("glyph/sub/")
    # 1. Real merge or fast-forward into HEAD.
    rc_anc, _, _ = await _git("merge-base", "--is-ancestor", f"refs/heads/{branch}", "HEAD", cwd=repo)
    merged = (rc_anc == 0)
    # 2. Cherry-picked / patch-equivalent commits already in HEAD (no `+ <sha>` lines left).
    if not merged:
        args = ["cherry", "HEAD", f"refs/heads/{branch}"]
        if base:
            args.append(base)
        rc_ch, ch_out, _ = await _git(*args, cwd=repo)
        if rc_ch == 0 and not any(ln.startswith("+ ") for ln in ch_out.splitlines()):
            merged = True
    if not merged:
        return "unmerged"
    if is_glyph_branch:
        # Safe: every commit is already in HEAD; remove the temporary sub-agent branch.
        await _git("branch", "-D", branch, cwd=repo)
    return "merged"


# ---------------------------------------------------------------------------
# removing one of Glyph's worktrees — and only Glyph's
# ---------------------------------------------------------------------------

def _glyph_root(wt_path: str) -> Path | None:
    """`<data>/worktrees` for a worktree at `<data>/worktrees/<repo-key>/<name>`, else None."""
    p = Path(wt_path)
    return p.parent.parent if p.parent.parent.name == "worktrees" else None


def _inside(path: str, root: Path) -> bool:
    try:
        Path(os.path.realpath(path)).relative_to(os.path.realpath(root))
        return True
    except ValueError:
        return False


def _is_glyphs(repo: str, wt_path: str) -> bool:
    """Whether `wt_path` is one of Glyph's worktrees FOR `repo`: `<data>/worktrees/<repo-key>/
    <name>`, where `<repo-key>` is the one `prepare` derives from `repo`'s resolved path (its name
    plus 12 hex of a hash of it). Decided here, not by the callers: a person's worktree at
    `…/worktrees/proj/mine` has the right shape but never that key."""
    p = Path(wt_path)
    return (p.parent.parent.name == "worktrees"
            and p.parent.name == _repo_key(repo))


async def _forget(repo: str, wt_path: str) -> None:
    """Drop `repo`'s registration of the Glyph worktree at `wt_path` when its folder is gone — its
    admin entry under `<git-common-dir>/worktrees/<name>`, and only when `wt_path` is Glyph's own
    for `repo` (`_is_glyphs`) and that entry's `gitdir` points at it. A `gitdir` git wrote relative
    (`worktree.useRelativePaths`) is read relative to its entry, as git reads it. Never `git
    worktree prune`: that also forgets the person's OWN worktrees whose folders are missing (on an
    unmounted drive, say).

    A copy's worktree (`<data>/copies/<key>/<rel>`) carries no repository key in its path; there
    the entry must also be on Glyph's own branch for that key (`glyph/sub/<key>`)."""
    place = _copy_place(wt_path)
    if place is not None:
        root, head_ref = place[0], f"ref: refs/heads/glyph/sub/{place[1]}"
    else:
        root, head_ref = _glyph_root(wt_path), None
        if root is not None and not _is_glyphs(repo, wt_path):
            root = None
    if root is None or os.path.lexists(Path(wt_path) / ".git"):
        return
    code, common, _ = await _git("rev-parse", "--git-common-dir", cwd=repo)
    if code != 0 or not common.strip():
        return
    admin = Path(common.strip())
    admin = (admin if admin.is_absolute() else Path(repo) / admin) / "worktrees"
    try:
        # Read in one go: git deletes this folder with its last entry, and another sub-agent's
        # `git worktree remove` (its own process) may do that right now.
        entries = list(admin.iterdir())
    except OSError:
        return
    want = os.path.realpath(Path(wt_path) / ".git")
    for entry in entries:
        try:
            target = (entry / "gitdir").read_text().strip()
        except OSError:
            continue
        if target and not os.path.isabs(target):
            target = os.path.normpath(os.path.join(entry, target))
        if not target or not _inside(target, root) or os.path.realpath(target) != want:
            continue
        if head_ref is not None:
            try:
                if (entry / "HEAD").read_text().strip() != head_ref:
                    continue
            except OSError:
                continue
        shutil.rmtree(entry, ignore_errors=True)


async def _remove_worktree(repo: str, wt_path: str) -> None:
    """Remove the Glyph worktree at `wt_path`: `git worktree remove --force --force <path>` (its
    folder and its registration), then whatever of either is left — by path, never by pruning.
    Anything that vanishes meanwhile (another removal, or the checkout itself) is not an error: what
    this was to remove is gone either way."""
    try:
        await _git("worktree", "remove", "--force", "--force", wt_path, cwd=repo)
    except OSError:                                    # the checkout is gone: git cannot run there
        pass
    shutil.rmtree(wt_path, ignore_errors=True)
    try:
        await _forget(repo, wt_path)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# discard
# ---------------------------------------------------------------------------

async def discard(wt: Worktree, keep_branch: bool) -> None:
    """Remove `wt`'s directory and worktree registration, and delete its branch unless
    `keep_branch`. Idempotent: calling it again on an already-removed worktree is a no-op, not an
    error. The branch decision is always reached, whatever the removal ran into: a kept branch is
    one the caller names in its result."""
    try:
        await _remove_worktree(wt.repo, wt.path)
    finally:
        try:
            if not keep_branch:
                await _git("branch", "-D", wt.branch, cwd=wt.repo)
        except OSError:
            pass                                    # the checkout is gone, its branches with it
        finally:
            _release(wt.path)


# ---------------------------------------------------------------------------
# copies of the project — every repository of it, landed all or nothing
# ---------------------------------------------------------------------------

@dataclass
class Copy:
    """One plan leaf's copy of the project: a worktree of every repository, laid out as in the
    project, under Glyph's data dir. The leaf stands at `cwd`."""
    root: str
    trees: tuple[Worktree, ...]
    cwd: str
    key: str


async def prepare_copy(work_dir: str, repos: list[str], key: str, data_dir: Path) -> Copy:
    """A worktree of every repository of the project (`_repos_of`), each at its path relative to
    the layout root (`layout_root`), under `<data_dir>/copies/<key>`, all on `glyph/sub/<key>` (each
    repository has its own branch namespace). `cwd` is where `work_dir` sits in the copy.

    The copy's root is never made here, only its parent: a one-repository project's worktree IS
    the root, and git makes it. A copy left behind under the same key is replaced (`_prepare`
    forgets its registrations and branches). All or nothing: a failure or cancel part-way discards
    every worktree already made."""
    if not isinstance(key, str) or not _KEY.match(key):
        raise ValueError(f"prepare_copy: key must match {_KEY.pattern}, got {key!r}")
    tops = _repos_of(work_dir, repos)
    if not tops:
        raise RuntimeError(f"prepare_copy: no git repository for {work_dir!r}")
    base = layout_root(work_dir, repos)
    root = Path(data_dir) / "copies" / key
    if root.exists():
        shutil.rmtree(root)
    made: list[Worktree] = []
    try:
        for top in tops:
            rel = os.path.relpath(top, base)
            at = root if rel in (".", "") else root / rel
            at.parent.mkdir(parents=True, exist_ok=True)
            made.append(await prepare(top, key, data_dir, at=at,
                                      note={"copy_key": key, "rel": Path(rel).as_posix()}))
    except BaseException:
        for t in made:
            try:
                await _to_the_end(discard(t, keep_branch=False))
            except Exception:                               # noqa: BLE001 — the others still go
                pass
        shutil.rmtree(root, ignore_errors=True)
        raise
    rel_cwd = os.path.relpath(os.path.realpath(work_dir), base) if work_dir else "."
    cwd = str(root if rel_cwd in (".", "") else root / rel_cwd)
    return Copy(root=str(root), trees=tuple(made), cwd=cwd, key=key)


async def collect_copy(copy: Copy, message: str, trailer: str) -> dict[str, list[str]]:
    """`collect` for every repository of the copy: repo → its commits since the copy was made."""
    return {t.repo: await collect(t, message, trailer) for t in copy.trees}


async def discard_copy(copy: Copy, keep_branches: bool) -> None:
    """Every worktree of the copy removed, each branch kept iff `keep_branches` and it holds
    commits; then the copy's folder. Never raises for one tree: the others are still removed.
    Whether a branch holds commits is asked of its repository (`has_work`), not of the worktree,
    whose folder may be gone; when even that cannot say, a branch asked to be kept is kept."""
    for t in copy.trees:
        keep = keep_branches
        if keep_branches:
            try:
                keep = await has_work(t)
            except Exception:                               # noqa: BLE001
                keep = True
        try:
            await discard(t, keep_branch=keep)
        except Exception:                                   # noqa: BLE001
            pass
    shutil.rmtree(copy.root, ignore_errors=True)


def _in_repo(out: "Conflict | Blocked", repo: str, landed_before: str = "") -> "Conflict | Blocked":
    """`out`, refused in the copy's repository `repo`, naming it (and, when a fast-forward failed
    after others had landed, those): `describe_not_landed` then says where."""
    return dataclasses.replace(out, in_repo=os.path.basename(repo), landed_before=landed_before)


async def _still_ready(intent: dict) -> "Blocked | None":
    """`_ready` again for a checked landing, from its intent: the same branch and HEAD, and
    nothing of the person's in the way of what it changes."""
    repo, name = intent["repo"], intent["onto"]
    ref = name if name.startswith("refs/") else f"refs/heads/{name}"
    rows = await _changes(repo, intent["old"], intent["new"])
    return await _ready(repo, ref, name, intent["old"], rows, intent["branch"])


async def _raised(intent: dict, exc: Exception) -> Blocked:
    """What a fast-forward that RAISED left, as a refusal of its own: part of it written →
    "interrupted" with the commands (its intent stays, as `_ff_and_settle` leaves it); nothing
    written → "git", with what was raised."""
    said = f"{type(exc).__name__}: {exc}"
    try:
        left = await _unsettled(intent)
    except Exception:                                   # noqa: BLE001 — cannot say: as git
        left = None
    if left is not None:
        return _as_blocked(intent, left, intent["branch"], said)
    return Blocked("git", [], intent["branch"], said, onto=intent["onto"])


async def _commit_each(data_dir: Path, checked: list, contain: bool) -> list:
    """`_commit_landing` for each checked repository, in order, until one does not land:
    [(tree, its result), …]. With `contain`, one that raises is a refusal (`_raised`) instead,
    so what landed before it can still be said."""
    done = []
    for t, intent, _path in checked:
        try:
            out = await _commit_landing(data_dir, intent)
        except Exception as exc:                        # noqa: BLE001
            if not contain:
                raise
            out = await _raised(intent, exc)
        done.append((t, out))
        if not isinstance(out, Landed):
            break
    return done


async def land_all(copy: Copy, lock, data_dir: Path, meta: dict | None = None,
                   on_landed=None) -> "Landed | Conflict | Blocked | Nothing":
    """Land every repository the leaf changed, all or nothing, under `lock`: check each one
    (read-only against its checkout, `_check_landing`); only when every check is clear, check each
    checkout once more and fast-forward each (`_commit_landing`). A refusal in one repository lands
    nothing anywhere. The fast-forwards run to their end whatever cancels, so a Stop never lands
    some repositories and not others. If a fast-forward then fails part-way (refused, or raised),
    the refusal names the repositories that did land (`landed_before`).

    One `Landed` for all: `landed` holds every repository's new commits, in the copy's order;
    `onto` is "<repository>: <branch>, …" in a copy of several repositories, and a refusal names
    its repository (`in_repo`). A one-repository copy gives exactly what `land` gives (there a
    fast-forward that raises is raised, as in `land`). `on_landed(out)` runs on a `Landed` while
    `lock` is held, as in `land` — not when a Stop arrived meanwhile.

    A Stop is passed on as `asyncio.CancelledError`. Once the fast-forwards have started, that
    error carries what they did as `.landing` — the same `Landed`, or named refusal, this call
    would have returned — so the caller can still say truthfully what landed where. A Stop before
    them carries no `.landing`: nothing was changed."""
    work = [(t, await _commits_since_base(t)) for t in copy.trees]
    work = [(t, shas) for t, shas in work if shas]
    if not work:
        return Nothing()
    data_dir = Path(data_dir)
    many = len(copy.trees) > 1

    def named(out, repo, landed_before=""):
        return _in_repo(out, repo, landed_before) if many else out

    def outcome(done, landed):
        for t, out in done:
            if not isinstance(out, Landed):
                before = ", ".join(os.path.basename(x.repo) for x, o in done
                                   if isinstance(o, Landed))
                return named(out, t.repo, before)
            landed[t.repo] = out
        outs = [(t, landed[t.repo]) for t, _shas in work if t.repo in landed]
        return Landed(
            shas=[s for _t, o in outs for s in o.shas],
            landed=[s for _t, o in outs for s in o.landed],
            onto=(", ".join(f"{os.path.basename(t.repo)}: {o.onto}" for t, o in outs)
                  if many else outs[0][1].onto),
            already=[s for _t, o in outs for s in o.already])

    def stop_with(result):
        err = asyncio.CancelledError()
        err.landing = result
        return err

    async with lock:
        checked: list[tuple[Worktree, dict, str]] = []
        landed: dict[str, Landed] = {}
        result = None                   # what this call returns, once the fast-forwards have run
        raising = False
        try:
            for t, shas in work:
                got = await _check_landing(t.repo, shas, t.branch, data_dir, meta=meta)
                if isinstance(got, Landed):                 # every change already there
                    landed[t.repo] = got
                    continue
                if not isinstance(got, tuple):
                    return named(got, t.repo)
                checked.append((t, got[0], got[1]))
            if len(work) > 1:
                # `_land` checks a checkout immediately before its fast-forward. Here the other
                # repositories' landings were built since: check every one again, all before any.
                for t, intent, _path in checked:
                    refused = await _still_ready(intent)
                    if refused is not None:
                        return named(refused, t.repo)
            done, cancelled = await _to_the_end(_commit_each(data_dir, checked, contain=many))
            result = outcome(done, landed)
            if cancelled:
                raise stop_with(result)
            if on_landed is not None and isinstance(result, Landed):
                called = on_landed(result)
                if inspect.isawaitable(called):
                    try:
                        await called
                    except asyncio.CancelledError as stop:
                        stop.landing = result
                        raise
            return result
        except BaseException:
            raising = True
            raise
        finally:
            stopped = False
            for t, _intent, path in checked:
                try:
                    await _drop_integration(t.repo, path)
                except asyncio.CancelledError:
                    stopped = True                           # the others are still removed
            if stopped and not raising:
                raise stop_with(result) if result is not None else asyncio.CancelledError()


# ---------------------------------------------------------------------------
# sweep — what a crash or a restart left behind
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Kept:
    """A branch the sweep left in place because it holds work: `key` is its delegation id."""
    key: str
    repo: str
    branch: str


def _repo_of(wt_dir: Path) -> str | None:
    """The checkout a worktree directory belongs to, read from its `.git` file."""
    try:
        text = (wt_dir / ".git").read_text()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    gitdir = Path(text.split(":", 1)[1].strip())        # <repo>/.git/worktrees/<name>
    if gitdir.parent.name != "worktrees" or gitdir.parent.parent.name != ".git":
        return None
    repo = gitdir.parent.parent.parent
    return str(repo) if repo.is_dir() else None


async def _landed_already(repo: str, branch: str) -> bool:
    """Whether everything on `branch` is already in the checkout's HEAD: its tip is an ancestor
    (a fast-forward put it there), or every commit's change is (`git cherry` marks all `-`)."""
    code, _, _ = await _git("merge-base", "--is-ancestor", branch, "HEAD", cwd=repo)
    if code == 0:
        return True
    code, out, _ = await _git("cherry", "HEAD", branch, cwd=repo)
    lines = [ln for ln in out.splitlines() if ln.strip()]
    return code == 0 and bool(lines) and all(ln.startswith("-") for ln in lines)


async def _sweep_worktree(wt_dir: Path, key: str | None = None) -> Kept | None:
    """One of Glyph's worktrees found on boot. Left alone while a live process holds it. Otherwise:
    a sub-agent's worktree has what it left uncommitted committed on its own branch (in the
    worktree — Glyph's, not the person's), then it is removed and its registration removed (by path, never `git worktree prune`); its
    branch is kept and returned when it holds work that is not already in the checkout's HEAD, and
    deleted when it holds none. An integration worktree (`land-*`) is only removed: it has no
    branch, and what was built in it never reached the checkout. `key` is given for a copy's
    worktree, whose folder is named by its place in the project, not by its key: the branch is
    `glyph/sub/<key>`."""
    claim = _claim(str(wt_dir))
    if claim is None:
        return None                                    # live: a run is using it
    try:
        # Whose it is: the note `prepare` wrote names the checkout it was made from — which may
        # itself be one of the person's linked worktrees, where the `.git` file only leads to the
        # main checkout (whose HEAD says nothing about this branch). The `.git` file is the
        # fallback for a worktree without a note.
        noted = _read_note(str(wt_dir)).get("repo")
        repo = noted if isinstance(noted, str) and os.path.isdir(noted) else _repo_of(wt_dir)
        name = key or wt_dir.name                     # a copy's worktree: the copy's key
        integration = key is None and name.startswith("land-")
        branch = f"glyph/sub/{name}"
        if repo is not None and not integration and wt_dir.is_dir():
            _, on, _ = await _git("symbolic-ref", "-q", "HEAD", cwd=str(wt_dir))
            if on.strip() == f"refs/heads/{branch}" and not await _operation(str(wt_dir)):
                try:
                    await _commit_leftovers(
                        str(wt_dir), "Sub-agent work left uncommitted when Glyph stopped",
                        f"Glyph-Subagent: {name}", _read_note(str(wt_dir)).get("copied") or ())
                except Exception:                      # noqa: BLE001 — keep what is committed
                    pass
        if repo is None:
            shutil.rmtree(wt_dir, ignore_errors=True)
            return None
        await _remove_worktree(repo, str(wt_dir))
        if integration or not await branch_exists(repo, branch):
            return None
        if await _landed_already(repo, branch):
            await _git("branch", "-D", branch, cwd=repo)
            return None
        return Kept(key=name, repo=repo, branch=branch)
    finally:
        _unclaim(str(wt_dir), claim)


def _copy_trees(copy_dir: Path) -> list[Path]:
    """The worktrees of the copy at `copy_dir`: each folder, at any depth, holding a `.git` FILE
    (the copy's root itself for a one-repository copy). Never looks inside one: a copy's
    repositories never nest (`copy_blocker`), so a `.git` below one is the leaf's own work — a
    submodule it initialised, a checkout it made — and not Glyph's to sweep. The walk only goes
    through the folders that lead to the repositories, however deep the project lays them out."""
    found: list[Path] = []
    for here, dirs, files in os.walk(copy_dir):
        if ".git" in files:
            found.append(Path(here))
            dirs[:] = []
        elif ".git" in dirs:
            dirs[:] = []                              # someone else's repository
        else:
            dirs.sort()
    return sorted(found)


def _copy_held(copy_dir: Path) -> bool:
    """Whether a live process, this one included, holds a worktree of the copy at `copy_dir`: a
    lock of it under `<data>/copies.live/<key>/` that cannot be taken. A copy being made holds its
    lock before git writes its `.git`, so the walk alone cannot tell it from an abandoned one.
    Without flock nothing is ever held (as in `_claim`)."""
    if any(Path(p) == copy_dir or copy_dir in Path(p).parents for p in _live):
        return True
    if _fcntl is None:
        return False
    for lock in (copy_dir.parent.parent / "copies.live" / copy_dir.name).glob("*.lock"):
        try:
            fd = os.open(lock, os.O_RDONLY)
        except OSError:
            continue
        try:
            _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        except OSError:
            return True
        finally:
            os.close(fd)                              # lets go of the probe's own lock too
    return False


async def sweep(data_dir: Path) -> list[Kept]:
    """On boot, before any run: remove every worktree Glyph left under `<data_dir>/worktrees` and
    `<data_dir>/copies` that no live process holds, with its registration in the person's
    repository, and return the `glyph/sub/*` branches that hold work, so whoever called can name
    them where the person will look. A copy's folder goes once none of its worktrees is left and
    no live process holds any of them (`_copy_held`).
    Nothing here runs in the person's checkout: no reset, no abort, no checkout — a landing never
    leaves one half-changed, so there is nothing there to recover."""
    root = Path(data_dir) / "worktrees"
    kept: list[Kept] = []
    if root.is_dir():
        for repo_dir in sorted(root.iterdir()):
            if repo_dir.name.startswith(".") or not repo_dir.is_dir():
                continue
            for wt_dir in sorted(repo_dir.iterdir()):
                if not wt_dir.is_dir():
                    continue
                k = await _sweep_worktree(wt_dir)
                if k is not None:
                    kept.append(k)
            try:
                repo_dir.rmdir()
            except OSError:
                pass
        # A crashed worktree whose FOLDER is gone still has its lock file (with the repository in
        # its note) and its registration: forget that registration by path, and settle its branch.
        live = Path(data_dir) / "worktrees.live"
        if live.is_dir():
            for lock in sorted(live.glob("*/*.lock")):
                wt_dir = root / lock.parent.name / lock.stem
                if wt_dir.exists():
                    continue                           # swept above, or live
                k = await _sweep_worktree(wt_dir)
                if k is not None:
                    kept.append(k)
    copies = Path(data_dir) / "copies"
    if copies.is_dir():
        for copy_dir in sorted(copies.iterdir()):
            if not copy_dir.is_dir() or not _KEY.match(copy_dir.name):
                continue
            for wt_dir in _copy_trees(copy_dir):
                k = await _sweep_worktree(wt_dir, key=copy_dir.name)
                if k is not None:
                    kept.append(k)
            if not _copy_trees(copy_dir) and not _copy_held(copy_dir):
                shutil.rmtree(copy_dir, ignore_errors=True)
    # The same for a copy's worktree whose folder is gone: `<data>/copies.live/<key>/<rel>.lock`.
    live = Path(data_dir) / "copies.live"
    if live.is_dir():
        for key_dir in sorted(live.iterdir()):
            if not key_dir.is_dir() or not _KEY.match(key_dir.name):
                continue
            for lock in sorted(key_dir.glob("*.lock")):
                try:
                    rel = json.loads(lock.read_text() or "{}").get("rel")
                except (OSError, ValueError, AttributeError):
                    rel = None
                if not isinstance(rel, str):
                    rel = unquote(lock.stem)
                wt_dir = copies / key_dir.name / rel
                if (not _inside(str(wt_dir), copies / key_dir.name)
                        or _lock_path(str(wt_dir)) != lock or wt_dir.exists()):
                    continue                           # not one of ours, swept above, or live
                k = await _sweep_worktree(wt_dir, key=key_dir.name)
                if k is not None:
                    kept.append(k)
            try:
                key_dir.rmdir()
            except OSError:
                pass
    return kept


# ---------------------------------------------------------------------------
# The order a concurrent turn's branches land in
# ---------------------------------------------------------------------------

#: The lead of a result, or a delegation row, whose landing a Stop arrived in the middle of: the
#: sub-task had finished, the landing ran to its end, and what it did follows.
STOPPED_WHILE_LANDING = "Stopped while its work was landing; the landing finished."


class LandingChain:
    """A landing order — one concurrent turn's, or a whole run's background writers': slot i may
    land only once every earlier slot is resolved — landed, found nothing, conflicted, stopped or
    failed. Branches keep RUNNING in any order; only the landing waits. A slot is resolved by
    `done()`, which its owner calls in a `finally`, so a later branch never waits for ever on an
    earlier one that died."""

    def __init__(self, n: int):
        self._resolved = [asyncio.Event() for _ in range(max(0, int(n)))]

    def slot(self, index: int) -> "LandingSlot":
        return LandingSlot(self, index)

    def next_slot(self) -> "LandingSlot":
        """A new slot after every existing one: a run's background writers take theirs as they
        start, across turns, so they land in the order they were started."""
        self._resolved.append(asyncio.Event())
        return LandingSlot(self, len(self._resolved) - 1)


class LandingSlot:
    """A branch's place in its turn's `LandingChain`. `branch` is set by whoever runs the branch,
    so the caller that handed the slot on can name the branch in its result."""

    def __init__(self, chain: LandingChain, index: int):
        self.chain = chain
        self.index = index
        self.branch: str | None = None
        #: What became of a branch Stop cancelled, written by its runner before the cancel goes on:
        #: whether the sub-task had finished, whether it landed, and where its work is. The call's
        #: result says this rather than a bare "stopped" — the model reads that line next turn, and
        #: "stopped before it finished" over finished work kept on a branch is a line that lies.
        self.stopped_text: str | None = None
        #: Called when this branch starts waiting its turn: the launcher hands back its place in the
        #: concurrency bound, so a finished branch waiting to land does not keep the next one from
        #: even starting.
        self.on_wait = None

    async def my_turn(self) -> None:
        """Wait until every earlier slot is resolved — ALL of them, not just the one before: a dead
        slot i-1 must not let i overtake a live i-2. Waiting holds no place in the bound."""
        if self.on_wait is not None:
            self.on_wait()
        for ev in self.chain._resolved[: self.index]:
            await ev.wait()

    def done(self) -> None:
        """Resolve this slot. Idempotent."""
        self.chain._resolved[self.index].set()


_landing_slot: contextvars.ContextVar[LandingSlot | None] = contextvars.ContextVar(
    "glyph_landing_slot", default=None)


def set_landing_slot(slot: LandingSlot | None) -> contextvars.Token:
    """Hand the run started in the current task its landing slot (the loop does, per branch call,
    inside that branch's own task — so it reaches only that call)."""
    return _landing_slot.set(slot)


def landing_slot() -> LandingSlot | None:
    """The current task's landing slot, left in place (the delegate tool reads it to name the
    branch in its result; the runner below it is the one that takes it)."""
    return _landing_slot.get()


def take_landing_slot() -> LandingSlot | None:
    """The current task's landing slot, taken: it reads `None` afterwards, so a run nested below
    the one that took it never mistakes itself for a branch."""
    slot = _landing_slot.get()
    if slot is not None:
        _landing_slot.set(None)
    return slot
