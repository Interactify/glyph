from glyph.builtin.tools import VisionTool, VisionArgs


async def test_vision_attaches_image_for_the_model(tmp_path):
    img = tmp_path / "x.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    out = await VisionTool().run(VisionArgs(path=str(img), question="what is this?"))
    assert out["ok"] is True and out["screenshot_b64"]


async def test_vision_missing_file_is_error(tmp_path):
    out = await VisionTool().run(VisionArgs(path=str(tmp_path / "no.png"), question="?"))
    assert out["ok"] is False
