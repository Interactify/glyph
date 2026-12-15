"""A copy of each file a command names that git could not give back, taken before it runs.

On 24/10 a shell Python edit emptied REMEDIATION_PLAN.md: `open(p, 'w')` truncated it, then the
write raised on a lone surrogate. The file sat in no repository — Glyph had said so itself, twice
that evening — and nothing had a copy, so the run could only confess. A shell cannot be confined by
reading its text, and refusing on a guess blocks real work (guards audit 26/9), so nothing here
refuses or rewrites anything: the command runs exactly as written. What changes is that the bytes
are somewhere first, and a result where a named file came out empty or much smaller says where.

Which files: every token of the command that resolves to an existing regular file — against the
working directory and against each `cd` target in the command, since `cd /x && python3 - <<PY …
p='PLAN.md'` was the incident's own shape. Git can restore a file it tracks with no uncommitted
change; every other file is copied. Copies are content-addressed per session, so a file read twenty
times is kept once, and removed after KEEP_DAYS.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from glyph import config

#: A file larger than this is not copied — a database or a build artefact, not a document.
MAX_BYTES = 5 * 1024 * 1024
#: At most this many files copied for one command; a command naming more is a sweep, not an edit.
MAX_FILES = 40
#: At most this many distinct tokens looked at — a heredoc can hold thousands of words.
MAX_TOKENS = 600
KEEP_DAYS = 14
#: A named file that came out below this share of its size is said; above it, nothing is.
SHRUNK = 0.5

_TOKEN = re.compile(r"""[^\s'"`;|&<>(){}\[\]=,]+""")
_CD = re.compile(r"""(?:^|[;&|(\n])\s*cd\s+(?:"([^"]+)"|'([^']+)'|([^\s;&|)]+))""")
_last_prune = 0.0


@dataclass
class Kept:
    """What was copied before one command: (file, copy, size before) per file."""
    files: list[tuple[Path, Path, int]] = field(default_factory=list)

    def after(self) -> str | None:
        """A line for the result when a copied file is gone, empty or much smaller; else None."""
        said = []
        for f, copy, before in self.files:
            try:
                now = f.stat().st_size
            except OSError:
                now = None
            if now is not None and now >= before * SHRUNK:
                continue
            what = "is gone" if now is None else f"is {now:,} bytes now"
            said.append(f"{f} was {before:,} bytes before this command and {what}. Glyph kept a "
                        f"copy from just before it ran: {copy} — if that was not intended, put it "
                        f"back with: cp '{copy}' '{f}'")
        return "\n".join(said) or None


def _bases(command: str, cwd: str | None) -> list[Path]:
    """Where a relative name may live: the working directory and each `cd` target. Without a
    working directory only absolute `cd` targets count — the process's own is Glyph's folder."""
    here = Path(os.path.expanduser(cwd)) if cwd else None
    out = [here] if here else []
    for m in _CD.finditer(command):
        raw = os.path.expanduser(next(g for g in m.groups() if g))
        if os.path.isabs(raw):
            d = Path(raw)
        elif here is not None:
            d = here / raw
        else:
            continue
        if d not in out:
            out.append(d)
    return out


def _named_files(command: str, cwd: str | None) -> list[Path]:
    """Existing regular files the command's words name, at most MAX_FILES, none of Glyph's own."""
    home = os.path.realpath(config.GLYPH_HOME)
    bases = _bases(command, cwd)
    seen, out = set(), []
    tokens = list(dict.fromkeys(_TOKEN.findall(command)))[:MAX_TOKENS]
    for tok in tokens:
        if tok.startswith("-") or "$" in tok or len(tok) > 1024:
            continue
        tok = os.path.expanduser(tok)
        for base in ([Path("/")] if os.path.isabs(tok) else bases):
            try:
                p = Path(os.path.realpath(base / tok))
                st = p.stat()
            except (OSError, ValueError):
                continue
            if not p.is_file() or st.st_size == 0 or st.st_size > MAX_BYTES or p in seen:
                continue
            if ".git" in p.parts or str(p) == home or str(p).startswith(home + os.sep):
                continue
            seen.add(p)
            out.append(p)
            break
        if len(out) >= MAX_FILES:
            break
    return out


def _git(cwd: Path, *args: str) -> str | None:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None


def _restorable(files: list[Path]) -> set[Path]:
    """The files git can give back as they are now: tracked, with no uncommitted change. A failing
    git says nothing is restorable — a copy too many costs a few kilobytes, one too few is the loss."""
    tops: dict[Path, Path | None] = {}
    by_top: dict[Path, list[Path]] = {}
    for f in files:
        d = f.parent
        if d not in tops:
            top = _git(d, "rev-parse", "--show-toplevel")
            tops[d] = Path(os.path.realpath(top.strip())) if top else None
        if tops[d] is not None:
            by_top.setdefault(tops[d], []).append(f)
    out = set()
    for top, fs in by_top.items():
        rels = [str(f.relative_to(top)) for f in fs if f.is_relative_to(top)]
        if not rels:
            continue
        tracked = _git(top, "ls-files", "-z", "--", *rels)
        changed = _git(top, "status", "--porcelain", "-z", "--", *rels)
        if tracked is None or changed is None:
            continue
        dirty = {e[3:] for e in changed.split("\0") if len(e) > 3}
        out |= {top / r for r in tracked.split("\0") if r and r not in dirty}
    return out


def _take(command: str, cwd: str | None, session_id: str | None) -> Kept:
    kept = Kept()
    files = _named_files(command, cwd)
    if not files:
        return kept
    safe = _restorable(files)
    files = [f for f in files if f not in safe]
    if not files:
        return kept
    root = Path(config.GLYPH_HOME) / "snapshots" / (session_id or "no-session")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.utime(root)          # a session still working is not old, whatever its copies' age
    for f in files:
        try:
            data = f.read_bytes()
            copy = root / f"{hashlib.sha256(data).hexdigest()[:16]}-{f.name}"
            if not copy.exists():
                tmp = copy.with_name(copy.name + ".part")
                tmp.write_bytes(data)
                os.replace(tmp, copy)
            kept.files.append((f, copy, len(data)))
        except OSError:
            continue
    return kept


def prune(force: bool = False) -> None:
    """Remove each session's copies once its folder is KEEP_DAYS old; at most once an hour."""
    global _last_prune
    now = time.time()
    if not force and now - _last_prune < 3600:
        return
    _last_prune = now
    root = Path(config.GLYPH_HOME) / "snapshots"
    try:
        sessions = list(root.iterdir())
    except OSError:
        return
    for s in sessions:
        try:
            if s.is_dir() and now - s.stat().st_mtime > KEEP_DAYS * 86400:
                shutil.rmtree(s, ignore_errors=True)
        except OSError:
            continue


async def before(command: str, cwd: str | None, session_id: str | None) -> Kept:
    """Copy what the command names that git cannot restore. Never raises: a copy that cannot be
    taken must not stop the command — it ran without one for months."""
    try:
        kept = await asyncio.to_thread(_take, command, cwd, session_id)
        await asyncio.to_thread(prune)
        return kept
    except Exception:
        return Kept()


def say(kept: Kept, result: dict) -> dict:
    """Put the line on the result when there is one to say."""
    try:
        note = kept.after()
    except Exception:
        note = None
    if note and isinstance(result, dict):
        result["safety_copy"] = note
    return result
