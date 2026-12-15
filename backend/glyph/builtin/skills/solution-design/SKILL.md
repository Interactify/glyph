---
name: Solution design
description: Design the shape of a solution — components, data flow, interfaces, error handling — before writing code.
---
1. Start from the agreed goal. Explore the existing code with `code_search`/`files`/`shell` so the design fits current patterns, not a greenfield ideal.
2. Break the solution into small units, each with ONE clear purpose and a well-defined interface. For each, note: what it does, how it's used, what it depends on.
3. Map the data flow between units and where state lives. Keep boundaries so one unit can change without breaking the others.
4. Decide error handling per boundary: what can fail, what the user sees, what gets logged.
5. Prefer the smallest design that meets the goal; call out trade-offs and anything deferred.
6. Write the design as a short doc with `files` (components, data flow, interfaces, risks) and confirm it with the user.
7. Hand off to `software-development` to build it test-first. Do NOT implement here.
