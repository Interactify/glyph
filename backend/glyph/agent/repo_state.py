"""What a run leaves behind in its repositories — asked of git, not claimed in prose.

A five-hour session reported 13/13 tasks complete (2026-09-20) and left `acme-socket-redis`
with the change that makes the socket reach Redis uncommitted, and its one commit unpushed. The
same session had left the other repository that way earlier the same day. Both times a person had
to go and look.

`verification.py` already mentions uncommitted work — as an instruction to the model to check.
This asks git instead, because git's answer is true and free and the model's is neither.

It INFORMS; it does not block. Two compiled CSS files nobody meant to commit are not a reason to
refuse a finished run, and a guard that cries wolf gets clicked through.
"""
from __future__ import annotations

import hashlib
import os
import subprocess


def _git(root: str, *args: str) -> str | None:
    """A git command's stdout, or None when it failed or git is not there. Without optional locks:
    a `git status` that refreshes the index takes index.lock, and this is asked beside the agents'
    own git commands (checkout_watch), which would then fail on it."""
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    try:
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=15,
                             env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


def _toplevel(path: str) -> str | None:
    """The repository `path` belongs to, or None. Works for a file as well as a directory."""
    start = path if os.path.isdir(path) else os.path.dirname(path) or "."
    if not os.path.isdir(start):
        return None
    out = _git(start, "rev-parse", "--show-toplevel")
    return out.strip() if out else None


def outstanding_work(roots: list[str]) -> list[dict]:
    """Per repository among `roots`, what has not been committed or pushed. Clean ones are left
    out entirely, so an empty list means there is nothing to say."""
    rows: list[dict] = []
    seen: set[str] = set()
    for root in roots:
        top = _toplevel(root or "")
        if not top or top in seen:
            continue
        seen.add(top)
        status = _git(top, "status", "--porcelain")
        if status is None:
            continue
        # `XY path` — the last field is the path; a rename prints `old -> new`, and the new name
        # is the one that is uncommitted.
        uncommitted = [ln[3:].split(" -> ")[-1].strip().strip('"')
                       for ln in status.splitlines() if ln.strip()]
        branch = (_git(top, "rev-parse", "--abbrev-ref", "HEAD") or "").strip() or None
        upstream = _git(top, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
        upstream = upstream.strip() if upstream else None
        unpushed = 0
        if upstream:
            count = _git(top, "rev-list", "--count", f"{upstream}..HEAD")
            unpushed = int(count.strip()) if count and count.strip().isdigit() else 0
        if uncommitted or unpushed or upstream is None:
            rows.append({"root": top, "branch": branch, "upstream": upstream,
                         "uncommitted": uncommitted, "unpushed": unpushed})
    return rows


#: Most uncommitted entries a repository's snapshot looks at one by one. Past it nothing is
#: statted — only git's own lines are compared, and the note says the comparison was coarse.
_ENTRY_CAP = 2000
#: Most entries the walk of one untracked folder looks at. Past it, only the folder's line counts.
_DIR_WALK_CAP = 300


def _fingerprint(path: str, budget: list[int]) -> str | None:
    """What stands at `path`, cheaply: size and modification time, never the bytes. That tells
    "the run changed this" from "untouched" for the cost of one stat — though a `touch` with no
    edit now reads as a change (accepted: it errs toward naming a file, never toward hiding one).

    A folder — git lists a new untracked folder as ONE entry — is fingerprinted by a walk of at
    most `_DIR_WALK_CAP` entries, so a file added inside a folder that was already untracked still
    shows. None when the walk (or the repository's `budget` of stats) ran out: then only git's
    line for the path is compared."""
    try:
        st = os.lstat(path)
    except OSError:
        return "gone"
    budget[0] -= 1
    if not os.path.isdir(path) or os.path.islink(path):
        return f"{st.st_size}:{st.st_mtime_ns}"
    seen: list[str] = []
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames.sort()
        for name in sorted(filenames) + dirnames:
            if len(seen) >= _DIR_WALK_CAP or budget[0] <= 0:
                return None
            full = os.path.join(dirpath, name)
            try:
                s = os.lstat(full)
            except OSError:
                continue
            budget[0] -= 1
            seen.append(f"{os.path.relpath(full, path)}:{s.st_size}:{s.st_mtime_ns}")
    return hashlib.sha1("\n".join(seen).encode("utf-8", "surrogateescape")).hexdigest()


def _dirty(top: str) -> tuple[dict[str, tuple[str, str | None]], bool] | None:
    """Every uncommitted entry in the repository at `top`: `{path: (status letters, fingerprint)}`,
    and whether the comparison will be coarse (some fingerprint unknown). git's default untracked
    listing, so a new folder is one entry. `-z` because a quoted or renamed name is otherwise
    guessed at. Past `_ENTRY_CAP` entries nothing is statted at all."""
    out = _git(top, "status", "--porcelain", "-z")
    if out is None:
        return None
    entries = out.split("\0")
    lines: list[tuple[str, str]] = []
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        xy, path = entry[:2], entry[3:]
        if xy[0] in "RC" or xy[1] in "RC":
            i += 1        # a rename's or copy's original name follows; the new one is the one left
        lines.append((xy, path))
    if len(lines) > _ENTRY_CAP:
        return {path: (xy, None) for xy, path in lines}, True
    budget = [_ENTRY_CAP]
    files = {path: (xy, _fingerprint(os.path.join(top, path), budget) if budget[0] > 0 else None)
             for xy, path in lines}
    return files, any(fp is None for _xy, fp in files.values())


def snapshot(roots: list[str]) -> dict[str, dict]:
    """The state of every repository among `roots`, keyed by its top level: which branch, which
    upstream, which commits are not pushed, and every uncommitted entry with its fingerprint.

    Taken when a run starts and again when it ends; `difference` says what the run did in between.
    A root that is not in a repository, or a repository git cannot read, is left out. Bounded: at
    most `_ENTRY_CAP` stats per repository, and no file is ever read."""
    state: dict[str, dict] = {}
    for root in roots:
        top = _toplevel(root or "")
        if not top or top in state:
            continue
        dirty = _dirty(top)
        if dirty is None:
            continue
        files, coarse = dirty
        branch = (_git(top, "rev-parse", "--abbrev-ref", "HEAD") or "").strip() or None
        upstream = _git(top, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
        upstream = upstream.strip() if upstream else None
        unpushed: list[str] = []
        if upstream:
            unpushed = (_git(top, "rev-list", f"{upstream}..HEAD") or "").split()
        state[top] = {"branch": branch, "upstream": upstream, "unpushed": unpushed,
                      "files": files, "coarse": coarse}
    return state


def _same(old: tuple[str, str | None] | None, new: tuple[str, str | None]) -> bool:
    """Whether an entry is as it was. An unknown fingerprint on either side compares git's line
    (status letters and path) alone."""
    if old is None or old[0] != new[0]:
        return False
    return old[1] is None or new[1] is None or old[1] == new[1]


def difference(before: dict[str, dict], after: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    """What changed between two snapshots, as `(rows, already)`.

    `rows` has the shape `outstanding_work` returns, so `describe` reads it — but holds only what
    moved: a file uncommitted now that was not uncommitted before, or that holds something else
    now; the unpushed commits that were not there before; and a branch with no upstream only when
    it is not the branch that already had none. A repository the first snapshot does not know is
    wholly new to the run.

    `already` is, per repository, how many entries were uncommitted before the run and are
    as they were — dirt the run found, not dirt it made. Never part of `rows`."""
    rows: list[dict] = []
    already: list[dict] = []
    for top, now in after.items():
        was = before.get(top)
        old_files = (was or {}).get("files") or {}
        uncommitted = [p for p, e in now["files"].items() if not _same(old_files.get(p), e)]
        untouched = len(now["files"]) - len(uncommitted)
        coarse = bool(now.get("coarse") or (was or {}).get("coarse"))
        seen = set((was or {}).get("unpushed") or [])
        unpushed = sum(1 for sha in now["unpushed"] if sha not in seen)
        no_upstream = now["upstream"] is None and not (
            was is not None and was["upstream"] is None and was["branch"] == now["branch"])
        if uncommitted or unpushed or no_upstream:
            rows.append({"root": top, "branch": now["branch"], "upstream": now["upstream"],
                         "uncommitted": uncommitted, "unpushed": unpushed, "coarse": coarse})
        if untouched:
            already.append({"root": top, "files": untouched})
    return rows, already


def describe_already(already: list[dict]) -> str:
    """One line per repository for the dirt a run found and did not touch. "" when there is none."""
    return "\n".join(f"• {os.path.basename(a['root']) or a['root']}: {a['files']} file"
                     f"{'s' if a['files'] != 1 else ''}" for a in already)


def _in_git_dir(path: str) -> bool:
    """Whether `path` is inside a repository's git dir (`.git/refs/heads`, `.git/packed-refs`).
    `--show-toplevel` fails there, which reads as "no repository" — but it is the repository's own
    bookkeeping, never work a person left. Asks from the nearest folder that exists, because a path
    the run only named (a `packed-refs` that was never there) has no folder of its own."""
    start = path if os.path.isdir(path) else os.path.dirname(path)
    while start and not os.path.isdir(start):
        parent = os.path.dirname(start)
        if parent == start:
            return False
        start = parent
    if not start:
        return False
    out = _git(start, "rev-parse", "--is-inside-git-dir")
    return bool(out) and out.strip() == "true"


def unversioned(paths: list[str]) -> list[str]:
    """Those of `paths` that belong to no repository at all — work a clone cannot recover. A path
    inside a git dir belongs to that repository, so it is never one of them."""
    out: list[str] = []
    for path in paths:
        if path and path not in out and _toplevel(path) is None and not _in_git_dir(path):
            out.append(path)
    return out


def describe(rows: list[dict], loose: list[str], max_files: int = 6) -> str:
    """One line per repository, and one for anything outside them all. "" when there is nothing."""
    if not rows and not loose:
        return ""
    lines: list[str] = []
    for row in rows:
        name = os.path.basename(row["root"]) or row["root"]
        parts: list[str] = []
        files = row["uncommitted"]
        if files:
            shown = ", ".join(files[:max_files])
            if len(files) > max_files:
                shown += f", +{len(files) - max_files} more"
            parts.append(f"{len(files)} uncommitted ({shown})")
        if row["unpushed"]:
            parts.append(f"{row['unpushed']} unpushed to {row['upstream']}")
        if row["upstream"] is None:
            parts.append(f"branch {row['branch']} has no upstream — nowhere to push")
        if row.get("coarse"):
            parts.append("compared coarsely (too many uncommitted entries to look at each one) — "
                         "a further change to a file that was already uncommitted may not show")
        lines.append(f"• {name} [{row['branch']}]: " + "; ".join(parts))
    for path in loose[:max_files]:
        lines.append(f"• {path} — in no repository, so a clone cannot recover it")
    return "\n".join(lines)
