---
name: Building in Unreal Engine
description: Use when the user wants to build or edit something in Unreal Engine. Drives the work through the Unreal MCP tools (mcp_search → mcp_call) as the build-and-verify loop — never the godot tool.
---
1. Follow the `software-development` flow (clarify → build → verify). The steps below are the Unreal specifics. Act like a real Unreal developer working through the editor's automation tools.
2. **Blueprint by default; C++ only when scoped.** Work through the MCP tools on **Blueprints** unless the project is already a C++ project or the user scoped its technology as C++/both. NEVER convert a Blueprint project to C++ on your own initiative — do not add a `Source/` module, `*.Build.cs`, or `*.Target.cs`. If a task seems to need C++ and the project is Blueprint, ask the user (via `clarify`) to scope the technology as C++ first; otherwise stay in Blueprint.
3. Clarify: pin down what to build/change (level, actors, Blueprints, materials, meshes), the target, and scope. Default to concrete, verifiable changes.
4. Find the tools, don't guess them: Unreal is exposed via MCP. Call `mcp_search` with a capability keyword (e.g. "add a cube to the scene", "create blueprint", "set material") to find the exact tool + its input schema, then run it with `mcp_call`. Do NOT assume tool names from memory — search first. If `mcp_search` finds nothing, tell the user the Unreal MCP server may not be connected or may not expose that toolset.
5. Record the brief: call `brief` with the concrete facts (what is being built, the level/asset names, the target) and a project_dir. Every delegated builder gets ONLY the brief plus its task, so it must carry every fact.
6. The build loop — use `mcp_search`/`mcp_call` as your gate: make one change via `mcp_call`, then verify it by reading state back through MCP (e.g. query the scene/actors, the Blueprint graph, the asset) — not by guessing. Keep changes small and check each one.
7. NEVER use the `godot` tool here — this is Unreal, not Godot. There is no Godot project and no Godot checks apply. Verification runs through the Unreal MCP tools.
8. Verify each task with the RIGHT check for its size: a single actor/asset/Blueprint change is done when reading it back via MCP shows the expected state. Do not set "the whole level runs" as the acceptance of one small change.
9. Honesty: some things can only be confirmed by a running editor (real input, play-in-editor, timing, feel). If an MCP read-back can't confirm it, say so and ask the user via `clarify` to check in the editor.
