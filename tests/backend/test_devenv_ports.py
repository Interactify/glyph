"""Only a port a human wrote down. There is no framework→default-port table anywhere in this
codebase, and these tests are half of why: every case that does NOT declare a port must answer 0,
because a guess whose smoke test happens to pass points the verification gate at a neighbour's dev
server (spec §3.1)."""
import pytest
import yaml

from glyph.devenv.ports import (
    declared_port, port_from_script, port_from_vite_config, published_port,
)


@pytest.mark.parametrize("script,expected", [
    ("vite --port 3001", 3001),
    ("vite --port=3001", 3001),
    ("next dev -p 3001", 3001),
    ("next dev -p=3001", 3001),
    ("PORT=3001 react-scripts start", 3001),
    ("php artisan serve --port=8001", 8001),
    ("nuxt dev --port 3002 --host", 3002),
])
def test_a_literal_port_in_the_dev_script_is_a_declaration(script, expected):
    assert port_from_script(script) == expected


@pytest.mark.parametrize("script", [
    "next dev",                    # the framework's default is not a declaration
    "vite --port $PORT",           # an unresolved variable is not a number
    "vite --port 99999",           # not a port at all
    "",
])
def test_a_script_that_states_no_literal_port_declares_nothing(script):
    assert port_from_script(script) == 0


def test_the_flag_wins_over_an_environment_assignment():
    """`--port` is what the process actually receives; `PORT` is what it might have read."""
    assert port_from_script("PORT=3001 vite --port 3002") == 3002


def test_the_vite_server_block_declares_the_port():
    text = ("import { defineConfig } from 'vite'\n"
            "export default defineConfig({\n"
            "  server: { port: 5273, strictPort: true },\n"
            "  preview: { port: 4173 },\n"
            "})\n")
    assert port_from_vite_config(text) == 5273


def test_a_port_nested_after_another_block_inside_server_is_still_found():
    text = "export default { server: { proxy: { '/api': { target: 'http://x' } }, port: 5273 } }"
    assert port_from_vite_config(text) == 5273


@pytest.mark.parametrize("text", [
    "export default { server: { port: Number(process.env.PORT) } }",   # not a literal
    "export default { plugins: [react()], preview: { port: 4173 } }",  # a different server
    "",
])
def test_a_vite_config_that_states_no_literal_server_port_declares_nothing(text):
    assert port_from_vite_config(text) == 0


def test_a_port_commented_out_with_a_line_comment_is_not_the_answer():
    """A human really did run on 3000, then moved to 5273 and left the old value commented above
    it — an ordinary editing habit. Reading `//` text as if it were live code is the exact
    wrong-URL failure this module exists to prevent (spec §3.1)."""
    text = "server: { // port: 3000 (old)\n  port: 5273 }"
    assert port_from_vite_config(text) == 5273


def test_a_port_commented_out_with_a_block_comment_is_not_the_answer():
    text = "server: { /* port: 9999 */\n  port: 5273 }"
    assert port_from_vite_config(text) == 5273


def test_an_entire_commented_out_server_block_is_not_the_answer():
    text = "// server: { port: 9999 },\nserver: { port: 5273 }"
    assert port_from_vite_config(text) == 5273


def test_an_apostrophe_inside_a_comment_does_not_open_a_phantom_string():
    """The scar `extract_schema.py`'s `_code_braces` was built to avoid: an apostrophe inside a
    `//` comment ("this project's old port") must not be read as opening a quote, which would
    otherwise swallow every brace after it and desync the block scan for the rest of the file."""
    text = "server: { // this project's old port was 3000\n  port: 5273 }"
    assert port_from_vite_config(text) == 5273


def test_a_double_slash_inside_a_string_is_not_read_as_a_comment():
    """The mirror case: a proxy target URL contains `//`, and that must not be read as starting a
    comment that swallows the real `port:` key sitting later in the same block."""
    text = ("server: { proxy: { '/api': { target: 'http://localhost:8765', changeOrigin: true } },"
            " port: 5273 } ")
    assert port_from_vite_config(text) == 5273


def test_an_escaped_quote_inside_a_string_does_not_close_it_early():
    text = "server: { proxy: { note: 'it\\'s fine' }, port: 5273 } "
    assert port_from_vite_config(text) == 5273


def test_a_duplicate_port_key_resolves_to_the_last_one_like_js_does():
    """JS object literals resolve a duplicate key to its LAST occurrence — that's the value the
    running server actually uses. Matching text order instead of assignment order would return the
    value the server discarded."""
    text = "server: { port: 3000, port: 4000 }"
    assert port_from_vite_config(text) == 4000


def test_a_direct_child_port_wins_over_a_nested_hmr_port_after_it():
    """`server.hmr.port` is a real, separate Vite option — a different port for the HMR websocket,
    commonly proxied separately. The idiomatic ordering (top-level options first, then the nested
    block) must not let the deeper `port:` inside `hmr` be read as the dev server's own port."""
    text = "server: { port: 5273, strictPort: true, hmr: { port: 24678 } }"
    assert port_from_vite_config(text) == 5273


def test_a_direct_child_port_wins_even_when_the_nested_hmr_block_comes_first():
    text = "server: { hmr: { port: 24678 }, port: 5273, strictPort: true }"
    assert port_from_vite_config(text) == 5273


def test_a_port_key_inside_a_nested_proxy_target_is_not_the_server_port():
    """The existing nested-block test's `proxy` object carries no `port` key of its own, so it
    cannot catch a depth bug. This one does: a proxy target with its own `port` field, deeper than
    one level inside `server`, must not outrank the server's own direct-child `port`."""
    text = "server: { proxy: { '/api': { target: 'http://x', port: 9999 } }, port: 5273 }"
    assert port_from_vite_config(text) == 5273


@pytest.mark.parametrize("doc,expected", [
    ('ports:\n  - "8080:80"\n', 8080),
    ('ports:\n  - "127.0.0.1:8080:80"\n', 8080),
    ('ports:\n  - "8080:80/tcp"\n', 8080),
    ('ports:\n  - 8080:80\n', 8080),            # unquoted, no space after ':': still a STRING
                                                 # "8080:80" to YAML (a space after the colon is
                                                 # what would make it a mapping) — read by the
                                                 # str(entry).split(':') branch, same as the quoted
                                                 # cases above, not by any dict-shaped path
    ('ports:\n  - target: 80\n    published: 8080\n', 8080),
])
def test_a_published_host_port_is_a_declaration(doc, expected):
    assert published_port(yaml.safe_load(doc)["ports"]) == expected


@pytest.mark.parametrize("doc", [
    'ports:\n  - "3000"\n',                     # short form: an EPHEMERAL host port, not 3000
    'ports:\n  - 3000\n',
    'ports:\n  - "8000-8010:8000-8010"\n',      # a range names no single port
    'ports: []\n',
])
def test_a_ports_entry_that_publishes_no_fixed_host_port_declares_nothing(doc):
    assert published_port(yaml.safe_load(doc)["ports"]) == 0


def test_no_ports_key_at_all_declares_nothing():
    assert published_port(None) == 0


def test_a_bare_numeric_yaml_key_with_no_published_field_declares_nothing():
    """`- 8080: 80` (a space after the colon) is valid YAML — it parses to the single-key mapping
    {8080: 80} — but it is not valid docker-compose `ports` syntax, which only accepts a plain
    string or an object carrying `target`/`published`/`protocol`/`host_ip`/`mode`. Reading a bare
    numeric key as an implied host port would be exactly the kind of guess this module refuses to
    make, so a dict entry with no `published` key declares nothing, whatever its own key is."""
    assert published_port(yaml.safe_load("ports:\n  - 8080: 80\n")["ports"]) == 0
    assert published_port([{"mode": "host"}]) == 0


def test_the_dev_script_is_asked_before_the_vite_config(tmp_path):
    (tmp_path / "vite.config.ts").write_text("export default { server: { port: 5273 } }")
    assert declared_port(str(tmp_path), "vite --port 3001") == 3001


def test_the_vite_config_answers_when_the_script_does_not(tmp_path):
    (tmp_path / "vite.config.ts").write_text("export default { server: { port: 5273 } }")
    assert declared_port(str(tmp_path), "vite") == 5273


def test_a_repo_that_declares_nothing_anywhere_gets_no_port(tmp_path):
    assert declared_port(str(tmp_path), "next dev") == 0


def test_the_real_vite_config_of_this_repo_is_recovered():
    """The measured case the spec leans on: `frontend/vite.config.ts:10-16` moved this project OFF
    Vite's default 5173 precisely because projects Glyph builds squat it. A parser that returned the
    default here would be exactly the wrong-URL failure §3.1 is about."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[2]
    text = (root / "frontend" / "vite.config.ts").read_text(encoding="utf-8")
    assert port_from_vite_config(text) == 5273
