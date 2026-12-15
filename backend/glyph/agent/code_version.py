"""Which commit the code Glyph is running was checked out at — asked of git, never assumed.

Glyph runs from a working tree. Switch that tree to another branch while the server runs, and the
server keeps the modules it has already imported while the ones it has not yet imported come from
the new branch — or are gone. On 2026-09-23 a checkout moved to a branch that deleted
`glyph.agent.offers`, and two runs that had already answered failed at the end, importing it.
Nothing said the code on disk was no longer the code running.
"""
from __future__ import annotations

import os
import subprocess


def code_dir() -> str:
    """The directory the `glyph` package is imported from — the checkout this server runs."""
    import glyph
    return os.path.dirname(os.path.realpath(glyph.__file__))


def checkout_head(path: str | None = None) -> str | None:
    """What git holds for the directory `path` (default: Glyph's own code) at HEAD — its tree — or
    None when it is not in a git checkout or git cannot answer. Best effort: None is "unknown",
    never an error.

    The directory's tree, not the commit: a commit that touches only the frontend leaves the code
    this server runs as it was. Comparing commits told a running session "restart Glyph, runs may
    fail" after a change to a top-bar pill, and the run was stopped a minute later (26/9)."""
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD:./"], cwd=path or code_dir(),
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    head = out.stdout.strip()
    return head if out.returncode == 0 and head else None
