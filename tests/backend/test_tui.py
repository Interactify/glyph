from textual.widgets import Static

from glyph.tui import GlyphTUI


async def test_tui_mounts_with_status_bar():
    app = GlyphTUI("default", "sid-x")
    async with app.run_test() as pilot:
        await pilot.pause()
        # core widgets exist
        assert app.query_one("#log")
        assert app.query_one("#prompt")
        # status bar renders context info (no server → "ctx —")
        status_text = str(app.query_one("#status", Static).render())
        assert "ctx" in status_text


async def test_tui_slash_help_does_not_crash():
    app = GlyphTUI("default", "sid-x")
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._slash("/help")  # writes help to the log, no network
        await pilot.pause()
        assert app.query_one("#log")


async def test_tui_history_shows_the_runs_own_failure(monkeypatch):
    """The recorded `error` row of a run that could not reach its model is shown on load, as the
    live run_error line is — not dropped as a UI-only row."""
    import glyph.tui as tui

    said = "Could not reach the model server at http://llm-server.local:8080/v1: [Errno 8] not known"

    class _Resp:
        def json(self):
            return [{"role": "user", "content": "Plan this"},
                    {"role": "error", "content": said},
                    {"role": "error", "content": "a sub-agent's", "delegation_id": "d1"}]

    monkeypatch.setattr(tui.httpx, "get", lambda *a, **k: _Resp())
    app = GlyphTUI("default", "sid-x")
    async with app.run_test() as pilot:
        await pilot.pause()
        lines = ["".join(seg.text for seg in strip) for strip in app.query_one("#log").lines]
    text = " ".join(" ".join(lines).split())          # the log wraps at its width
    assert f"error: {said}" in text
    assert "a sub-agent's" not in text
