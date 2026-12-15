"""Layered, graceful text extraction for project documents."""
from __future__ import annotations

from pathlib import Path

TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".rst", ".py", ".js", ".ts", ".tsx",
                 ".json", ".yaml", ".yml", ".csv", ".html", ".css", ".sh"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


def _pdf_reader(path: str):
    from pypdf import PdfReader  # lazy
    return PdfReader(path)


def _extract_pdf(path: str) -> str:
    reader = _pdf_reader(path)
    return "\n".join((page.extract_text() or "") for page in reader.pages).strip()


def _extract_docx(path: str) -> str:
    import docx  # lazy (python-docx)
    d = docx.Document(path)
    return "\n".join(p.text for p in d.paragraphs).strip()


def _extract_image(path: str) -> str:
    try:
        import pytesseract  # lazy, optional
        from PIL import Image
        return pytesseract.image_to_string(Image.open(path)).strip()
    except Exception as exc:
        raise RuntimeError(
            f"cannot extract text from image without OCR (Tesseract): {type(exc).__name__}")


def extract_text(path: str) -> str:
    suffix = Path(path).suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    if suffix == ".pdf":
        return _extract_pdf(path)
    if suffix == ".docx":
        return _extract_docx(path)
    if suffix in IMAGE_SUFFIXES:
        return _extract_image(path)
    raise ValueError(f"unsupported file type: {suffix or '(none)'}")
