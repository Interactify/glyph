import base64
from glyph.persistence import initiative_shots as shots


def test_save_serve_and_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(shots, "_ROOT", tmp_path / "initiative_shots")
    png = base64.b64encode(b"\x89PNG fake").decode()

    assert shots.save_shot("i1", "after-desktop", png) is True
    p = shots.shot_path("i1", "after-desktop")
    assert p and p.is_file() and p.read_bytes() == b"\x89PNG fake"

    assert shots.shot_path("i1", "missing") is None       # unknown label → None (404 upstream)
    shots.delete_shots("i1")
    assert shots.shot_path("i1", "after-desktop") is None  # gone after the branch is rejected


def test_label_and_id_are_sanitised(tmp_path, monkeypatch):
    # a label/id can't escape the store dir via path traversal
    monkeypatch.setattr(shots, "_ROOT", tmp_path / "s")
    shots.save_shot("../evil", "../../etc/passwd", base64.b64encode(b"x").decode())
    assert not (tmp_path / "etc").exists()
    assert (tmp_path / "s").exists()
