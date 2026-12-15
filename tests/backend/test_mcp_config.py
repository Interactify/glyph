from glyph.mcp.config import McpServerConfig, parse_mcp_json


def test_parse_mcp_json_stdio_and_remote():
    cfg = parse_mcp_json({"mcpServers": {
        "git": {"command": "uvx", "args": ["mcp-server-git"], "env": {"X": "1"}},
        "remote": {"url": "https://example/mcp"}}})
    by = {c.name: c for c in cfg}
    assert by["git"].transport == "stdio" and by["git"].command == "uvx" and by["git"].args == ["mcp-server-git"]
    assert by["git"].env == {"X": "1"}
    assert by["remote"].transport == "http" and by["remote"].url == "https://example/mcp"
    assert by["git"].trusted is False and by["git"].enabled is True


def test_parse_mcp_json_ignores_unknown_keys():
    cfg = parse_mcp_json({"mcpServers": {
        "git": {"command": "uvx", "args": [], "bogus": "ignore-me", "type": "whatever"}}})
    by = {c.name: c for c in cfg}
    assert by["git"].transport == "stdio" and by["git"].command == "uvx"


def test_mcp_server_config_round_trips():
    cfg = McpServerConfig(
        name="git",
        transport="stdio",
        command="uvx",
        args=["mcp-server-git"],
        env={"X": "1"},
        auth={"type": "bearer"},
        trusted=True,
        pinned=["a", "b"],
        enabled=False,
    )
    rebuilt = McpServerConfig(**cfg.model_dump())
    assert rebuilt == cfg


def test_mcp_server_config_defaults():
    cfg = McpServerConfig(name="x", transport="http", url="https://h/mcp")
    assert cfg.command is None and cfg.args == [] and cfg.env == {}
    assert cfg.auth == {"type": "none"}
    assert cfg.trusted is False and cfg.pinned == [] and cfg.enabled is True


def test_new_fields_default_to_todays_behaviour():
    cfg = McpServerConfig(name="x", transport="stdio", command="c")
    assert cfg.project_id == "" and cfg.cwd == ""
    assert cfg.connect_timeout is None and cfg.call_timeout is None


def test_parse_mcp_json_reads_the_vs_code_servers_shape():
    # Fennara's own setup doc hands the user this shape; reading only "mcpServers"
    # made that import silently produce nothing.
    cfg = parse_mcp_json({"servers": {
        "fennara": {"type": "stdio", "command": "fennara-mcp",
                    "args": ["--project-path", "/p"]}}})
    by = {c.name: c for c in cfg}
    assert by["fennara"].transport == "stdio"
    assert by["fennara"].command == "fennara-mcp"
    assert by["fennara"].args == ["--project-path", "/p"]


def test_parse_mcp_json_reads_both_shapes_and_prefers_the_first():
    cfg = parse_mcp_json({"mcpServers": {"a": {"command": "aaa"}},
                          "servers": {"a": {"type": "stdio", "command": "bbb"},
                                      "b": {"type": "stdio", "command": "ccc"}}})
    by = {c.name: c for c in cfg}
    assert set(by) == {"a", "b"}
    assert by["a"].command == "aaa"


def test_parse_mcp_json_carries_cwd_when_given():
    cfg = parse_mcp_json({"mcpServers": {"f": {"command": "x", "cwd": "/proj"}}})
    assert cfg[0].cwd == "/proj"
