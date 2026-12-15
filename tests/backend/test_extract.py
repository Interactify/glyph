import pytest
from glyph.documents.extract import extract_text


def test_plain_text(tmp_path):
    p = tmp_path / "n.md"
    p.write_text("# Title\nbody", encoding="utf-8")
    assert "body" in extract_text(str(p))


def test_docx_roundtrip(tmp_path):
    import docx
    p = tmp_path / "d.docx"
    doc = docx.Document()
    doc.add_paragraph("hello from docx")
    doc.save(str(p))
    assert "hello from docx" in extract_text(str(p))


def test_pdf_uses_pypdf(tmp_path, monkeypatch):
    class FakePage:
        def extract_text(self):
            return "pdf page text"
    class FakeReader:
        def __init__(self, *a, **k):
            self.pages = [FakePage()]
    import glyph.documents.extract as ex
    monkeypatch.setattr(ex, "_pdf_reader", lambda path: FakeReader())
    p = tmp_path / "x.pdf"
    p.write_bytes(b"%PDF-fake")
    assert "pdf page text" in extract_text(str(p))


def test_unknown_type_raises(tmp_path):
    p = tmp_path / "a.bin"
    p.write_bytes(b"\x00\x01")
    with pytest.raises(Exception):
        extract_text(str(p))
