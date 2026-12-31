from types import SimpleNamespace

from glyph import server
from glyph.persistence import screenshots


def test_screenshot_save_reduces_tool_ids_to_bare_filenames(tmp_path, monkeypatch):
    root = tmp_path / "home" / "screenshots"
    monkeypatch.setattr(screenshots, "_ROOT", root)

    crafted_ids = (
        ("../../outside", "outside.png"),
        (str(tmp_path / "absolute-outside"), "absolute-outside.png"),
    )
    for tool_id, filename in crafted_ids:
        assert screenshots.save_screenshot("s1", tool_id, "aGk=")
        saved = root / "s1" / filename
        assert saved.read_bytes() == b"hi"
        assert screenshots.screenshot_path("s1", tool_id) == saved


def test_screenshot_delete_does_not_follow_a_parent_session_id(tmp_path, monkeypatch):
    home = tmp_path / "home"
    root = home / "screenshots"
    root.mkdir(parents=True)
    keep = home / "keep.txt"
    keep.write_text("keep")
    monkeypatch.setattr(screenshots, "_ROOT", root)

    screenshots.delete_session_screenshots("..")

    assert keep.read_text() == "keep"


async def test_delete_route_rejects_invalid_session_id_before_side_effects(monkeypatch):
    calls = []

    class Engine:
        async def remove(self, session_id):
            calls.append(("remove", session_id))

        async def disarm_pause_after_task(self, session_id):
            calls.append(("disarm", session_id))

        def forget_sudo(self, session_id):
            calls.append(("forget_sudo", session_id))

    class DB:
        async def get_session(self, session_id):
            calls.append(("get_session", session_id))
            return None

        async def delete_session(self, session_id):
            calls.append(("delete_session", session_id))

    state = SimpleNamespace(engine=Engine(), db=DB())
    monkeypatch.setattr(server, "app", SimpleNamespace(state=state))
    monkeypatch.setattr(server, "computer_controller", None)
    monkeypatch.setattr(server, "_broadcast_open_chat_removed",
                        lambda session_id: calls.append(("broadcast", session_id)))

    response = await server.delete_session("..")

    assert getattr(response, "status_code", None) in (400, 404)
    assert calls == []
