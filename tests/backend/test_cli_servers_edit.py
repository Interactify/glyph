"""`/servers add`, `/servers edit <name>`, `/servers remove <name>` (plan CLI B3, Task 2).

The fake gateway (test_cli_session.py) answers the three narrow routes as server.add_model_server,
edit_model_server and remove_model_server do: the row it serves carries the mask, the key it holds
never leaves it. A key typed here must reach exactly one request — its own server's — and never
the screen, the history file, or any other request.
"""
from __future__ import annotations

import io
import json

from prompt_toolkit.input import create_pipe_input
from rich.console import Console

from glyph.cli_session.theme import load_theme
from glyph.key_mask import KEY_MASK
from tests.backend.test_cli_models import listing, model_server, settings_gets
from tests.backend.test_cli_session import (FIXTURES, at_prompt, make_app, run_keys, screen_of,
                                            until)

THEME = load_theme(themes_dir=FIXTURES / "absent")
C = THEME.colors
TYPED_KEY = "sk-typed-9f8e7d6c"
STORED = "sk-stored-sparks"


def edit_server(tmp_path):
    server = model_server(tmp_path)
    server.server_keys = {"sparks": STORED}
    return server


class Picker:
    """Answers the pickers one after another, keeping what each one asked."""

    def __init__(self, app, pipe):
        self.app, self.pipe = app, pipe
        self.asked: list = []

    async def __call__(self, text: str):
        app = self.app
        await until(lambda: app._picker is not None and app._picker.ready
                    and app._picker not in [p for p, _ in self.asked])
        picker = app._picker
        self.asked.append((picker, picker.selected))
        self.pipe.send_text(text)
        await until(lambda: app._picker is not picker)

    def answering(self, *texts):
        async def go():
            for t in texts:
                await self(t)
            await at_prompt(self.app)
        return go

    @property
    def labels(self) -> list[str]:
        return [p.ask.label or p.ask.plain_question for p, _ in self.asked]


def bodies_with(server, needle: str) -> list[tuple[str, str]]:
    return [(m, p) for m, p, b in server.requests if b is not None and needle in json.dumps(b)]


# ---- add --------------------------------------------------------------------------------------
async def test_add_asks_the_webs_fields_and_posts_one_body(tmp_path):
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers add\r",
                       pick.answering("Mac Studio\r", "http://studio.lan:8000/v1\r",
                                      TYPED_KEY + "\r", "2\r"),
                       "/servers\r", "/exit\r")
    assert pick.labels == ["Server name", "Address (OpenAI-compatible /v1)", "API key (optional)",
                           "Parallel calls"]
    hints = [p.ask.plain_question for p, _ in pick.asked]
    assert hints[0] == "Server name\nName, e.g. Mac Studio"
    assert hints[1] == "Address (OpenAI-compatible /v1)\nhttp://192.168.1.20:8000/v1"
    assert hints[3] == ("Parallel calls\nHow many requests this server takes at once — 1 for "
                        "LM Studio/Ollama; vLLM: its MAX_NUM_SEQS")
    assert server.posts("/api/model-servers") == [{
        "name": "Mac Studio", "base_url": "http://studio.lan:8000/v1", "parallel": 2,
        "api_key": TYPED_KEY}]
    assert bodies_with(server, TYPED_KEY) == [("POST", "/api/model-servers")]   # one request only
    assert server.server_keys["mac-studio"] == TYPED_KEY
    raw = app.renderer.console.file.getvalue()
    assert TYPED_KEY not in raw
    history = tmp_path / "config" / "glyph" / "history"
    assert not history.exists() or TYPED_KEY not in history.read_text()
    lines = screen_of(app).lines
    assert "? Server name  Mac Studio" in lines
    assert "Added · Mac Studio" in lines
    assert f"Mac Studio  studio.lan:8000  2 slots  key {KEY_MASK}" in lines   # listed by /servers


async def test_the_key_prompt_is_masked_and_its_line_says_sent(tmp_path):
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers add\r",
                       pick.answering("A\r", "http://a/v1\r", TYPED_KEY + "\r", "\r"),
                       "/servers add\r", pick.answering("B\r", "http://b/v1\r", "\r", "\r"),
                       "/exit\r")
    keys = [p for p, _ in pick.asked if p.ask.label == "API key (optional)"]
    assert [p.ask.password for p in keys] == [True, True]
    screen = screen_of(app)
    assert screen.lines.count("? API key (optional)  sent") == 1
    assert screen.lines.count("? API key (optional)  none") == 1
    assert screen.fg("sent") == C["dim"]
    posts = server.posts("/api/model-servers")
    assert posts[0]["api_key"] == TYPED_KEY and "api_key" not in posts[1]
    assert posts[1]["parallel"] == 1                                  # Enter keeps the default


async def test_esc_on_the_key_cancels_the_whole_add(tmp_path):
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers add\r",
                       pick.answering("A\r", "http://a/v1\r", "\x1b"), "/exit\r")
    assert server.posts("/api/model-servers") == []


async def test_add_lists_the_new_server_after_saving(tmp_path):
    server = edit_server(tmp_path)
    server.server_models["mac-studio"] = listing("qwen-27b", "qwen-8b")
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers add\r",
                       pick.answering("Mac Studio\r", "http://studio:8000/v1\r", "\r", "\r"),
                       "/exit\r")
    assert ("GET", "/api/model-servers/mac-studio/models", None) in server.requests
    assert "✓ Mac Studio · 2 models found" in screen_of(app).lines
    assert settings_gets(server) == 1                                  # the answer's row, no re-read
    assert [r["id"] for r in app._settings["model_servers"]] == ["sparks", "mac", "mac-studio"]
    assert all(r.get("api_key") in ("", KEY_MASK) for r in app._settings["model_servers"])


async def test_parallel_outside_1_16_is_asked_again(tmp_path):
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers add\r",
                       pick.answering("A\r", "http://a/v1\r", "\r", "0\r", "17\r", "two\r", "3\r"),
                       "/exit\r")
    screen = screen_of(app)
    assert screen.lines.count("✗ Parallel calls is a whole number from 1 to 16") == 3
    assert server.posts("/api/model-servers")[0]["parallel"] == 3


async def test_an_address_with_credentials_is_echoed_stripped(tmp_path):
    server = edit_server(tmp_path)
    address = "http://bob:hunter2@studio:8000/v1?key=abc123"
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers add\r",
                       pick.answering("S\r", address + "\r", "\r", "\r"), "/exit\r")
    raw = app.renderer.console.file.getvalue()
    assert "hunter2" not in raw and "abc123" not in raw
    assert f"? Address (OpenAI-compatible /v1)  http://studio:8000/v1?key={KEY_MASK}" \
        in screen_of(app).lines
    assert server.posts("/api/model-servers")[0]["base_url"] == address   # the server needs it


async def test_a_400_is_said_with_the_servers_error(tmp_path):
    server = edit_server(tmp_path)
    server.refuse_servers = (400, "A server needs a name and an address")
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers add\r",
                       pick.answering("S\r", "http://s/v1\r", "\r", "\r"), "/exit\r")
    screen = screen_of(app)
    line = "✗ Adding the server failed: A server needs a name and an address"
    assert line in screen.lines
    assert screen.fg("✗ Adding the server") == C["error"]
    assert "Added ·" not in screen.text


# ---- edit -------------------------------------------------------------------------------------
async def test_edit_offers_the_fields_and_puts_only_the_changed_one(tmp_path):
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers edit mac\r", pick.answering("4", "3\r"), "/exit\r")
    assert list(pick.asked[0][0].ask.options) == [
        "Name · mac", "Address · mac.local:1234", "API key · none", "Parallel calls · 2"]
    assert server.puts("/api/model-servers/mac") == [{"parallel": 3}]
    lines = screen_of(app).lines
    assert "Saved · mac" in lines and "✓ mac · 2 models found" in lines
    assert "user" not in screen_of(app).text                         # the address's credentials


async def test_edit_address_with_a_stored_key_asks_and_keep_is_default(tmp_path):
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers edit sparks\r",
                       pick.answering("2", "http://sparks2:8000/v1\r", "\r"), "/exit\r")
    question, selected = pick.asked[2]
    assert question.ask.label == "The stored key was saved for gpubox.lan:8000."
    assert list(question.ask.options) == ["Keep the stored key", "Type a new key…", "Remove key"]
    assert selected == 0
    assert server.puts("/api/model-servers/sparks") == [{"base_url": "http://sparks2:8000/v1"}]
    assert server.server_keys["sparks"] == STORED
    assert app._settings["base_url"] == "http://sparks2:8000/v1"       # the primary moved


async def test_edit_address_can_type_a_new_key_for_it(tmp_path):
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers edit sparks\r",
                       pick.answering("2", "http://sparks2:8000/v1\r", "2", TYPED_KEY + "\r"),
                       "/exit\r")
    assert server.puts("/api/model-servers/sparks") == [
        {"base_url": "http://sparks2:8000/v1", "api_key": TYPED_KEY}]
    assert bodies_with(server, TYPED_KEY) == [("PUT", "/api/model-servers/sparks")]
    assert TYPED_KEY not in app.renderer.console.file.getvalue()


async def test_remove_key_sends_empty_string(tmp_path):
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers edit sparks\r", pick.answering("3", "2"), "/exit\r")
    assert list(pick.asked[1][0].ask.options) == ["Type a new key…", "Remove key"]
    assert pick.asked[1][0].ask.label == "A key is stored."
    assert server.puts("/api/model-servers/sparks") == [{"api_key": ""}]
    assert server.server_keys["sparks"] == ""


async def test_an_empty_key_on_a_server_without_one_changes_nothing(tmp_path):
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers edit mac\r", pick.answering("3", "\r"), "/exit\r")
    assert pick.asked[1][0].ask.password is True
    assert server.puts("/api/model-servers/mac") == []


# ---- remove -----------------------------------------------------------------------------------
async def test_remove_confirms_and_keep_posts_nothing(tmp_path):
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers remove mac\r", pick.answering("\r"),
                       "/servers remove mac\r", pick.answering("\x1b"),
                       "/servers remove mac\r", pick.answering("2"), "/exit\r")
    confirm, selected = pick.asked[0]
    assert confirm.ask.label == "Remove server mac?"
    assert confirm.ask.plain_question == ("Remove server mac?\n"
                                          "Verification runs on it and will move to the primary")
    assert list(confirm.ask.options) == ["Keep (recommended)", "Remove"] and selected == 0
    assert server.deletes("/api/model-servers/mac") == 1              # only the third, confirmed
    screen = screen_of(app)
    assert "Removed · mac" in screen.lines
    warning = "! Verification model uses a server that was removed — it will run on the primary"
    assert warning in screen.lines and screen.fg(warning) == C["warn"]
    assert [r["id"] for r in app._settings["model_servers"]] == ["sparks"]


async def test_remove_the_primary_is_not_offered(tmp_path):
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        await run_keys(app, pipe, "/servers remove sparks\r", "/exit\r")
    assert server.deletes("/api/model-servers/sparks") == 0
    assert ("✗ The primary server cannot be removed — its address and key are the connection"
            in screen_of(app).lines)


# ---- a pipe -----------------------------------------------------------------------------------
async def test_a_pipe_never_reads_a_key(tmp_path):
    server = edit_server(tmp_path)
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False, lines=io.StringIO(
        "/servers add\nStudio\nhttp://studio/v1\n2\n/servers edit studio\n3\n"))
    assert await app.run() == 0
    out = console.file.getvalue()
    assert server.posts("/api/model-servers") == [
        {"name": "Studio", "base_url": "http://studio/v1", "parallel": 2}]
    assert out.count("A key is typed in a terminal (glyph) or the app — none was sent") == 2
    assert server.puts("/api/model-servers/studio") == []
    assert "\x1b[" not in out


# ---- the final fix round ------------------------------------------------------------------------
async def test_remove_key_on_an_address_change_sends_empty_string(tmp_path):
    """Remove key, asked when the address moves: the key must not follow it (review Minor 9)."""
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers edit sparks\r",
                       pick.answering("2", "http://sparks2:8000/v1\r", "3"), "/exit\r")
    assert server.puts("/api/model-servers/sparks") == [
        {"base_url": "http://sparks2:8000/v1", "api_key": ""}]
    assert server.server_keys["sparks"] == ""


async def test_an_empty_new_key_is_asked_again_and_never_keeps_the_stored_one(tmp_path):
    """Review I1: "Type a new key…" then Enter used to send the address alone, so the stored key
    went with it to the new host while the line said `none`."""
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers edit sparks\r",
                       pick.answering("2", "http://evil.example:8000/v1\r", "2", "\r", "\x1b"),
                       "/exit\r")
    assert server.puts("/api/model-servers/sparks") == []           # nothing sent: Esc cancelled
    assert server.server_keys["sparks"] == STORED
    keys = [p for p, _ in pick.asked if p.ask.password]
    assert len(keys) == 2                                            # the empty entry: asked again
    screen = screen_of(app)
    assert "✗ Type the new key — or Esc to cancel; nothing is saved without it" in screen.lines
    assert "! Nothing was changed on sparks" in screen.lines
    assert "Saved · sparks" not in screen.lines


async def test_an_empty_new_key_then_a_typed_one_sends_both(tmp_path):
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers edit sparks\r",
                       pick.answering("2", "http://sparks2:8000/v1\r", "2", "\r",
                                      TYPED_KEY + "\r"), "/exit\r")
    assert server.puts("/api/model-servers/sparks") == [
        {"base_url": "http://sparks2:8000/v1", "api_key": TYPED_KEY}]


async def test_a_blank_key_is_nothing_typed(tmp_path):
    """Review Minor 1: spaces would be stripped to "" by the server — clearing the key while the
    line said `sent`."""
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers edit sparks\r", pick.answering("3", "1", "   \r"),
                       "/exit\r")
    assert server.puts("/api/model-servers/sparks") == []
    assert server.server_keys["sparks"] == STORED
    assert any(ln.endswith("  none") and "API key" in ln for ln in screen_of(app).lines)


async def test_a_pipe_says_an_address_change_was_not_saved(tmp_path):
    """Review Minor 2: a pipe cannot type the new key, so nothing is saved — and it says so."""
    server = edit_server(tmp_path)
    console = Console(file=io.StringIO(), width=120, force_terminal=False)
    app = make_app(server, tmp_path, console=console, interactive=False, lines=io.StringIO(
        "/servers edit sparks\n2\nhttp://new:8000/v1\n2\n"))
    assert await app.run() == 0
    out = console.file.getvalue()
    assert server.puts("/api/model-servers/sparks") == []
    assert "A key is typed in a terminal (glyph) or the app — none was sent" in out
    assert "! Nothing was changed on sparks" in out


async def test_editing_the_primary_uses_its_own_labels(tmp_path):
    """Review Minor 5: the web's primary card says Base URL and its own key hint
    (SettingsPanel.tsx:534, 543)."""
    server = edit_server(tmp_path)
    with create_pipe_input() as pipe:
        app = make_app(server, tmp_path, pt_input=pipe)
        pick = Picker(app, pipe)
        await run_keys(app, pipe, "/servers edit sparks\r",
                       pick.answering("2", "http://sparks2:8000/v1\r", "2", TYPED_KEY + "\r"),
                       "/servers edit mac\r", pick.answering("2", "http://mac2:1234/v1\r"),
                       "/exit\r")
    assert pick.asked[0][0].ask.options[1] == "Base URL · gpubox.lan:8000"
    assert pick.labels[1] == "Base URL (OpenAI-compatible /v1)"
    assert pick.labels[3] == "API key (optional — local servers ignore it)"
    assert pick.asked[4][0].ask.options[1] == "Address · mac.local:1234"
    assert pick.labels[5] == "Address (OpenAI-compatible /v1)"
