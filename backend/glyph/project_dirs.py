"""Where a project actually is, when it is not the folder Glyph was handed.

A project folder often holds more than one thing — `game/` beside `docs/` and `art/`, a frontend
beside a backend — and the thing a tool needs sits ONE folder down. Four separate lookups in Glyph
each assumed it sat at the root: the build checks (`accept_runner.detect_project_checks`), the
deliverable census, and — the one this module was written for — every Godot lookup: the editor the
dev environment opens, the Fennara server provisioned for it, the engine a run detects and the
addon its preflight checks. On a machine where the game lived in a subfolder, Glyph never opened the
editor, never created the Fennara integration, and told the model the addon was missing.

The rule, in one place so the lookups cannot disagree: the root itself wins when it holds the
marker; otherwise the direct subfolders that hold it, in name order, skipping what is never a
project, capped. One level, because a project three folders deep is for a person to name.
Filesystem errors are swallowed per folder — one unreadable sibling must not cost the others.
"""
from __future__ import annotations

import os

#: Folders that are never a project of their own, however they look inside.
NOT_A_PROJECT = frozenset({"node_modules", "vendor", "dist", "build", "out", "target", "venv",
                           ".venv", "__pycache__", ".git", ".glyph", "coverage", ".next", ".cache"})
#: How many sibling projects one root may yield. Three is a monorepo's frontend, backend and admin;
#: nine is not a project, it is a folder of projects.
MAX_SUBPROJECTS = 3


def subprojects(base: str, marker: str) -> list[tuple[str, str]]:
    """`[("", base)]` when `base/marker` exists; otherwise `[(sub, base/sub), ...]` for each direct
    subfolder that holds it (sorted, capped); `[]` when there is none or `base` cannot be read."""
    base = str(base or "").strip()
    if not base:
        return []
    base = os.path.abspath(os.path.expanduser(base))
    try:
        if os.path.isfile(os.path.join(base, marker)):
            return [("", base)]
        names = sorted(os.listdir(base))
    except OSError:
        return []
    out: list[tuple[str, str]] = []
    for name in names:
        if name.startswith(".") or name in NOT_A_PROJECT:
            continue
        path = os.path.join(base, name)
        try:
            if os.path.isdir(path) and os.path.isfile(os.path.join(path, marker)):
                out.append((name, path))
        except OSError:
            continue
        if len(out) >= MAX_SUBPROJECTS:
            break
    return out


def godot_project_dirs(base: str) -> list[tuple[str, str]]:
    """The Godot projects at `base`: itself, or up to three direct subfolders with a project.godot.
    `sub` is "" for the root and the subfolder's name otherwise — the label a server name and an
    editor service name carry, so each Godot folder has one stable identity everywhere."""
    return subprojects(base, "project.godot")
