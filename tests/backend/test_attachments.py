"""Ephemeral message attachments: save/extract/resolve + first-turn injection."""
import os

import pytest

from glyph import config
from glyph.agent.loop import _first_turn_content
from glyph.documents import attachments as a

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452")  # PNG magic; not decoded on save


def test_save_text_extracts_and_reports_chars():
    h = a.save_attachment("s1", "notes.txt", b"hello attachment world")
    assert h["ok"] and h["kind"] == "text" and h["chars"] == len("hello attachment world")


def test_save_image_is_kind_image_no_ocr():
    h = a.save_attachment("s1", "pixel.png", PNG)
    assert h["ok"] and h["kind"] == "image" and "chars" not in h


def test_unsupported_type_rejected():
    h = a.save_attachment("s1", "malware.exe", b"x")
    assert h["ok"] is False and "unsupported" in h["error"]


def test_oversize_rejected():
    h = a.save_attachment("s1", "big.txt", b"x" * (a.MAX_BYTES + 1))
    assert h["ok"] is False and "too large" in h["error"]


def test_empty_text_warns():
    h = a.save_attachment("s1", "blank.txt", b"")
    assert h["ok"] and h["chars"] == 0 and "no text found" in h.get("warning", "")


def test_attachments_live_outside_project_docs():
    # Ephemeral scratch must never sit in a project's data dir (a reset or a project delete owns that).
    d = a.attachments_dir("s1")
    assert d.startswith(os.path.join(config.GLYPH_HOME, "attachments"))
    assert "projects" not in d


def test_resolve_returns_texts_and_image_data_urls():
    t = a.save_attachment("s2", "n.txt", b"BODY TEXT")
    img = a.save_attachment("s2", "p.png", PNG)
    res = a.resolve_attachments("s2", [t["id"], img["id"], "missing"])
    assert res["texts"] == [{"name": "n.txt", "text": "BODY TEXT"}]
    assert len(res["images"]) == 1
    assert res["images"][0]["name"] == "p.png"
    assert res["images"][0]["data_url"].startswith("data:image/png;base64,")


def test_resolve_skips_empty_text():
    blank = a.save_attachment("s3", "e.txt", b"   ")
    assert a.resolve_attachments("s3", [blank["id"]])["texts"] == []


def test_resolve_missing_ids_never_raise():
    assert a.resolve_attachments("nope", ["x", "y"]) == {"texts": [], "images": []}


def test_resolve_rejects_ids_outside_the_current_conversation():
    other = a.save_attachment("other", "secret.txt", b"OTHER CONVERSATION SECRET")
    assert other["ok"]
    traversal_ids = [
        f"../other/{other['id']}",
        f"..\\other\\{other['id']}",
        f"folder/{other['id']}",
        f"folder\\{other['id']}",
        "..",
    ]
    assert a.resolve_attachments("current", traversal_ids) == {"texts": [], "images": []}


# ── first-turn injection (loop._first_turn_content) ──

def test_first_turn_plain_string_without_attachments():
    assert _first_turn_content("do the thing", None) == "do the thing"


def test_first_turn_inlines_document_text():
    out = _first_turn_content("summarise", {"texts": [{"name": "r.pdf", "text": "REPORT"}], "images": []})
    assert isinstance(out, str)
    assert "summarise" in out and "--- Attached: r.pdf ---" in out and "REPORT" in out


def test_first_turn_builds_image_url_parts():
    out = _first_turn_content(
        "look", {"texts": [], "images": [{"name": "a.png", "data_url": "data:image/png;base64,XX"}]})
    assert isinstance(out, list)
    assert out[0]["type"] == "text" and out[0]["text"] == "look"
    assert out[1]["type"] == "image_url" and out[1]["image_url"]["url"] == "data:image/png;base64,XX"


def test_first_turn_text_and_image_combined():
    out = _first_turn_content(
        "both",
        {"texts": [{"name": "d.txt", "text": "DOC"}],
         "images": [{"name": "i.png", "data_url": "data:image/png;base64,YY"}]})
    assert isinstance(out, list)
    assert "DOC" in out[0]["text"] and "--- Attached: d.txt ---" in out[0]["text"]
    assert out[1]["image_url"]["url"] == "data:image/png;base64,YY"


def test_an_attached_image_is_named_by_reference_only_when_a_tool_can_take_it():
    """The video tool animates a still the person attached; it is handed a short `attachment:`
    reference it resolves itself. Without the tool the line is noise the model may act on, and an
    absolute GLYPH_HOME path names the user and the session wherever the model copies it."""
    img = a.save_attachment("s4", "still.png", PNG)
    res = a.resolve_attachments("s4", [img["id"]])
    ref = res["images"][0]["ref"]
    assert ref == f"attachment:{img['id']}__still.png"
    assert not any("path" in i for i in res["images"])
    off = _first_turn_content("animate it", res)
    assert off[0]["text"] == "animate it"
    on = _first_turn_content("animate it", res, refer_files=True)
    assert on[0]["text"].startswith("animate it")
    assert f"--- Attached image: still.png, as {ref} ---" in on[0]["text"]
    assert config.GLYPH_HOME not in on[0]["text"] and os.sep + "attachments" not in on[0]["text"]
