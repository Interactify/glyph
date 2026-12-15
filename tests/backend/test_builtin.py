import pytest
from glyph.builtin import builtin_skills, builtin_tools
from glyph.builtin.tools import FilesTool, FilesArgs


def test_builtin_skills_are_discovered_and_marked():
    skills = builtin_skills()
    names = [s.name for s in skills]
    assert any("research" in n.lower() for n in names)
    assert all(s.tier == "builtin" for s in skills)


def test_broad_skill_set_is_bundled():
    names = {s.name.lower() for s in builtin_skills()}
    for expected in ("web research", "software development", "devops",
                     "data science", "note-taking", "using glyph tools"):
        assert any(expected in n for n in names), expected


def test_front_of_work_skills_are_bundled():
    names = {s.name.lower() for s in builtin_skills()}
    for expected in ("brainstorming", "solution design", "ui/ux design"):
        assert any(expected in n for n in names), expected


def test_build_flow_skills_are_bundled():
    names = {s.name.lower() for s in builtin_skills()}
    for expected in ("shipping a feature", "building a website", "visual polish"):
        assert any(expected in n for n in names), expected


def _builtin_body(name_substr):
    return next(s.body.lower() for s in builtin_skills() if name_substr in s.name.lower())


def test_building_a_website_sets_up_a_real_dev_environment():
    body = _builtin_body("building a website")
    for cue in ("research", "git init", "lint", "package.json"):
        assert cue in body, cue


def test_shipping_a_feature_sets_up_env_for_an_empty_project():
    body = _builtin_body("shipping a feature")
    assert "empty project" in body and "git init" in body


def test_visual_skills_research_design_trends_online():
    uiux = _builtin_body("ui/ux design")
    assert "research" in uiux and ("browser" in uiux or "search" in uiux)
    polish = _builtin_body("visual polish")
    assert "research" in polish and "trend" in polish


def test_legal_guidance_skill_verifies_against_the_source():
    names = {s.name.lower() for s in builtin_skills()}
    assert any("legal" in n for n in names), "legal-guidance skill not bundled"
    body = _builtin_body("legal")
    assert "primary source" in body            # verify against the real law, not memory
    assert "memory" in body                    # the anti-double-down rule references trusting source over memory
    assert "not legal advice" in body          # advisory disclaimer


def test_project_build_is_plan_only():
    # the skill is bundled as the overview; the PROCEDURES live in plan_phases.py (code decides
    # the phase). The plan-only guarantees now hold on the injected instructions.
    names = {s.name.lower() for s in builtin_skills()}
    assert any("project build" in n for n in names), "project-build skill not bundled"
    from glyph.agent.plan_phases import SCOPE_INSTRUCTION, TREE_INSTRUCTION
    assert "brief" in SCOPE_INSTRUCTION.lower()
    for cue in ("task_write", "task_decompose"):
        assert cue in TREE_INSTRUCTION, cue
    assert "Do NOT execute, delegate, or verify anything yourself." in TREE_INSTRUCTION
    assert "STOP" in TREE_INSTRUCTION


def test_builtin_skills_have_no_hardcoded_urls():
    # A past curator skill hardcoded a failing URL and caused a browser loop —
    # builtin procedures must describe steps, never bake in brittle links.
    for s in builtin_skills():
        assert "http://" not in s.body and "https://" not in s.body, s.name


def test_build_skills_record_a_brief_before_building():
    web = _builtin_body("building a website")
    ship = _builtin_body("shipping a feature")
    assert "brief" in web and "brief" in ship   # both tell the agent to set the brief


def test_project_build_emits_checks():
    from glyph.agent.plan_phases import TREE_INSTRUCTION
    body = TREE_INSTRUCTION.lower()
    assert "checks" in body
    # mentions machine-runnable acceptance the engine will run
    assert any(k in body for k in ("file_exists", "http_ok", "command"))


def test_project_build_scoping_loop():
    from glyph.agent.plan_phases import SCOPE_INSTRUCTION, TREE_INSTRUCTION
    for cue in ("scope_status", "scope_set", "scope_skip"):
        assert cue in SCOPE_INSTRUCTION
    assert "task_write" in TREE_INSTRUCTION  # plan-writing phase writes the task tree


def test_project_build_scoping_asks_one_at_a_time_with_options():
    from glyph.agent.plan_phases import SCOPE_INSTRUCTION
    body = SCOPE_INSTRUCTION.lower()
    assert "scope_status" in body and "scope_set" in body
    assert "options" in body          # clarify with clickable choices
    assert "one dimension at a time" in body


def test_project_build_does_one_phase_per_run():
    # one phase per run is now ENFORCED by code (the engine injects exactly one phase's
    # instruction) — each instruction still carries its own STOP boundary, and the scope phase
    # explicitly refuses the tree
    from glyph.agent.plan_phases import COMPONENTS_INSTRUCTION, SCOPE_INSTRUCTION
    assert "STOP" in SCOPE_INSTRUCTION and "STOP" in COMPONENTS_INSTRUCTION
    assert "Do NOT write components or a task tree" in SCOPE_INSTRUCTION
    assert "Do NOT write the task tree" in COMPONENTS_INSTRUCTION


def test_builtin_tools_expose_metadata():
    tools = builtin_tools()
    by_name = {m.name: m for m, _factory in tools}
    assert "files" in by_name and "python" in by_name
    assert by_name["python"].dangerous is True
    assert by_name["files"].dangerous is False
    meta, factory = next(t for t in tools if t[0].name == "files")
    assert factory().name == "files"


@pytest.mark.asyncio
async def test_files_guard_blocks_cpp_conversion_when_not_allowed(tmp_path):
    t = FilesTool()
    t.base_dir = str(tmp_path)
    t.cpp_allowed = False
    # a Build.cs write is refused
    res = await t.run(FilesArgs(action="write", path="Source/TamoGame/TamoGame.Build.cs",
                                content="// module"))
    assert res["ok"] is False and "C++" in res["error"]
    # a C++ source under Source/ is refused
    res2 = await t.run(FilesArgs(action="write", path="Source/TamoGame/Foo.cpp", content="int x;"))
    assert res2["ok"] is False
    # a normal content file in the same project is still allowed
    res3 = await t.run(FilesArgs(action="write", path="Notes.md", content="hi"))
    assert res3["ok"] is True


@pytest.mark.asyncio
async def test_files_guard_allows_when_cpp_permitted(tmp_path):
    for allowed in (True, None):     # True = C++ scoped/existing; None = not an Unreal project
        t = FilesTool()
        t.base_dir = str(tmp_path)
        t.cpp_allowed = allowed
        res = await t.run(FilesArgs(action="write", path="Source/TamoGame/TamoGame.Build.cs",
                                    content="// module"))
        assert res["ok"] is True, f"cpp_allowed={allowed} should permit the write"


@pytest.mark.asyncio
async def test_files_guard_blocks_godot_source_write_when_fennara_is_not_connected(tmp_path):
    (tmp_path / "project.godot").write_text("[application]\n")
    t = FilesTool()
    t.base_dir = str(tmp_path)
    t.godot_fennara = True                 # no writer wired: no Fennara connection for this folder
    res = await t.run(FilesArgs(action="write", path="player.gd", content="extends Node"))
    assert res["ok"] is False and "restart the Godot editor" in res["error"]
    assert not (tmp_path / "player.gd").exists()


@pytest.mark.asyncio
async def test_files_guard_blocks_project_godot_write_when_fennara_is_not_connected(tmp_path):
    (tmp_path / "project.godot").write_text("[application]\n")
    t = FilesTool()
    t.base_dir = str(tmp_path)
    t.godot_fennara = True
    res = await t.run(FilesArgs(action="write", path="project.godot", content="[application]"))
    assert res["ok"] is False and "restart the Godot editor" in res["error"]


@pytest.mark.asyncio
async def test_files_guard_allows_non_editor_files_when_fennara(tmp_path):
    # A Godot project also holds READMEs, CI config, and asset sources with no editor import
    # state — those must NOT be refused just because the run is Godot-on-Fennara.
    t = FilesTool()
    t.base_dir = str(tmp_path)
    t.godot_fennara = True
    for path, content in (("README.md", "# hi"), ("data.json", "{}")):
        res = await t.run(FilesArgs(action="write", path=path, content=content))
        assert res["ok"] is True, f"{path} should be allowed"


@pytest.mark.asyncio
async def test_files_guard_allows_godot_source_when_not_fennara(tmp_path):
    for flag in (False, None):    # False = default (not Godot-on-Fennara); None = never set
        t = FilesTool()
        t.base_dir = str(tmp_path)
        if flag is not None:
            t.godot_fennara = flag
        res = await t.run(FilesArgs(action="write", path="player.gd", content="extends Node"))
        assert res["ok"] is True, f"godot_fennara={flag!r} should permit the write"


@pytest.mark.asyncio
async def test_files_guard_never_refuses_read_or_list_of_godot_files(tmp_path):
    t = FilesTool()
    t.base_dir = str(tmp_path)
    t.godot_fennara = True
    (tmp_path / "player.gd").write_text("extends Node")
    res = await t.run(FilesArgs(action="read", path="player.gd"))
    assert res["ok"] is True
    res2 = await t.run(FilesArgs(action="list", path="."))
    assert res2["ok"] is True


@pytest.mark.asyncio
async def test_files_guard_does_not_send_the_agent_back_to_a_tool_that_is_down(tmp_path):
    """Both write paths close at once when the daemon dies: Fennara's `write_or_update_file` answers
    daemon-down and this guard refuses the direct write. A refusal that only names the tool that is
    failing is an invitation to loop — the observed failure was the agent inventing a way to splice
    the file itself. The refusal has to name the human action that actually reopens a door."""
    (tmp_path / "project.godot").write_text("[application]\n")
    t = FilesTool()
    t.base_dir = str(tmp_path)
    t.godot_fennara = True

    async def down(root, payload):
        return None                         # no connected Fennara server for this folder
    t.fennara_write = down
    res = await t.run(FilesArgs(action="write", path="player.gd", content="extends Node"))
    assert res["ok"] is False
    assert "no Fennara connection" in res["error"] and "restart the Godot editor" in res["error"]



# ---- 26/9 review: a write the editor tracks goes THROUGH the editor, not refused ---------------

def _godot(tmp_path, sub=""):
    root = tmp_path / sub if sub else tmp_path
    root.mkdir(parents=True, exist_ok=True)
    (root / "project.godot").write_text("[application]\n")
    return root


def _routed(tmp_path, answer=None):
    sent: list = []

    async def write(root, payload):
        sent.append((root, payload))
        return answer if answer is not None else {
            "ok": True, "content": "Tool: write_or_update_file\nStatus: success\nScript diagnostics: 0 errors"}
    t = FilesTool()
    t.base_dir = str(tmp_path)
    t.godot_fennara = True
    t.fennara_write = write
    return t, sent


@pytest.mark.asyncio
async def test_a_write_the_editor_tracks_is_made_by_the_editor(tmp_path):
    root = _godot(tmp_path)
    t, sent = _routed(tmp_path)
    res = await t.run(FilesArgs(action="write", path="actors/player.gd", content="extends Node"))
    assert res["ok"] is True and res["written_by"] == "the Godot editor (Fennara)"
    assert "0 errors" in res["editor_said"]
    assert sent == [(str(root), {"file_path": "res://actors/player.gd", "mode": "write",
                                 "new_content": "extends Node"})]
    assert not (tmp_path / "actors" / "player.gd").exists()     # not written behind its back


@pytest.mark.asyncio
async def test_an_edit_becomes_the_editors_update(tmp_path):
    _godot(tmp_path)
    t, sent = _routed(tmp_path)
    await t.run(FilesArgs(action="edit", path="main.tscn", find="a", replace="b"))
    assert sent[0][1] == {"file_path": "res://main.tscn", "mode": "update",
                          "old_content": "a", "new_content": "b"}


@pytest.mark.asyncio
async def test_a_godot_folder_one_down_is_the_res_root(tmp_path):
    root = _godot(tmp_path, "game")
    t, sent = _routed(tmp_path)
    await t.run(FilesArgs(action="write", path="game/scenes/level.tscn", content="[gd_scene]"))
    assert sent[0][0] == str(root) and sent[0][1]["file_path"] == "res://scenes/level.tscn"
    await t.run(FilesArgs(action="write", path="res://scenes/other.tscn", content="[gd_scene]"))
    assert sent[1][1]["file_path"] == "res://scenes/other.tscn"   # res:// resolves, not refused


@pytest.mark.asyncio
async def test_an_editor_error_is_not_reported_as_written(tmp_path):
    _godot(tmp_path)
    t, _ = _routed(tmp_path, {"ok": True, "content": "Tool: write_or_update_file\nStatus: error\nOLD_CONTENT NOT FOUND"})
    res = await t.run(FilesArgs(action="edit", path="p.gd", find="x", replace="y"))
    assert res["ok"] is False and "OLD_CONTENT NOT FOUND" in res["editor_said"]


@pytest.mark.asyncio
async def test_what_the_editor_does_not_track_is_written_directly(tmp_path):
    _godot(tmp_path)
    t, sent = _routed(tmp_path)
    res = await t.run(FilesArgs(action="write", path=".fennara/tmp/probe.gd", content="extends Node"))
    assert res["ok"] is True and sent == []
    assert (tmp_path / ".fennara" / "tmp" / "probe.gd").read_text() == "extends Node"
    res = await t.run(FilesArgs(action="write", path="notes/plan.md", content="# plan"))
    assert res["ok"] is True and sent == []


@pytest.mark.asyncio
async def test_a_gd_file_in_no_godot_folder_is_just_a_file(tmp_path):
    t, sent = _routed(tmp_path)
    res = await t.run(FilesArgs(action="write", path="tools/gen.gd", content="extends Node"))
    assert res["ok"] is True and sent == []
