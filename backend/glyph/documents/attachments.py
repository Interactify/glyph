"""Ephemeral, per-session message attachments.

A dropped PDF/doc is extracted to text (reusing `extract.py`) and inlined into the
turn; a dropped image is stored as bytes and shown to a vision model as an
`image_url`. These files are NOT kept with the project — they live
in a session-scoped scratch dir and are only used for the turn they were sent with.

The module is deliberately storage-only + pure resolution so it can be unit-tested
without the server or the agent loop.
"""
from __future__ import annotations

import base64
import json
import os
import uuid
from pathlib import Path

from glyph import config
from glyph.documents.extract import IMAGE_SUFFIXES, TEXT_SUFFIXES, extract_text

# Document types we extract to text and inline. Images are handled separately (vision).
_DOC_SUFFIXES = set(TEXT_SUFFIXES) | {".pdf", ".docx"}
MAX_BYTES = 20 * 1024 * 1024  # 20 MB — a friendly guard, not a security boundary.

_IMAGE_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
}


#: `attachment:<stored file name>` — resolved by the tool against the RUN's own session folder.
REF_PREFIX = "attachment:"


def attachments_dir(session_id: str) -> str:
    d = os.path.join(config.GLYPH_HOME, "attachments", session_id)
    os.makedirs(d, exist_ok=True)
    return d


def _safe_name(filename: str) -> str:
    # Keep it human-readable but strip any path components.
    return os.path.basename(filename or "file").replace("/", "_").replace("\\", "_")


def _is_plain_filename(value: object) -> bool:
    """Whether value is one filename, never a path (on either POSIX or Windows)."""
    return (isinstance(value, str) and bool(value) and value not in {".", ".."}
            and "/" not in value and "\\" not in value and not os.path.splitdrive(value)[0])


def save_attachment(session_id: str, filename: str, data: bytes) -> dict:
    """Persist one dropped file and (for documents) extract its text.

    Returns a handle dict: {ok, id, kind, name, chars?, warning?} on success, or
    {ok: False, error} when the type is unsupported or the file is too large.
    """
    name = _safe_name(filename)
    suffix = Path(name).suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        kind = "image"
    elif suffix in _DOC_SUFFIXES:
        kind = "text"
    else:
        return {"ok": False, "error": f"unsupported file type: {suffix or '(none)'}"}
    if len(data) > MAX_BYTES:
        mb = MAX_BYTES // (1024 * 1024)
        return {"ok": False, "error": f"file too large (max {mb} MB)"}

    aid = uuid.uuid4().hex
    d = attachments_dir(session_id)
    raw_path = os.path.join(d, f"{aid}__{name}")
    with open(raw_path, "wb") as fh:
        fh.write(data)

    handle = {"ok": True, "id": aid, "kind": kind, "name": name}
    if kind == "text":
        try:
            text = extract_text(raw_path)
        except Exception as exc:  # extraction is best-effort — keep the file, note the failure
            text = ""
            handle["warning"] = f"could not extract text: {type(exc).__name__}"
        with open(os.path.join(d, f"{aid}.txt"), "w", encoding="utf-8") as fh:
            fh.write(text)
        handle["chars"] = len(text)
        if not text and "warning" not in handle:
            handle["warning"] = "no text found in file"

    meta = {"id": aid, "kind": kind, "name": name, "suffix": suffix}
    with open(os.path.join(d, f"{aid}.meta.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh)
    return handle


def resolve_attachments(session_id: str, ids: list[str]) -> dict:
    """Turn stored handles into an injectable payload for the first user turn.

    Returns {"texts": [{name, text}], "images": [{name, data_url}]}. Unknown or
    unreadable ids are skipped silently — a missing scratch file must never crash a run.
    """
    d = attachments_dir(session_id)
    texts: list[dict] = []
    images: list[dict] = []
    for aid in ids or []:
        # IDs are client-supplied. Never let one turn a filename into a path outside this
        # conversation's directory; generated IDs are plain hex names and cannot contain '..'.
        if not _is_plain_filename(aid) or ".." in aid:
            continue
        meta_path = os.path.join(d, f"{aid}.meta.json")
        if not os.path.exists(meta_path):
            continue
        try:
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
        except Exception:
            continue
        name = meta.get("name", "attachment")
        # The image's original filename is also used to locate its bytes.
        if not _is_plain_filename(name):
            continue
        if meta.get("kind") == "text":
            try:
                with open(os.path.join(d, f"{aid}.txt"), encoding="utf-8") as fh:
                    text = fh.read()
            except Exception:
                continue
            if text.strip():
                texts.append({"name": name, "text": text})
        elif meta.get("kind") == "image":
            raw_path = os.path.join(d, f"{aid}__{name}")
            mime = _IMAGE_MIME.get(meta.get("suffix", ""), "image/png")
            try:
                with open(raw_path, "rb") as fh:
                    b64 = base64.b64encode(fh.read()).decode("ascii")
            except Exception:
                continue
            # `ref`: how a tool that takes a file (the video tool's `image`) is told of this one. A
            # reference, never the GLYPH_HOME path: that names the user and the session wherever
            # the model copies it, and invites reads outside the project.
            images.append({"name": name, "data_url": f"data:{mime};base64,{b64}",
                           "ref": f"{REF_PREFIX}{os.path.basename(raw_path)}"})
    return {"texts": texts, "images": images}
