"""ToolRegistry: a core is shown, the rest is hidden but dispatchable (tools on demand).

The schemas in `schemas()` ride in every turn's prompt, so a registry restricted to a core keeps
the rest out of it until they are exposed — by the run's evidence, by `find_tool`, or by a call to
the tool's name. Hidden tools stay dispatchable via get(). A registry never restricted shows all.
"""
from __future__ import annotations

from pydantic import BaseModel

from glyph.tools.base import Tool, ToolRegistry


class _Args(BaseModel):
    pass


def _tool(name, description=None):
    t = type(f"T_{name}", (Tool,), {
        "name": name, "description": description or name, "args_model": _Args,
        "run": lambda self, args: {"ok": True},
    })
    return t()


def _shown(reg):
    return {s["function"]["name"] for s in reg.schemas()}


def test_all_shown_when_never_restricted():
    reg = ToolRegistry([_tool("files"), _tool("shell")])
    assert _shown(reg) == {"files", "shell"}


def test_hidden_tools_are_dispatchable():
    reg = ToolRegistry([_tool("files"), _tool("github")], core={"files"})
    assert _shown(reg) == {"files"}       # github hidden from the model
    assert reg.get("github") is not None  # …but still dispatchable if referenced


def test_activate_tools_exposes_and_bumps_revision():
    reg = ToolRegistry([_tool("files"), _tool("github")], core={"files"})
    rev0 = reg.revision
    assert reg.activate_tools(["github"]) == ["github"]
    assert reg.revision != rev0
    assert "github" in _shown(reg)


def test_activate_unknown_or_already_shown_is_noop():
    reg = ToolRegistry([_tool("files"), _tool("github")], core={"files"})
    assert reg.activate_tools(["nope"]) == []
    reg.activate_tools(["github"])
    rev = reg.revision
    assert reg.activate_tools(["github"]) == []   # already shown → no change
    assert reg.revision == rev


def test_restrict_to_after_construction_is_the_same_as_a_core():
    reg = ToolRegistry([_tool("files"), _tool("github"), _tool("godot")])
    rev = reg.revision
    reg.restrict_to({"files"})
    assert _shown(reg) == {"files"} and reg.revision == rev + 1
    assert [t.name for t in reg.hidden()] == ["github", "godot"]
    reg.restrict_to({"files"})
    assert reg.revision == rev + 1            # the same core again changes nothing


def test_a_core_name_absent_from_the_registry_is_ignored():
    # a core naming a tool that wasn't registered (disabled, gated out) must not crash schemas()
    reg = ToolRegistry([_tool("files")], core={"files", "github"})
    assert _shown(reg) == {"files"}
    assert reg.activate_tools(["github"]) == []   # harmless even if the tool is absent


# ---- find_tool meta-tool -------------------------------------------------

async def test_find_tool_exposes_the_best_match():
    from glyph.builtin.tools import FindToolTool
    reg = ToolRegistry([_tool("files"), _tool("github", "Work with GitHub issues and pull requests"),
                        _tool("godot", "Run the Godot engine headless")], core={"files", "find_tool"})
    ft = FindToolTool(reg)
    reg.register(ft)
    res = await ft.run(ft.args_model(query="open a github issue"))
    assert res["ok"] is True
    assert [x["name"] for x in res["loaded"]] == ["github"]
    assert "github" in _shown(reg) and "godot" not in _shown(reg)


async def test_find_tool_loads_at_most_four():
    from glyph.builtin.tools import FindToolTool
    reg = ToolRegistry([_tool(f"web{i}", "web page tool") for i in range(7)] + [_tool("files")],
                       core={"files"})
    ft = FindToolTool(reg)
    res = await ft.run(ft.args_model(query="web page"))
    assert len(res["loaded"]) == 4


def test_find_tool_description_lists_hidden_names():
    from glyph.builtin.tools import FindToolTool
    reg = ToolRegistry([_tool("files"), _tool("github"), _tool("godot")], core={"files"})
    ft = FindToolTool(reg)
    assert "github" in ft.description and "godot" in ft.description
    reg.activate_tools(["github"])
    assert "Available on request: godot." in ft.description
