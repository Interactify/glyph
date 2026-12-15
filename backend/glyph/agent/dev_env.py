"""Code-driven dev-environment baseline: guarantee a git repo + commit each verified task, so the
accept-runner's before/after regression works and the build has a real history. Only in repos Glyph
created (the `<work_dir>/.glyph/git-owned` marker). Pure + injected run_command for testing."""
from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path

_GITIGNORE = """\
node_modules/
__pycache__/
*.pyc
.env
.env.*
dist/
build/
.DS_Store
"""


def parts_hold_the_history(work_dir: str, part_roots) -> bool:
    """True when the project's history lives in its parts, not in the folder the run stands in: two
    or more registered parts, and the working folder is none of them. `ensure_git_baseline` must not
    run there — it would `git init` the parent of the project's repositories, `git add -A` every
    one of them into it, and from then on Glyph would treat that folder as its own and commit in it
    after every task. The parts are the repositories."""
    if not work_dir:
        return False
    roots = {os.path.realpath(r) for r in (part_roots or []) if r}
    return len(roots) >= 2 and os.path.realpath(work_dir) not in roots


async def ensure_git_baseline(work_dir: str, *, run_command) -> dict:
    if not work_dir:
        return {"owned": False}
    marker = Path(work_dir) / ".glyph" / "git-owned"
    code, _ = await run_command("git rev-parse --is-inside-work-tree")
    if code == 0:                                   # already a git repo
        return {"owned": marker.is_file()}          # owned only if WE created it before
    # not a repo → establish a Glyph-owned baseline
    await run_command("git init")
    gi = Path(work_dir) / ".gitignore"
    if not gi.exists():
        gi.write_text(_GITIGNORE, encoding="utf-8")
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("glyph\n", encoding="utf-8")
    await run_command("git add -A")
    await run_command('git -c user.name=Glyph -c user.email=glyph@local commit '
                      f'-m "Initial baseline (Glyph)"{_coauthor_arg()} --no-verify')
    return {"owned": True}


def _coauthor_arg() -> str:
    """` -m "Co-Authored-By: …"` naming the bot account, or "" with none configured. Shell-safe:
    the login is validated to GitHub's own alphabet before it is ever part of the line."""
    from glyph.github.coauthor import trailer
    line = trailer()
    return f' -m "{line}"' if line else ""


async def commit_task(work_dir: str, node_id: str, title: str, *, run_command) -> None:
    """Stage + commit the work for a completed task (Glyph-owned repos). A git hiccup / nothing-to-commit
    must never raise. Title is sanitised for the shell command."""
    if not work_dir:
        return
    # The task's title is the model's or the person's words, in their language; git history is read
    # by everyone, so a title that does not read as English gives way to a plain English subject.
    from glyph.tools.english_check import english_subject
    safe = english_subject(title or "", "task work").replace('"', "'")
    try:
        await run_command("git add -A")
        await run_command(f'git -c user.name=Glyph -c user.email=glyph@local '
                          f'commit -m "{node_id} {safe}"{_coauthor_arg()} --no-verify')
    except Exception:
        pass


async def commit_files(work_dir: str, *, run_command, since: str | None = None) -> list[str]:
    """The paths changed by the most recent commit (the one commit_task just made), for the
    orientation brief. Graceful throughout: returns [] on an empty work_dir, a non-git worktree,
    any git error, or — when ``since`` (the pre-commit HEAD sha) is given and HEAD did not move —
    a task that produced no new commit. Read-only: no staging, no mutation."""
    if not work_dir:
        return []
    try:
        code, _ = await run_command("git rev-parse --is-inside-work-tree")
        if code != 0:
            return []
        code, head = await run_command("git rev-parse HEAD")
        head = (head or "").strip()
        if code != 0 or not head:
            return []
        if since is not None and head == since:
            return []                      # commit_task made no new commit → nothing to attribute
        code, out = await run_command("git diff-tree --no-commit-id --name-only -r HEAD")
        if code != 0:
            return []
        # Glyph's own bookkeeping rides along in the task's commit — the task tree under `.glyph/`
        # is rewritten as each task starts and ends — but it is not what the task produced. Listed
        # here, it went into the next task's brief as "[files: manifest.json, <a sibling's task
        # file>]", and a sub-agent that read that spent six turns editing the plan's manifest to
        # mark itself done, before it had been checked.
        return [ln.strip() for ln in out.splitlines()
                if ln.strip() and not ln.strip().startswith(".glyph/")]
    except Exception:
        return []


async def changed_paths(work_dir: str, *, run_command) -> list[str]:
    """Repo-relative paths the working tree has changed or added since the last commit.

    Used by the component boundary gate, which must judge a leaf BEFORE `commit_task` runs — so it
    reads the dirty tree rather than a commit. This is the honest enforcement point: it sees what
    was written no matter which tool wrote it (files, shell `sed`, `python`, an MCP server), because
    it never looks at how the write happened.

    Nothing is filtered out: every changed path is the person's file and the component gate judges
    it as one. Graceful: [] on an empty work_dir, a non-git worktree, or any git error."""
    if not work_dir:
        return []
    try:
        code, _ = await run_command("git rev-parse --is-inside-work-tree")
        if code != 0:
            return []
        code, out = await run_command("git status --porcelain -uall")
        if code != 0:
            return []
    except Exception:
        return []
    paths: list[str] = []
    for line in (out or "").splitlines():
        if len(line) <= 3:
            continue
        path = line[3:].strip()
        if " -> " in path:                       # rename: judge the destination
            path = path.split(" -> ", 1)[1]
        path = path.strip().strip('"')
        if path:
            paths.append(path)
    return paths


async def landed_paths(work_dir: str, pre: str, post: str) -> list[str]:
    """The paths a landing changed: `git diff --name-only pre post`, relative to `work_dir`, minus
    Glyph's own `.glyph/`. `pre`/`post` are the checkout's HEAD just before and after its
    fast-forward. After a landing the tree is clean, so `changed_paths` sees none of this — a plan
    leaf that landed on a branch is judged on what it landed. Read-only; [] on any git error."""
    if not (work_dir and pre and post) or pre == post:
        return []
    code, out = await _git(work_dir, "diff", "--name-only", "-z", "--relative", pre, post)
    if code != 0:
        return []
    return [p for p in out.split("\0") if p and not p.startswith(".glyph/")]


#: Above this, a dirty file is fingerprinted by size and mtime rather than read whole.
_HASH_LIMIT = 8 * 1024 * 1024
#: A git plumbing call that has not answered by now is not going to.
_GIT_TIMEOUT = 60.0


async def _git(root: str, *args: str) -> tuple[int, str]:
    """One git call in `root`, as argv, with the whole of its output.

    Not the run's `run_command`, on purpose, three ways. That runner sends anything `is_risky`
    matches to an approval card, and `is_risky` reads the command TEXT — so a project living under
    `/Users/me/web/sudo-helper` or `.../shutdown-timer` put an approval prompt in front of every leaf
    for a read-only `git status`. It caps what it captures, so a large dirty tree came back cut in
    the middle and was parsed as if it were whole. And it runs through a shell, which an argv exec
    does not need. Read-only plumbing, never gated, never cut."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", "-C", root, *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            async with asyncio.timeout(_GIT_TIMEOUT):
                out, _ = await proc.communicate()
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            return 124, ""
        return proc.returncode or 0, out.decode("utf-8", errors="surrogateescape")
    except (OSError, ValueError):
        return 127, ""


def _content_fingerprint(path: str) -> str:
    try:
        if os.path.isdir(path):
            return "dir"
        if not os.path.lexists(path):
            return "deleted"
        st = os.stat(path)
        if st.st_size > _HASH_LIMIT:
            return f"size:{st.st_size}:mtime:{st.st_mtime_ns}"
        h = hashlib.sha1()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 16), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return "unreadable"


async def _tops(roots) -> list[str]:
    """Each distinct repository the roots live in, by its top-level directory."""
    tops, seen = [], set()
    for root in roots or []:
        if not root or not os.path.isdir(root):
            continue
        code, top = await _git(root, "rev-parse", "--show-toplevel")
        top = (top or "").strip()
        if code != 0 or not top:
            continue
        real = os.path.realpath(top)
        if real not in seen:            # two parts inside one repository: read it once
            seen.add(real)
            tops.append(top)
    return tops


def _shown(top: str, path: str, base: str) -> str:
    return os.path.relpath(os.path.join(top, path), base) if base else path


def _is_work(path: str) -> bool:
    """Glyph's own bookkeeping (`.glyph/`) is not work; everything else in the repository is. A
    leftover `docs/atlas/` was excluded here while Glyph generated it — a task whose only output
    landed there then read as having done nothing."""
    return bool(path) and not path.startswith(".glyph/")


def _is_repository(path: str) -> bool:
    return os.path.isdir(path) and os.path.lexists(os.path.join(path, ".git"))


#: How deep a repository inside a repository inside … is still followed.
_NESTED_DEPTH = 3


def _status_paths(status: str) -> list[str]:
    fields = (status or "").split("\0")
    out, i = [], 0
    while i < len(fields):
        rec = fields[i]
        i += 1
        if len(rec) < 4:
            continue
        xy, path = rec[:2], rec[3:]
        if "R" in xy or "C" in xy:
            i += 1            # -z puts a rename's ORIGINAL path in the next field
        out.append(path)
    return out


async def _scan(roots) -> tuple[list[str], list[tuple[str, str]], bool]:
    """Every repository of the project — the roots' own, and the ones INSIDE them — with what is
    uncommitted in each: `(tops, [(top, path)], read_any)`.

    A repository inside a repository is one line in the outer `git status` (`?? web/`), which used to
    be fingerprinted as a directory: every file a task wrote inside a sub-project it had `git init`ed
    was invisible, and so were its commits. A clean submodule is not in the outer status at all, so
    those are found from `.gitmodules`: one that was already there has to have its HEAD recorded,
    or everything ever committed in it would later read as the task's own.
    """
    queue = [(t, 0) for t in await _tops(roots)]
    seen = {os.path.realpath(t) for t, _ in queue}
    tops: list[str] = []
    listed: list[tuple[str, str]] = []
    read_any = False

    def _enqueue(path: str, depth: int) -> None:
        real = os.path.realpath(path)
        if depth <= _NESTED_DEPTH and real not in seen and _is_repository(path):
            seen.add(real)
            queue.append((path, depth))

    while queue:
        top, depth = queue.pop(0)
        tops.append(top)
        code, status = await _git(top, "status", "--porcelain", "-uall", "-z")
        if code != 0:
            continue
        read_any = True
        for path in _status_paths(status):
            if not _is_work(path):
                continue
            full = os.path.join(top, path.rstrip("/"))
            if _is_repository(full):
                _enqueue(full, depth + 1)      # read in its own repository, file by file
                continue
            listed.append((top, path))
        if os.path.isfile(os.path.join(top, ".gitmodules")):
            _, mods = await _git(top, "config", "-f", ".gitmodules", "--get-regexp", r"\.path$")
            for line in (mods or "").splitlines():
                sub = line.partition(" ")[2].strip()
                # A cloned project's .gitmodules is its content, not ours: a path that climbs out
                # would have Glyph read — and count as the task's — a repository elsewhere on the
                # machine. Git refuses such paths itself.
                # Resolved, so a symlink that leads out is caught as well as `../` and absolute paths.
                if not sub or not _is_work(sub):
                    continue
                path = os.path.join(top, sub)
                inside = os.path.realpath(top)
                if os.path.commonpath([inside, os.path.realpath(path)]) != inside:
                    continue
                _enqueue(path, depth + 1)
    return tops, listed, read_any


async def worktree_fingerprint(roots, base: str) -> dict[str, str] | None:
    """Every uncommitted path across the project's repositories, with a fingerprint of its content.

    `changed_paths` answers "what is dirty in this one repository", and that was what judged whether
    a check was a task's own. Two ways it was the wrong question. In a repository Glyph does not
    commit to, work piles up, so a task inherited every earlier task's files as its own. And in a
    project made of several repositories (Acme is four siblings), `git status` in one of them
    sees nothing of the others, so a check that ran in a sibling could never be recognised at all.

    So: every root and every repository inside one, and a CONTENT fingerprint rather than a path list
    — a file that was already dirty when the task began and that the task then edited again is still
    the task's own, and only a before/after comparison of content can see that. Pair with
    `changed_between`, and with `committed_since` for what was committed in between.

    Paths are relative to `base` (the run's working directory), so a sibling reads `../web/x.json`.
    Glyph's own bookkeeping (`.glyph/`) is left out: it is not work.
    Hashing runs off the event loop — a dirty tree of large assets stalled the whole server.

    Returns None when NO root could be read — which is not the same as a clean tree, `{}`, and the
    caller has to be able to say which of the two it got.
    """
    tops, listed, read_any = await _scan(roots)
    if not tops or not read_any:
        return None

    def _hash_all():
        return {_shown(top, path, base): _content_fingerprint(os.path.join(top, path))
                for top, path in listed}

    return await asyncio.to_thread(_hash_all)


_EMPTY_TREES: dict[str, str] = {}


async def _empty_tree(top: str) -> str:
    """The id of the empty tree in this repository's object format (SHA-1 and SHA-256 differ)."""
    if top not in _EMPTY_TREES:
        code, out = await _git(top, "hash-object", "-t", "tree", os.devnull)
        tree = (out or "").strip()
        if code != 0 or not tree:
            return ""
        _EMPTY_TREES[top] = tree
    return _EMPTY_TREES[top]


async def _has_head(top: str) -> bool:
    code, _ = await _git(top, "rev-parse", "--verify", "-q", "HEAD")
    return code == 0


async def repository_heads(roots) -> dict[str, str]:
    """The commit each of the project's repositories is on right now, keyed by its top directory.

    A repository with nothing committed yet (`git init`, a clone of an empty repository) is recorded
    at the EMPTY TREE rather than left out: left out, a task that made the first commit itself — test
    and all — had no history to be measured against, and closed on its own test."""
    heads = {}
    for top in (await _scan(roots))[0]:
        code, sha = await _git(top, "rev-parse", "--verify", "-q", "HEAD")
        sha = (sha or "").strip()
        if code == 0 and sha:
            heads[top] = sha
        elif code == 1:
            tree = await _empty_tree(top)
            if tree:
                heads[top] = tree
    return heads


async def _head_at(top: str, when: str) -> str | None:
    """The commit `top` was on at `when`; the empty tree when nothing in it is that old; None when
    its history cannot be read."""
    if not await _has_head(top):
        return await _empty_tree(top) or None
    code, sha = await _git(top, "rev-list", "-1", f"--before={when}", "HEAD")
    if code != 0:
        return None
    return (sha or "").strip() or await _empty_tree(top) or None


async def repository_heads_at(roots, when: str) -> dict[str, str]:
    """The commit each repository was on at `when` (a date git understands, e.g. "2026-09-13
    19:26:30 +0000") — for a task that ran before its baseline was recorded. A repository with no
    commit from before then is recorded at the empty tree: everything in it came after. One whose
    history cannot be read is left out, and `committed_since` then dates it by the baseline's time."""
    heads = {}
    for top in (await _scan(roots))[0]:
        head = await _head_at(top, when)
        if head:
            heads[top] = head
    return heads


async def committed_since(heads: dict[str, str], base: str, roots=None, at: str = "") -> list[str] | None:
    """Every path a commit changed since `heads` were recorded, relative to `base`.

    A task can commit its own work — m5-01's sub-agent ran `git add -A && git commit` itself, test
    file and manifest entry included — and a fingerprint of the UNCOMMITTED tree can never see that.
    None when a recorded head cannot be compared any more (a branch switched, history rewritten):
    what was committed in between is then unknowable, and the caller has to say so.

    With `roots`, a repository missing from `heads` is dated by `at`, when the baseline was taken:
    what it held by then was not this task's. A part registered since, a submodule initialised later
    — their history was already there, and counting all of it made every manifest in them the task's
    own. A sub-project the task created itself has nothing older than `at`, so all of it counts. A
    baseline with no `at` counts all of it too. Recorded at the empty tree and still with no commit, a
    repository adds nothing — its files are all uncommitted, and the fingerprint sees those.
    """
    out: set[str] = set()
    recorded = set()

    async def _diff(top: str, since: str) -> bool:
        code, names = await _git(top, "diff", "--name-only", "-z", since, "HEAD")
        if code != 0:
            return False
        out.update(_shown(top, p, base) for p in (names or "").split("\0") if _is_work(p))
        return True

    for top, sha in (heads or {}).items():
        recorded.add(os.path.realpath(top))
        if not os.path.isdir(top):
            continue
        if sha == await _empty_tree(top) and not await _has_head(top):
            continue
        if not await _diff(top, sha):
            return None
    if roots is not None:
        for top in (await _scan(roots))[0]:
            if os.path.realpath(top) in recorded or not await _has_head(top):
                continue
            since = await _head_at(top, at) if at else await _empty_tree(top)
            if not since or not await _diff(top, since):
                return None
    return sorted(out)


async def project_repositories(roots) -> list[str]:
    """The repositories of the project by their top directory — the session's and each registered
    part's — in the order the roots were given. Not the repositories INSIDE them: a vendored clone in
    a single repository is not another place the work can be, and counted as one it made a
    single-repository project look in it. A path inside one belongs to the root around it."""
    return await _tops(roots)


def repositories_holding(paths, tops, base: str) -> list[str]:
    """Which of `tops` hold any of `paths` (relative to `base`, as `worktree_fingerprint` and
    `committed_since` write them — a sibling reads `../web/x.json`). A path belongs to the deepest
    repository it is inside. The repository holding `base` comes first, then the others in the
    order of `tops`: the session's own repository first if the work touched it."""
    if not paths or not tops:
        return []
    reals = [(t, os.path.realpath(t)) for t in tops]
    hit: set[str] = set()
    for p in paths:
        if not p:
            continue
        full = os.path.realpath(os.path.join(base, p) if base else p)
        owner = None
        for top, real in reals:
            if full == real or full.startswith(real.rstrip(os.sep) + os.sep):
                if owner is None or len(real) > len(owner[1]):
                    owner = (top, real)
        if owner is not None:
            hit.add(owner[0])
    if not hit:
        return []
    base_real = os.path.realpath(base) if base else ""

    def _holds_base(real: str) -> bool:
        return bool(base_real) and (base_real == real or base_real.startswith(real.rstrip(os.sep) + os.sep))

    own = [t for t, real in reals if t in hit and _holds_base(real)]
    own = sorted(own, key=lambda t: len(os.path.realpath(t)), reverse=True)[:1]
    return own + [t for t, _real in reals if t in hit and t not in own]


async def changes_since_note(top: str, since: str | None, *, limit: int = 12,
                             missing: str = "no starting point is known for this repository") -> str:
    """A short, observed account of what `top` holds since `since` (a commit): its commits and a
    `git diff --stat` of the tree against that commit, uncommitted work included. With no `since`
    only what is uncommitted now, introduced by `missing` — the caller's account of WHY there is no
    starting point (none recorded for the task, or none for this repository), which it alone knows.
    "" when git answers nothing at all."""
    lines: list[str] = []
    if since:
        code, log = await _git(top, "log", "--oneline", "--no-decorate", f"-{limit}", f"{since}..HEAD")
        commits = [ln for ln in (log or "").splitlines() if ln.strip()] if code == 0 else []
        if commits:
            lines.append("commits since this task started:")
            lines += [f"  {c}" for c in commits]
        code, stat = await _git(top, "diff", "--stat=100", since)
        stat_lines = [ln for ln in (stat or "").splitlines() if ln.strip()] if code == 0 else []
        if stat_lines:
            lines.append(f"git diff --stat {since[:10]} (committed and uncommitted):")
            lines += [f"  {ln.strip()}" for ln in stat_lines[-limit:]]
    else:
        code, st = await _git(top, "status", "--short")
        st_lines = [ln for ln in (st or "").splitlines() if ln.strip()] if code == 0 else []
        if st_lines:
            lines.append(f"{missing}; uncommitted now:")
            lines += [f"  {ln}" for ln in st_lines[:limit]]
    return "\n".join(lines)


async def changed_since(roots, base: str, when: str) -> list[str] | None:
    """Every path the project's repositories changed since `when` (a date as `repository_heads_at`
    takes it, "YYYY-MM-DD HH:MM:SS +0000"), relative to `base`: committed since then, or uncommitted
    and last written since then. A deletion counts — it has no date to be older than.

    What a finished plan produced, for a plan whose tasks recorded nothing: the files Glyph lists after
    its own commit are empty when a sub-agent ran `git commit` itself (session 8a388912: ten tasks of
    code, all read as "no files were produced at all"), and in every repository Glyph does not commit
    to. The history and the tree are there in all of them.

    An uncommitted file from before `when` is not counted: a repository Glyph does not commit to keeps
    whatever was lying around, and counting it would make "nothing was produced" impossible to see.
    None when `when` is not a date, a history cannot be compared, or no repository could be read —
    unknown, which the caller must not mistake for nothing.
    """
    from datetime import datetime
    try:
        since = datetime.strptime(when, "%Y-%m-%d %H:%M:%S %z").timestamp()
    except (TypeError, ValueError):
        return None
    heads = await repository_heads_at(roots, when)
    committed = await committed_since(heads, base, roots, at=when)
    if committed is None:
        return None
    tops, listed, read_any = await _scan(roots)
    if not tops or not read_any:
        return None

    def _written_since():
        out = []
        for top, path in listed:
            try:
                if os.lstat(os.path.join(top, path)).st_mtime < since:
                    continue
            except FileNotFoundError:
                pass
            except OSError:
                continue
            out.append(_shown(top, path, base))
        return out

    return sorted(set(committed) | set(await asyncio.to_thread(_written_since)))


def changed_between(before: dict[str, str] | None, after: dict[str, str] | None) -> list[str]:
    """What changed between two `worktree_fingerprint`s: new, edited again, or put back."""
    before, after = before or {}, after or {}
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


async def git_tree_snapshot(work_dir: str, *, run_command) -> str | None:
    """A content-sensitive fingerprint of the working tree, used by the plan executor's in-run
    idempotency guard: if a fresh identical attempt leaves this snapshot unchanged, retrying only
    reproduces the same result — so stop. Combines the changed/untracked PATH set (porcelain -uall)
    with the CONTENT of tracked worktree + staged changes (git diff / git diff --cached) AND the
    CONTENT of untracked (non-ignored) files, hashed via `git hash-object` (content-addressed,
    always available — no reliance on sha1sum/md5sum, which differ or are absent across platforms).

    The `-I{}` xargs form is deliberate: it runs the utility zero times when there are no untracked
    files (the common case), so it never invokes a bare/hanging `git hash-object` on empty input —
    unlike a plain `xargs -0 git hash-object`, whose empty-input behaviour is xargs-implementation
    dependent. Non-mutating throughout: no `git add`, no `-N`, read-only probes only.

    Each untracked file is hashed through a `sh -c '... || printf unreadable:%s'` shim rather than a
    bare `git hash-object {}`: a single unreadable untracked file (chmod 000, dangling symlink,
    socket/FIFO, a temp file that's locked mid-write) must NOT null the entire snapshot — that would
    silently weaken this always-on guard exactly when a build is producing odd byproducts. Readable
    files still contribute their real content hash (so a content edit still flips the fingerprint);
    unreadable ones fall back to a stable `unreadable:<path>` marker (so their mere presence is still
    reflected, without the transient read error aborting the probe). The shim always exits 0 (the
    `||` fallback branch is a `printf`, not a re-raise), so the overall pipeline's exit code no longer
    depends on any single untracked file's readability.

    Returns None when work_dir isn't a git worktree or the probe errors — the caller then falls back
    to today's behaviour (keep retrying). Before this fix, two attempts that wrote DIFFERENT content
    into the SAME still-untracked path yielded an identical snapshot (path-only), so the guard could
    stop one retry early in the greenfield-build case; hashing untracked content closes that gap."""
    if not work_dir:
        return None
    code, _ = await run_command("git rev-parse --is-inside-work-tree")
    if code != 0:
        return None
    code, out = await run_command(
        "git status --porcelain=v1 -uall; echo '=DIFF='; git diff --no-color; "
        "echo '=CACHED='; git diff --cached --no-color; "
        "echo '=UNTRACKED='; "
        "git ls-files --others --exclude-standard -z | xargs -0 -I{} sh -c "
        "'git hash-object \"$1\" 2>/dev/null || printf \"unreadable:%s\\n\" \"$1\"' _ {}")
    if code != 0:
        return None
    return out


#: The baseline stash leaves Glyph's own folder alone. `git stash push -u` took `.glyph/` with it —
#: in a repo where the task tree is tracked or merely untracked — so for as long as the baseline
#: command ran, the plan's task files were the committed ones or gone, and a stash that was never
#: popped (the run cancelled mid-command) kept the task tree AND the work in a stash nobody knew of.
_BASELINE_PATHSPEC = "-- . ':(exclude).glyph'"


_STASH_MESSAGE = "glyph-verify-before"


def _restore_now(work_dir: str, before: str, ours: str) -> None:
    """Put the baseline stash back synchronously — for a run being cancelled, where an `await` can
    itself be cancelled again (a loop shutting down) and the work would stay hidden in a stash.

    Waits for git to let go of the index first: a cancelled `await` does not stop the `git stash push`
    it was waiting on, and popping before that push has finished resetting the tree finds nothing to
    pop yet, or conflicts with the reset still in progress. Pops only a stash this run made."""
    import subprocess
    import time

    def git(*args, timeout=60):
        return subprocess.run(["git", *args], cwd=work_dir, capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
    try:
        gd = git("rev-parse", "--absolute-git-dir")
        lock = Path(gd.stdout.strip()) / "index.lock" if gd.returncode == 0 else None
        deadline = time.monotonic() + 120
        quiet = 0
        while lock is not None and time.monotonic() < deadline and quiet < 3:
            quiet = 0 if lock.exists() else quiet + 1
            time.sleep(0.2)
        top = git("rev-parse", "-q", "--verify", "refs/stash")
        cur = top.stdout.strip() if top.returncode == 0 else ""
        if not cur or cur == before or (ours and cur != ours):
            return
        if not ours and not git("log", "-1", "--format=%s", "refs/stash").stdout.strip().endswith(_STASH_MESSAGE):
            return
        if git("stash", "pop").returncode != 0:
            print(f"Glyph: could not restore the work from git stash {cur} ({_STASH_MESSAGE}) in "
                  f"{work_dir} — run `git stash pop` there")
    except (OSError, subprocess.SubprocessError):
        pass


async def _put_back(run_command, ours: str) -> bool:
    """Pop the baseline stash and confirm the work is back. A pop can refuse — the baseline command
    rewrote a file the work also changed (a `--fix` linter, a build that writes tracked output) —
    and then git KEEPS the stash while the run carries on with the work missing. The baseline
    command's leftovers are stashed aside (kept, never deleted), the work is applied by its sha, and
    its stash is dropped only after a clean apply. False when the work could not be put back."""
    code, _out = await run_command("git stash pop")
    _c, top = await run_command("git rev-parse -q --verify refs/stash")
    if code == 0 and top.strip() != ours:
        return True
    await run_command(f"git stash push -u -m glyph-baseline-leftovers {_BASELINE_PATHSPEC}")
    acode, _a = await run_command(f"git stash apply {ours}")
    if acode != 0:
        print(f"Glyph: the task's work is still in git stash {ours} ({_STASH_MESSAGE}) — it could "
              f"not be re-applied; run `git stash apply {ours}` in the project")
        return False
    lc, listing = await run_command("git stash list --format='%gd %H'")
    for line in (listing.splitlines() if lc == 0 else []):
        ref, _, sha = line.strip().partition(" ")
        if sha == ours:
            await run_command(f"git stash drop {ref}")
            break
    return True


async def run_on_baseline(work_dir: str, cmd: str, *, run_command) -> tuple[int, str] | None:
    """Run `cmd` against the pre-change (baseline) tree via git stash, returning (code, out) — or
    None when there is no baseline to compare against.

    Bucket 1b optimization: when `git status --porcelain` reports a fully clean tree (no tracked,
    staged, OR untracked changes), there is nothing to stash — the current tree already IS the
    baseline — so skip the stash push/pop round-trip entirely (pure overhead; 11× in the traced
    session) and return None. `git diff --quiet` alone is NOT enough here: it misses untracked new
    files, so a leaf that only creates files (the common project-build case) would look clean and
    skip the baseline stash. If the status probe itself errors, fall through to taking the stash
    (today's behaviour) — never skip protection on uncertainty. Behaviour when there ARE real
    changes (tracked, staged, or untracked) is unchanged.

    `.glyph/` is outside both the probe and the stash (see `_BASELINE_PATHSPEC`). A stash is only
    popped if one was really made: `git stash push` with nothing to save exits 0 without creating
    one, and popping then would apply the user's OWN older stash to their tree. A pop that fails to
    put the work back makes the baseline invalid (None), never a baseline that silently counts."""
    if not work_dir:
        return None
    try:
        code, out = await run_command(f"git status --porcelain {_BASELINE_PATHSPEC}")
        nothing_to_stash = (code == 0 and out.strip() == "")
    except Exception:
        nothing_to_stash = False          # uncertain → take the stash
    if nothing_to_stash:
        return None                        # current tree == baseline; nothing to compare
    before, ours, result = None, "", None
    push = None
    try:
        _c, b = await run_command("git rev-parse -q --verify refs/stash")
        before = b.strip() if _c == 0 else ""
        push = asyncio.ensure_future(run_command(f"git stash push -u -m {_STASH_MESSAGE} {_BASELINE_PATHSPEC}"))
        code, _ = await asyncio.shield(push)
        _c, a = await run_command("git rev-parse -q --verify refs/stash")
        after = a.strip() if _c == 0 else ""
        if code != 0 or not after or after == before:
            before = None                  # nothing of ours to put back
            return None                    # nothing was stashed: there is no baseline to reach
        ours = after
        try:
            result = await run_command(cmd)
        except Exception as e:
            result = (1, str(e))
    except Exception:
        result = None
    except BaseException:
        if push is not None and not push.done():
            try:                           # let git finish the push before touching the stash
                await asyncio.wait_for(asyncio.shield(push), 120)
            except BaseException:
                pass
        if before is not None:
            _restore_now(work_dir, before, ours)
            before = None
        raise
    finally:
        if ours and before is not None:
            try:
                if not await _put_back(run_command, ours):
                    result = None
            except Exception:
                _restore_now(work_dir, before, ours)
                result = None
            except BaseException:
                _restore_now(work_dir, before, ours)
                raise
    return result
