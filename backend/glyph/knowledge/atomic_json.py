"""One JSON object in one file: written atomically, and never lost silently when it cannot be read.

Shared by the small per-project records that live in a project's Glyph dir (`project_facts.json`,
`business_picture.json`). A write goes to a `.tmp` file in the same directory and is renamed into
place, so a crash or a full disk mid-write never leaves a truncated file. A file that fails to parse
(bad JSON, not an object, not UTF-8) reads as empty rather than raising — but it is kept: moved to
`<name>.bak`, and a later corruption to `.bak.1`, `.bak.2`, … so no backup overwrites an earlier one.

Layer-pure: stdlib only.
"""
from __future__ import annotations

import json
from pathlib import Path


def quarantine(path: Path) -> None:
    """Move an unreadable `path` aside to the first free `.bak`, `.bak.1`, `.bak.2`, …"""
    bak = path.with_name(path.name + ".bak")
    target, n = bak, 0
    while target.exists():
        n += 1
        target = bak.with_name(f"{bak.name}.{n}")
    try:
        path.replace(target)
    except OSError:
        pass


def load_object(path: Path) -> dict:
    """The JSON object in `path`; {} when there is none or it cannot be read (then quarantined)."""
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return {}
    except ValueError:          # bad JSON, or bytes that are not UTF-8 (UnicodeDecodeError)
        quarantine(path)
        return {}
    if not isinstance(data, dict):
        quarantine(path)
        return {}
    return data


def save_object(path: Path, data: dict) -> None:
    """Write `data` to `path` atomically (temp file in the same directory, then rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
