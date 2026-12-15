---
name: Layout-first design
description: Use BEFORE building or redesigning any UI/screen/page, when the result must not look like generic templated "AI slop" — commit to one layout archetype (the structure that fits what the user is there to do) before styling anything. Owns the composition; hand off to ui-ux-design and visual-polish for flow and finish.
---
1. Run this FIRST, before `ui-ux-design` and `visual-polish`. Most weak UI is compositional, not cosmetic — the wrong layout can't be rescued by better colours later. You fix it here, by committing to a structure, then let the other skills add flow, states, and the aesthetic finish.
2. Commit to exactly ONE layout archetype before anything else. Ask what the user is here to DO, and pick a single archetype — it dictates the whole layout:
   - **Monitor** — dashboards, status pages (scan many values at a glance)
   - **Operate** — consoles, admin panels (act on things, run tasks)
   - **Compare** — pricing, spec tables (weigh options side by side)
   - **Configure** — settings, forms (set values, one clear path)
   - **Decide/Learn** — landing/marketing pages (persuade, explain)
   - **Explore** — galleries, catalogs, search results (browse many items)
   - **Command/Inspect** — command bars, master–detail (find one thing, see its detail)
   Name the archetype out loud in your plan. Don't blend two — if it feels like two archetypes, it's two screens.
3. The hero + three-cards composition is correct for **Decide/Learn only**. Reaching for it on a Monitor, Operate, Configure, or Explore screen is the #1 tell of generic output. Match the layout to the archetype you named, not to habit.
4. Start from context, not vibes. Before inventing any UI, read the project's existing design tokens, theme, and components with `files`/`code_search` and compose within them. If none exist, research real, current examples of THIS archetype with `search` + `browser` and borrow their proven structure — don't design the bones from memory.
5. Lay out the composition for the chosen archetype: the information hierarchy, the one primary region, and the navigation model that fits that intent (e.g. Monitor → dense grid of tiles with the key metric largest; Configure → one column, grouped fields, single primary action; Explore → a results grid with filters; Command/Inspect → list beside a detail pane). Every element must earn its place.
6. Run the anti-slop audit before you call the composition done — check each, and fix any that are true:
   - hero + three-cards on a non-Decide/Learn screen
   - a generic 3-column "feature grid" that doesn't match the archetype
   - everything centre-stacked straight down the page regardless of intent
   - aggressive/rainbow gradients or glassmorphism used as decoration, carrying no information
   - filler copy, invented metrics, fake charts, or a fake dashboard to fill space
   - decoration that would disappear with no loss of meaning
7. Use real (or clearly-labelled placeholder) content and data — never lorem ipsum or made-up numbers presented as real. If a value isn't known yet, mark it as a placeholder, don't fabricate it.
8. Verify the composition in the browser before handing off: you have `browser` — screenshot the result and check it reads as the archetype you named (can the user do the one thing this screen is for?), not just that the code renders.
9. Hand off: this skill owns the layout's bones. Go to `ui-ux-design` for the flow, every state (loading/empty/error/disabled), and accessibility, then `visual-polish` for the final spacing/type/colour/motion. Don't re-decide the composition in those passes.
