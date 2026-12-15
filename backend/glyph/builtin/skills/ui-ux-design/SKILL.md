---
name: UI/UX design
description: Design clear, usable web interfaces — flow, hierarchy, states, accessibility — researching current patterns online, and verify they work in the browser. (Visual polish comes after, via visual-polish.)
---
1. Start from the user's goal and who uses it. Sketch the key screens and flows before anything else.
2. Research real patterns when it helps: you have `search` + `browser` — look at how good, current sites/apps of this kind lay things out and flow, and borrow proven layout/interaction patterns instead of inventing from memory.
3. Follow the project's existing patterns and components — read them with `files`/`code_search` and reuse them rather than inventing new ones.
4. Establish a clear structure: one primary action per view, logical grouping, and an obvious path through the main flow.
5. Design every state, not just the happy path: loading, empty, error, and disabled.
6. Cover accessibility and responsiveness: keyboard focus, labels and contrast, and a layout that holds from mobile to desktop.
7. Build it, then VERIFY it WORKS the way a user would: run the app and use `browser` to go through the flow with real input — click, type, `press` keys (Escape, Enter, Tab), `drag`, `wheel` — screenshot each state, and read `console` for errors. The app's own debug flags or self-tests are not a user; don't let them stand in for using it. Fix what doesn't work.
8. Leave the final aesthetic finish (refined spacing/type/colour/motion) to `visual-polish` — here, focus on it being usable and correct.
