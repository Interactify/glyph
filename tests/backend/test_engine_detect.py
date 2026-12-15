import re

from glyph.agent.engine_detect import (
    detect_engine, gate_for_engine, engine_role_hint, is_godot_fennara, read_scope_technology,
    GODOT_TOOL, GODOT_SKILL, UNREAL_SKILL,
)


def test_uproject_marker_wins_over_text(tmp_path):
    (tmp_path / "MyGame.uproject").write_text("{}")
    # filesystem says Unreal even though the text says godot
    assert detect_engine(str(tmp_path), "make a godot thing", "") == "unreal"


def test_project_godot_marker(tmp_path):
    (tmp_path / "project.godot").write_text("")
    assert detect_engine(str(tmp_path), "", "") == "godot"


def test_text_names_unreal_without_fs_marker(tmp_path):
    assert detect_engine(str(tmp_path), "build a shooter in Unreal Engine", "") == "unreal"


def test_scope_technology_names_godot(tmp_path):
    assert detect_engine(str(tmp_path), "make a game", "Godot 4 with GDScript") == "godot"


def test_both_named_resolves_to_non_godot(tmp_path):
    # no fs marker; text mentions both → the non-Godot engine wins (Godot bleed is the failure mode)
    assert detect_engine(str(tmp_path), "port my godot game to unreal", "") == "unreal"


def test_no_signal_is_unknown(tmp_path):
    assert detect_engine(str(tmp_path), "build a website", "React") == ""


def test_missing_dir_falls_back_to_text():
    assert detect_engine("/no/such/dir/xyz", "an Unreal project", "") == "unreal"


def test_unity_substring_not_matched_in_community(tmp_path):
    # "community" must NOT be read as "unity"
    assert detect_engine(str(tmp_path), "build a community forum", "") == ""


def test_gate_non_godot_hides_godot_tool_and_skill():
    tools, skills = gate_for_engine("unreal")
    assert tools == {GODOT_TOOL} and skills == {GODOT_SKILL}


def test_gate_godot_hides_unreal_skill():
    tools, skills = gate_for_engine("godot")
    assert tools == set() and skills == {UNREAL_SKILL}


def test_gate_unknown_gates_nothing():
    assert gate_for_engine("") == (set(), set())


def test_role_hint_only_for_non_godot():
    assert engine_role_hint("") == ""
    assert engine_role_hint("godot") == ""
    hint = engine_role_hint("unreal")
    assert "godot" in hint.lower() and "Building in Unreal Engine" in hint


def test_read_scope_technology(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore
    BlueprintStore(str(tmp_path)).set_scope("sess", "technology", "Unreal Engine 5")
    assert read_scope_technology(str(tmp_path), "sess") == "Unreal Engine 5"
    assert read_scope_technology(str(tmp_path), "missing") == ""
    assert read_scope_technology("/no/such/dir", "sess") == ""


def test_unreal_skill_present_and_mcp_driven():
    import pathlib
    import glyph
    p = pathlib.Path(glyph.__file__).parent / "builtin" / "skills" / "unreal-engine" / "SKILL.md"
    assert p.is_file(), "unreal-engine SKILL.md must exist"
    text = p.read_text(encoding="utf-8")
    assert "name: Building in Unreal Engine" in text
    assert "mcp_search" in text and "mcp_call" in text        # MCP-driven build/verify loop
    assert "godot check" not in text                          # must NOT steer to the godot tool


def test_godot_skill_has_engine_guard():
    import pathlib
    import glyph
    p = pathlib.Path(glyph.__file__).parent / "plugins" / "godot" / "skills" / "godot-game" / "SKILL.md"
    text = p.read_text(encoding="utf-8").lower()
    assert "godot engine only" in text                        # the hard guard line
    assert "unreal" in text                                   # names the other-engine case


from glyph.agent.engine_detect import (
    records_scripting_choice, is_cpp_conversion_path, project_has_cpp, cpp_allowed_for,
    is_godot_editor_path,
)


def test_records_scripting_choice():
    assert records_scripting_choice("Blueprint") is True
    assert records_scripting_choice("C++") is True
    assert records_scripting_choice("cpp only") is True
    assert records_scripting_choice("both blueprint and c++") is True
    assert records_scripting_choice("Unreal Engine 5") is False   # no language named
    assert records_scripting_choice("") is False


def test_is_cpp_conversion_path():
    assert is_cpp_conversion_path("/p/Source/TamoEditor.Target.cs") is True
    assert is_cpp_conversion_path("/p/Source/TamoGame/TamoGame.Build.cs") is True
    assert is_cpp_conversion_path("/p/Source/TamoGame/Foo.cpp") is True
    assert is_cpp_conversion_path("/p/Source/Bar.h") is True
    assert is_cpp_conversion_path("Source/Baz.hpp") is True
    assert is_cpp_conversion_path("/p/Content/Notes.md") is False
    assert is_cpp_conversion_path("/p/Config/DefaultEngine.ini") is False
    assert is_cpp_conversion_path("/p/tools/helper.cs") is False   # a .cs not under Source and not Build/Target


def test_is_godot_editor_path():
    assert is_godot_editor_path("/p/player.gd") is True
    assert is_godot_editor_path("/p/scenes/Main.tscn") is True
    assert is_godot_editor_path("/p/materials/grass.tres") is True
    assert is_godot_editor_path("/p/shaders/water.gdshader") is True
    assert is_godot_editor_path("/p/project.godot") is True
    assert is_godot_editor_path("project.godot") is True
    assert is_godot_editor_path("/p/PROJECT.GODOT") is True         # case-insensitive
    assert is_godot_editor_path("/p/README.md") is False
    assert is_godot_editor_path("/p/.github/workflows/ci.yml") is False
    assert is_godot_editor_path("/p/notes.md") is False
    assert is_godot_editor_path("/p/assets/sprite.png") is False


def test_project_has_cpp(tmp_path):
    assert project_has_cpp(str(tmp_path)) is False               # empty / BP-only
    src = tmp_path / "Source" / "TamoGame"
    src.mkdir(parents=True)
    (src / "TamoGame.Build.cs").write_text("// module")
    assert project_has_cpp(str(tmp_path)) is True
    assert project_has_cpp("/no/such/dir") is False               # failure-safe


def test_cpp_allowed_for():
    assert cpp_allowed_for("godot", "", False) is None            # non-unreal → no guard
    assert cpp_allowed_for("", "C++", False) is None
    assert cpp_allowed_for("unreal", "Blueprint", True) is True   # already C++ → allowed
    assert cpp_allowed_for("unreal", "we will use C++", False) is True
    assert cpp_allowed_for("unreal", "both", False) is True
    assert cpp_allowed_for("unreal", "Blueprint", False) is False # BP-scoped, BP-only → blocked
    assert cpp_allowed_for("unreal", "Unreal 5", False) is False  # unclear → safe default block


def test_unreal_skill_defaults_to_blueprint():
    import pathlib
    import glyph
    p = pathlib.Path(glyph.__file__).parent / "builtin" / "skills" / "unreal-engine" / "SKILL.md"
    text = p.read_text(encoding="utf-8").lower()
    assert "blueprint" in text
    # it must state C++ is only for a C++-scoped / already-C++ project
    assert "c++" in text and "scope" in text


def test_the_cli_godot_tool_survives_in_both_mode():
    tools, skills = gate_for_engine("godot", "both")
    assert "godot" not in tools


def test_fennara_mode_hides_the_cli_tool_from_a_godot_project():
    tools, skills = gate_for_engine("godot", "fennara")
    assert "godot" not in tools   # still present — export has no Fennara equivalent
    assert UNREAL_SKILL in skills


def test_a_non_godot_engine_still_hides_the_godot_tool_whatever_the_backend():
    for backend in ("both", "fennara", "cli"):
        tools, skills = gate_for_engine("unreal", backend)
        assert "godot" in tools
        assert GODOT_SKILL in skills


def test_a_godot_run_on_fennara_is_told_where_the_tools_are():
    hint = engine_role_hint("godot", "fennara")
    assert "mcp_search" in hint or "Fennara" in hint


def test_a_godot_run_on_the_cli_backend_gets_no_fennara_hint():
    assert engine_role_hint("godot", "cli") == ""


# ---- the Fennara role hint: intent -> tool, not just "Fennara exists" -----------------------
#
# The failure this closes: the OLD hint named categories ("scene inspection, editing,
# diagnostics and screenshots") and pointed at the gateway as if every tool had to be
# discovered, even though six of them are pinned as native tools already. A real run needed
# Godot input actions, `project_settings` was sitting right there, and the model still burned
# three minutes on a hanging `godot --headless -s script` and was about to hand-splice
# `project.godot` — which triggers Godot's reload prompt and drops Fennara's daemon. These tests
# pin the NEW hint's content: one tool per intent, exact tool-name spelling, and a reachability
# story for the five tools that are not pinned (see `plugins.godot.provision.DEFAULT_PINNED`).

#: The complete, authoritative set of tool names Fennara exposes — copied from the spec, not
#: derived from `DEFAULT_PINNED`, so a typo'd name in the hint can be caught even if it typo's
#: its way into looking like a plausible pinned/unpinned name.
_ALL_FENNARA_TOOLS = {
    "fennara_status", "write_or_update_file", "run_scene_edit_script",
    "run_asset_import_script", "get_scene_tree", "script_diagnostics", "screenshot_scene",
    "get_node_properties", "get_class_info", "validate_scene", "project_settings",
    "runtime_session", "runtime_script", "scrape_editor",
}


def test_fennara_hint_maps_each_intent_to_a_tool():
    hint = engine_role_hint("godot", "fennara")
    # the ten surfaces named in the spec, each pinned to the tool that does it
    for tool in ("write_or_update_file", "script_diagnostics", "get_scene_tree",
                 "get_node_properties", "run_scene_edit_script", "validate_scene",
                 "screenshot_scene", "runtime_session", "runtime_script", "project_settings",
                 "get_class_info"):
        assert f"`{tool}`" in hint, f"{tool!r} missing from the fennara role hint"
    # the tenth surface — a build — is the one job that is NOT a Fennara tool
    assert "`godot`" in hint and "export" in hint


def test_fennara_hint_tool_names_spelled_exactly():
    """Every backtick-quoted, underscore-bearing token that looks like a Fennara tool name must
    actually be one — this is what would catch a typo like `run_update_file` slipping into the
    hint (a map naming a tool that doesn't exist is worse than no map)."""
    hint = engine_role_hint("godot", "fennara")
    quoted = re.findall(r"`([a-z_]+)`", hint)
    named_tools = [q for q in quoted if "_" in q and q not in ("mcp_search", "mcp_call")]
    assert len(named_tools) >= 10
    for name in named_tools:
        assert name in _ALL_FENNARA_TOOLS, f"{name!r} is not a real Fennara tool name"


def test_fennara_hint_gives_a_uniform_way_to_reach_unpinned_tools():
    """project_settings, get_class_info and get_node_properties are NOT pinned as native tools (see
    `plugins.godot.provision.DEFAULT_PINNED`) — they only exist behind `mcp_search`/`mcp_call`. The hint must
    say how to reach them WITHOUT requiring the model to first work out which of the ten tools named
    above are in that unpinned set.

    `runtime_session`/`runtime_script` left this set when they were pinned: a real 33-task plan gated
    19 of its tasks on running the game, so the commonest check was the one behind the extra hop."""
    from glyph.plugins.godot.provision import DEFAULT_PINNED
    unpinned = _ALL_FENNARA_TOOLS - {
        "fennara_status", "run_asset_import_script", "scrape_editor",
    } - set(DEFAULT_PINNED)
    assert unpinned == {"project_settings", "get_class_info", "get_node_properties"}
    hint = engine_role_hint("godot", "fennara")
    assert "mcp_search" in hint and "mcp_call" in hint
    # stated once, generically, ahead of the per-tool mapping — not repeated per unpinned tool,
    # which would require the model to already know which group each tool falls into
    assert hint.count("mcp_search") == 1 and hint.count("mcp_call") == 1
    assert hint.index("mcp_search") < hint.index("write_or_update_file")


def test_fennara_hint_names_the_trap_that_prompted_this_fix():
    """The observed failure: a hanging `godot --headless` CLI call, and a hand-edit of
    project.godot for input actions (which triggers Godot's own reload prompt and drops
    Fennara's daemon). The hint must rule out both, not just describe the happy path."""
    hint = engine_role_hint("godot", "fennara")
    assert "command line" in hint.lower()
    assert "project.godot" in hint


def test_godot_both_and_cli_backends_unchanged():
    assert engine_role_hint("godot") == ""            # default backend is "both"
    assert engine_role_hint("godot", "both") == ""
    assert engine_role_hint("godot", "cli") == ""


def test_non_godot_engine_hint_unchanged():
    assert engine_role_hint("unreal") == (
        "This project targets unreal (a non-Godot game engine). Use the MCP tools "
        "(mcp_search/mcp_call) for engine work; the `godot` tool is not available here. "
        "Load the 'Building in Unreal Engine' skill with `skills`."
    )
    assert engine_role_hint("unity") == (
        "This project targets unity (a non-Godot game engine). Use the MCP tools "
        "(mcp_search/mcp_call) for engine work; the `godot` tool is not available here."
    )
    assert engine_role_hint("") == ""


# ---- is_godot_fennara: the entire gate for the tree-phase Fennara paragraph -----------------
def test_is_godot_fennara_is_true_for_exactly_one_matrix_cell():
    # {"godot", "unreal", "unity", ""} x {"both", "fennara", "cli"} — only (godot, fennara) is True
    engines = ("godot", "unreal", "unity", "")
    backends = ("both", "fennara", "cli")
    true_cells = [(e, b) for e in engines for b in backends if is_godot_fennara(e, b)]
    assert true_cells == [("godot", "fennara")]


def test_is_godot_fennara_false_for_godot_on_both_and_cli():
    # the CLI is a genuinely valid check under "both"; under "cli" it's the only path — neither
    # backend supports the paragraph's "narrowed to export"/"bypasses Fennara" claims
    assert is_godot_fennara("godot", "both") is False
    assert is_godot_fennara("godot", "cli") is False


def test_is_godot_fennara_false_for_every_non_godot_engine_on_fennara():
    for engine in ("unreal", "unity", ""):
        assert is_godot_fennara(engine, "fennara") is False


def test_is_godot_fennara_default_backend_is_both():
    # matches gate_for_engine/engine_role_hint's own default, and "both" is never Fennara-only
    assert is_godot_fennara("godot") is False
