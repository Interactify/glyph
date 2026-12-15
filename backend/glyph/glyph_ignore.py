"""Glyph's own ignore rule for a repository's `.glyph/`.

`.glyph/` holds two kinds of thing. What GLYPH keeps while working — task trees, a brief, a marker —
is per machine and rewritten constantly; it stays out of git. What the REPOSITORY declares about
itself — how it starts (`dev-env.yaml`, where a stand-in is declared), the tests that cross its seams
(`seams/`) and its recorded journeys (`journeys/`) — is hand-written, reviewed, and must travel with
the code: a stand-in that exists on one checkout is not one the project carries.

So Glyph writes `.glyph/.gitignore` — everything in `.glyph/` ignored except those declarations —
whenever it writes its own files there (the task-tree store). The file ignores itself, like the
task tree's own rule: a Glyph file appearing as untracked in the person's `git status` would read as
a change of theirs, so it is written on each machine rather than expected from a clone.

A repository that already ignores `.glyph` in a file of its own (its tracked `.gitignore`,
`.git/info/exclude`, a global excludes file) is never edited: `ignored_declarations` names the exact
line and what to change it to, and the gap list keeps it until someone does.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

#: What the repository declares about itself inside `.glyph/`: kept in git.
KEEP = ("dev-env.yaml", "seams/", "journeys/")

HEADER = "# Written by Glyph."
NESTED = (f"{HEADER} Glyph's own working files in .glyph/ stay out of git; what this repository\n"
          "# declares about itself — how it starts (dev-env.yaml), the tests that cross its seams\n"
          "# (seams/) and its recorded journeys (journeys/) — is committed with the code.\n"
          "*\n"
          "!dev-env.yaml\n"
          "!seams/\n"
          "!seams/**\n"
          "!journeys/\n"
          "!journeys/**\n")

def write_nested_ignore(glyph_dir: str | Path) -> bool:
    """`<repo>/.glyph/.gitignore`, written when absent or when it is an older one of Glyph's own; a
    hand-written one is left alone. True when it wrote. Never raises."""
    try:
        path = Path(glyph_dir) / ".gitignore"
        if path.is_file():
            current = path.read_text(encoding="utf-8")
            if current == NESTED or not current.startswith(HEADER):
                return False
        Path(glyph_dir).mkdir(parents=True, exist_ok=True)
        path.write_text(NESTED, encoding="utf-8")
        return True
    except OSError:
        return False


def _git(root: str, *argv: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(["git", "-C", root, *argv], capture_output=True, text=True, timeout=30,
                          env=env, stdin=subprocess.DEVNULL)


def _declared(root: Path) -> list[str]:
    """The declaration paths present in this checkout (part-relative)."""
    out = []
    glyph = root / ".glyph"
    if (glyph / "dev-env.yaml").is_file():
        out.append(".glyph/dev-env.yaml")
    for sub in ("seams", "journeys"):
        d = glyph / sub
        if d.is_dir():
            out += [f".glyph/{sub}/{f.name}" for f in sorted(d.iterdir()) if f.is_file()]
    return out


def _ignored_by(root: str, rels: list[str]) -> dict[str, str]:
    """rel -> `source:line:pattern` for each path git ignores (`check-ignore -v`, a read)."""
    if not rels:
        return {}
    try:
        res = _git(root, "check-ignore", "-v", "--no-index", *rels)
    except (OSError, subprocess.SubprocessError):
        return {}
    out = {}
    for line in res.stdout.splitlines():
        meta, _, path = line.partition("\t")
        if path and not meta.split(":")[-1].startswith("!"):
            out[path.strip()] = meta
    return out


CHANGE_TO = "`.glyph/*` followed by `!.glyph/dev-env.yaml`, `!.glyph/seams/` and `!.glyph/journeys/`"


def ignored_declarations(root: str) -> list[dict]:
    """Each rule that makes git ignore one of this checkout's declarations, with the exact line to
    change — `{"rule", "pattern", "files", "said"}`. Nothing is written: a rule in the person's own
    files (their tracked `.gitignore`, `.git/info/exclude`, a global excludes file) is theirs to
    change. The one exception is an older `.glyph/.gitignore` of Glyph's own, which is brought up to
    date. [] when nothing ignores a declaration. Never raises."""
    try:
        base = Path(root)
        if not root or not (base / ".git").exists():
            return []
        declared = _declared(base)
        ignored = _ignored_by(root, declared)
        own = base / ".glyph" / ".gitignore"
        if any(meta.startswith(".glyph/.gitignore:") for meta in ignored.values()):
            if write_nested_ignore(base / ".glyph"):         # Glyph's own, and out of date
                ignored = _ignored_by(root, declared)
        by_rule: dict[str, list[str]] = {}
        for rel, meta in sorted(ignored.items()):
            by_rule.setdefault(meta, []).append(rel)
        out = []
        for meta, files in by_rule.items():
            source, line, pattern = (meta.rsplit(":", 2) + ["", ""])[:3]
            more = f" and {len(files) - 1} more" if len(files) > 1 else ""
            nested = source.endswith(".glyph/.gitignore") and own.is_file()
            fix = ("remove that line" if nested else f"change that line to {CHANGE_TO}")
            out.append({"rule": f"{source}:{line}", "pattern": pattern, "files": files,
                        "said": f"{source} line {line} (`{pattern}`) makes git ignore "
                                f"{files[0]}{more}, so it cannot be committed; {fix}. Glyph does "
                                "not edit that file."})
        return out
    except Exception as e:                                  # noqa: BLE001 — never the reason a run fails
        return [{"rule": "", "pattern": "", "files": [],
                 "said": f"could not check whether .glyph is ignored ({type(e).__name__})."}]
