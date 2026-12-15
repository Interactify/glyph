"""Does the `git` Glyph will run actually run? Checked once, when the server starts.

On 2026-09-27 the person's Mac moved to macOS 27, which has no Rosetta. An old Intel Homebrew in
/usr/local came first in PATH, and its `git` died with "bad CPU type in executable" on every call.
Every git question Glyph asks broke with it: whether a folder is a repository (so tasks never ran
side by side), the before/after snapshots a task is judged by, the Changes tab, branch mode. Nothing
said so, except one verifier's aside in a note.

So: run `git --version` the way Glyph's own subprocesses will. When it fails, find a git that does
run (the rest of PATH first, then the two places macOS keeps one), put it first for Glyph's own
processes only — a private folder holding a `git` link, so no other tool changes — and say so, in
words the person can act on. Glyph works either way; the person learns their PATH is broken.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass

#: Where a working copy is usually found on a Mac when the first one on PATH is dead.
_FALLBACKS = {"git": ("/opt/homebrew/bin/git", "/usr/bin/git"), "tmux": ("/opt/homebrew/bin/tmux",)}

#: What each tool is for, in the notice: what stops working when it does not run.
_WHAT_BREAKS = {
    "git": "everything that asks git — the Changes tab, before/after snapshots, running plan tasks "
           "side by side",
    "tmux": "the dev servers Glyph starts for a project (Dev env, preview)",
}


@dataclass
class GitCheck:
    ok: bool
    #: The git the PATH resolves to ("" when there is none at all).
    first: str
    #: Why it did not run ("" when it did).
    error: str = ""
    #: A git that does run, when `first` does not ("" when none was found).
    working: str = ""


def _runs(prog: str) -> str:
    """"" when `prog -V`/`--version` runs, else why it did not."""
    flag = "-V" if os.path.basename(prog) == "tmux" else "--version"
    try:
        out = subprocess.run([prog, flag], capture_output=True, text=True, timeout=10)
    except OSError as exc:              # "bad CPU type in executable" is errno 86 on macOS
        return exc.strerror or str(exc)
    except subprocess.TimeoutExpired:
        return "it did not answer within 10 seconds"
    if out.returncode != 0:
        return (out.stderr or out.stdout or f"exit {out.returncode}").strip()[:300]
    return ""


def check_tool(name: str, path: str | None = None,
               fallbacks: tuple[str, ...] | None = None) -> GitCheck:
    """Whether the `name` on `path` (default: this process's PATH) runs, and if not, one that does."""
    path = os.environ.get("PATH", "") if path is None else path
    fallbacks = _FALLBACKS.get(name, ()) if fallbacks is None else fallbacks
    first = shutil.which(name, path=path) or ""
    if not first:
        error = f"there is no {name} on PATH"
    else:
        error = _runs(first)
        if not error:
            return GitCheck(ok=True, first=first)
    seen = {os.path.realpath(first)} if first else set()
    candidates = [os.path.join(d, name) for d in path.split(os.pathsep) if d] + list(fallbacks)
    for cand in candidates:
        real = os.path.realpath(cand)
        if real in seen or not os.path.isfile(cand) or not os.access(cand, os.X_OK):
            continue
        seen.add(real)
        if not _runs(cand):
            return GitCheck(ok=False, first=first, error=error, working=cand)
    return GitCheck(ok=False, first=first, error=error)


def check_git(path: str | None = None, fallbacks: tuple[str, ...] | None = None) -> GitCheck:
    return check_tool("git", path, fallbacks)


def use_working_git(check: GitCheck, bin_dir: str, name: str = "git") -> bool:
    """Put `check.working` first for Glyph's own processes: a `name` link in `bin_dir`, and
    `bin_dir` at the front of this process's PATH. Only that tool changes — not every other tool
    that happens to sit beside the working one. False when there is nothing to use."""
    if check.ok or not check.working:
        return False
    os.makedirs(bin_dir, exist_ok=True)
    link = os.path.join(bin_dir, name)
    if os.path.lexists(link):
        os.remove(link)
    os.symlink(check.working, link)
    parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p and p != bin_dir]
    os.environ["PATH"] = os.pathsep.join([bin_dir, *parts])
    return True


def notice_title(name: str = "git") -> str:
    """The notice's title — also how a repeat is recognised, so a restart does not add another."""
    return f"{name} on this Mac does not run"


#: The git notice's title (kept as a name: the boot check and its tests use it).
NOTICE_TITLE = notice_title("git")


def notice_body(check: GitCheck, name: str = "git") -> str:
    """What the person is told: what failed, what Glyph does about it, and what to change."""
    said = [f"`{check.first or name}` fails: {check.error}."]
    if check.working:
        said.append(f"Glyph uses `{check.working}` for its own work instead, so "
                    f"{_WHAT_BREAKS.get(name, 'what needs it')} keep working.")
    else:
        said.append(f"Glyph found no {name} that runs, so {_WHAT_BREAKS.get(name, 'what needs it')} "
                    "is not working.")
    said.append(f"Your terminal and other programs still get the broken one while it comes first in "
                f"PATH. `which -a {name}` in a terminal shows the order; remove or reorder the broken "
                "one (an Intel build cannot run on a Mac without Rosetta), or install a native one "
                f"(`/opt/homebrew/bin/brew install {name}`), then restart Glyph.")
    return " ".join(said)
