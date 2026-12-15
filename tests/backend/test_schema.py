"""Guards the tool JSON schemas we hand the LLM against drift."""
from glyph.tools.shell import ShellTool
from glyph.tools.browser import BrowserTool


def test_shell_schema_requires_command():
    schema = ShellTool().json_schema()
    assert schema["type"] == "function"
    assert schema["function"]["name"] == "shell"
    params = schema["function"]["parameters"]
    assert "command" in params["required"]
    assert set(params["properties"]) >= {"command", "workdir", "timeout_sec"}


def test_browser_schema_exposes_action_enum():
    schema = BrowserTool().json_schema()
    assert schema["function"]["name"] == "browser"
    action = schema["function"]["parameters"]["properties"]["action"]
    assert set(action["enum"]) == {"navigate", "read", "click", "type", "scroll", "screenshot",
                                    "sign_in", "press", "drag", "wheel", "resize", "wait",
                                    "console", "back", "forward", "reload", "tabs", "new_tab",
                                    "switch_tab", "close_tab", "hover", "find", "images",
                                    "view_image", "download", "upload", "dialog"}


def test_escalate_tool_registered_and_schema():
    from glyph.builtin import builtin_tools
    names = {m.name for m, _f in builtin_tools()}
    assert "escalate" in names
    from glyph.builtin.tools import EscalateTool
    schema = EscalateTool().json_schema()
    assert schema["function"]["name"] == "escalate"
    assert "title" in schema["function"]["parameters"]["required"]


async def test_escalate_without_notifier_is_unavailable():
    from glyph.builtin.tools import EscalateTool, EscalateArgs
    res = await EscalateTool().run(EscalateArgs(title="x"))
    assert res["ok"] is False


