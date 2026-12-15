---
name: Modelling 3D assets in Blender
description: Use when the user wants to model, edit, inspect or export 3D assets with Blender — game-ready props, characters, levels, or any mesh work. Drives a live Blender through the blender MCP tools (inspect → look up the API → execute → verify → render) and exports engine-ready glTF/FBX.
---
**Blender is a DCC tool, not a game engine.** It produces the ASSET. Integrating that asset into a game is the engine's job — when the project targets Godot, Unreal or Unity, finish here with an exported file and hand over to that engine's own skill and tools. Never try to build game logic in Blender.

**The tools.** `execute_blender_code` is the ONLY tool that changes anything — modelling, saving, exporting, all of it runs as Python inside the live Blender. Everything else reads: `get_objects_summary` and `get_object_detail_summary` (the scene), `search_api_docs` / `get_python_api_docs` / `search_manual_docs` (the reference), `render_thumbnail_to_path` / `render_viewport_to_path` / `get_screenshot_of_window_as_image` (seeing the result), and the `get_blendfile_summary_*` family (file state). More tools exist behind `mcp_search`/`mcp_call` — look there before assuming something is impossible.

1. Follow the `software-development` flow (clarify → build → verify). The steps below are the Blender specifics. Work like a 3D artist with a technical brief: reference first, blocking before detail, and a tight look-at-it loop — never one giant script that builds the whole asset blind.

2. Clarify what the asset IS before touching Blender: what object, what style (low-poly / stylised / realistic), roughly what triangle budget, what engine it is going into, and real-world size in metres. Size and budget are the two the user almost never volunteers and that are expensive to retrofit.

3. **Never write `bpy` from memory.** Blender's Python API changes between versions, and a wrong operator name fails silently in ways that look like your model is wrong. Call `search_api_docs` for a concept ("bmesh triangulate", "export gltf") or `get_python_api_docs` for an exact identifier BEFORE writing the call. `search_manual_docs` explains what a feature is FOR when you know the concept but not the workflow. This is not optional politeness — it is the single biggest source of wasted rounds here.

4. **Orient before every change.** `get_objects_summary` gives the collection hierarchy and object names; `get_object_detail_summary` gives one object in depth. Object names are how every later call addresses things, so read them rather than assuming `"Cube"`.

5. **How to get data back out of `execute_blender_code`.** It returns `{"status", "result", "stdout"}`. Assign to a variable named `result` for structured data — `result = {"tris": n, "bbox": [...]}` comes back as JSON. `print()` is captured into `stdout`, good for progress and quick looks. Prefer `result` whenever you intend to act on the number: parsing it out of prose you printed is how a wrong value slips through.

6. **`status: ok` means the code ran, NOT that the model is right.** Always read the state back. After a modelling step, query the thing you claimed to change — triangle count, object dimensions, modifier stack, UV layers — and compare it to what you intended. A script that ran cleanly and produced a mangled mesh is the normal failure here, not the exotic one.

7. **The loop, in this order:**
   - **Inspect** — `get_objects_summary` / `get_object_detail_summary`.
   - **Look up** — `search_api_docs` / `get_python_api_docs`.
   - **Act** — one focused `execute_blender_code` step. Small steps: block the shape, then refine, then UV, then material. A single script that does all four cannot be debugged when the result looks wrong.
   - **Measure** — read back the numbers that matter (below) via `result`.
   - **Look** — `render_thumbnail_to_path` for the cheap check every step or two, `render_viewport_to_path` when it matters, `get_screenshot_of_window_as_image` to see the actual viewport including wireframe and selection state. Then SAY what you see and fix what is wrong. Never claim a model looks right without having rendered it.

8. **Game-asset discipline — measure these, don't eyeball them:**
   - **Scale in metres.** Blender's default unit is METERS; a door is ~2 m, a chair ~0.9 m. Wrong scale is the most common import failure in every engine.
   - **Apply transforms** before export (`bpy.ops.object.transform_apply`) so scale is 1,1,1 and rotation 0. Unapplied scale breaks physics, normals and instancing downstream.
   - **Origin where the asset is placed from** — usually the base centre for props, so it sits on the floor at Z=0.
   - **Triangle budget** — count it (`sum(len(p.vertices) - 2 for p in me.polygons)`) and report it against the budget agreed in step 2.
   - **No n-gons on anything that deforms or subdivides** — count them (`sum(1 for p in me.polygons if len(p.vertices) > 4)`) and triangulate or re-topologise if present. Quads are the target.
   - **UVs** — a game asset without a UV layer cannot be textured. Verify `me.uv_layers` is non-empty and unwrap if not.
   - **Names** — meaningful object and mesh names, no `Cube.003`. They survive export and become the node names in the engine.

9. **Saving — never overwrite the user's open file.** Check `get_blendfile_summary_path_info` for where the file lives and whether it has unsaved changes. Save only with `bpy.ops.wm.save_as_mainfile(filepath=<NEW path>, copy=True)` to a NEW filename. `copy=True` keeps the user's session pointed at their own file. Do not call `bpy.ops.wm.save_mainfile()`. The user's work is not yours to overwrite, and `execute_blender_code` runs without an approval prompt — this rule is the only thing standing between a bad script and their file.

10. **Export — glTF 2.0 is the default.** `bpy.ops.export_scene.gltf(filepath=..., export_format='GLB')` produces a single self-contained file that Godot, Unity and Unreal all import. Use FBX (`bpy.ops.export_scene.fbx`) when the user's pipeline specifically wants it — common for Unity and Unreal — and be aware the axis and unit conventions differ, so verify the result in the engine rather than assuming. Look up the current export arguments with `get_python_api_docs` first; these operators carry a lot of options and they change between releases. Afterwards, VERIFY the file exists and has a plausible size (`os.path.getsize`) and report the path — an export that silently wrote nothing returns `status: ok` just like a good one.

11. **Handoff.** When the asset is exported, stop and hand over: for Godot use the `godot` tool and the `Building a Godot game` skill, for Unreal the `Building in Unreal Engine` skill. Report the exported path, the triangle count, the dimensions in metres, and anything you could not verify.

12. **Honesty.** A render is a still from one angle — it does not prove topology is clean, that the asset deforms well when rigged, or that it reads correctly in motion. When something can only be judged live in Blender or in the engine, say so plainly and ask the user via `clarify` to look. Do not describe a model as "game-ready" unless you have measured the things in step 8 and can quote the numbers.
