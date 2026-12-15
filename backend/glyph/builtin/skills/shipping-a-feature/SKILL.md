---
name: Shipping a feature
description: Use when the user wants to build something end-to-end — a feature, app, or website. Drives the work through clarify → build → UI/UX → polish instead of jumping straight to code.
---
1. Clarify first: load and follow `brainstorming` — actively ask the user what they want, agree the scope and what "done" means, before building anything.
2. If the work is non-trivial, shape it: load `solution-design` and design the components, data flow, and interfaces before writing code.
3. Before delegating, call the `brief` tool with the agreed concrete facts and goal — delegated sub-agents see only the brief + their task, not your conversation.
4. Build for function: delegate the build as a sub-agent with playbook `implement`, telling it to load and follow `software-development`. When starting from an empty project, act like a real developer — set up a proper dev environment first (folder structure, dependencies/`package.json`, lint, `git init` + an initial commit) rather than dropping a single file. Get it WORKING and tested first — not pretty.
5. Make it usable: delegate a UI/UX pass with playbook `design`, telling it to load `ui-ux-design` — flow, hierarchy, all states, accessibility, responsive. Iterate in the browser until it works well.
6. Then polish: only once function and UX are settled, delegate a `visual-polish` pass to make it look finished. Never polish work that may still change.
7. Verify the whole thing end-to-end and report what you built, which phases you ran, and how you checked each.
