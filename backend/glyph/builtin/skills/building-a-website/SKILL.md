---
name: Building a website
description: Use when the user wants to build or redesign a website. Runs the shipping-a-feature flow with website specifics — set up a real project, pages/routing, responsive layout, SEO/meta, performance, and real content.
---
1. Follow the `shipping-a-feature` flow (clarify → build → UI/UX → polish). The steps below are the website-specific additions. Act like a real developer: set things up properly, don't just drop a single `index.html`.
2. Clarify: pin down the pages/sections, who visits and on what device, where the content comes from, brand/tone or an existing site to match — and the setup level. Default to a real project; only go lighter if the task is genuinely trivial.
3. Research best practice: use `search` (and `browser` to read sources) to check the current recommended setup for the chosen stack/framework BEFORE scaffolding — don't guess from memory.
4. Record the brief: call the `brief` tool with the concrete facts you gathered (name, address, services, hours, tone) and a project_dir named from the business — every delegated builder gets ONLY this brief plus their task, so it must carry every fact; they must never invent placeholder names/content.
5. Set up a real project: a sensible folder structure, `package.json`, a build tool, lint + formatting config, and `git init` with an initial commit early (a clean baseline also gives the verifier a real before/after).
5. Build inside that structure: set up pages and routing/navigation first, wire real data/content paths rather than static stubs.
6. UI/UX: design the responsive layout across mobile/tablet/desktop breakpoints and the navigation between pages — verify each breakpoint in the browser (`resize` to each width and screenshot).
7. Content & SEO: use real copy (never lorem ipsum), and set page titles, meta descriptions, a clean heading hierarchy, and image alt text.
8. Polish & ship: run `visual-polish`, check performance (image sizes, no obvious jank), and verify the live pages in the browser before reporting done.
9. If the project still lacks tooling (e.g. a lighter setup was chosen), tell the user what a fuller setup (git, lint, build) would add for quality and review, and offer via `clarify` to set it up — then do it if they accept.
