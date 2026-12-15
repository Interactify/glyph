# From today's Glyph to the target

The target is [harness.md](harness.md). This is the path. Written 2026-09-23.

## How we travel

- **No rewrite.** The value in Glyph is the judgement inside its rules — on 2026-09-22 alone we fixed
  about fifteen real defects in them. That knowledge does not survive a rewrite. The kernel is
  extracted where it stands.
- **Every phase is measurable and reversible.** Each ends with a number that moved and a benchmark run.
- **The benchmarks are the regression test for the whole product.** After every phase, each benchmark
  prompt is run on every model we use and scored against its rubric — today the multi-repo
  pipeline split ([benchmarks/multi-repo-split.md](benchmarks/multi-repo-split.md)),
  and a second on a project of a different shape. A phase that makes an answer worse is not
  finished, however clean its code.
- **Build what a real task needs.** Phase 3 proves the harness on a real multi-repository change; what
  it exposes shapes phase 4. Plugins designed against a real job are the right plugins.
- **Real projects are the proving ground, never the target.** Every phase builds a general mechanism
  that works for any project, with one repository or many, in any language — nothing is named after
  one project, and nothing may assume it.
- **Two benchmarks, not one.** A single benchmark invites tuning Glyph to one system. Before phase 3
  closes, a second benchmark is written on a different kind of project (a single-repository app or a
  game, in another language), with the same form: a question without hints, a rubric verified by hand.
  Every phase must hold on both.

## Where we stand

| Target | Today |
|---|---|
| Kernel of ~1k lines | `engine.py` + `loop.py` = 8,633 lines, control flow and capabilities interleaved |
| Context manifest | built (phase 1): every prompt is named contributors, each turn's bill is on the record (`turn_metric.bill`) and behind the context meter. Before phase 1, measured 2026-09-24: ≈13,200 tokens before the first message (46 tool schemas ≈10,670 + persona ≈2,550). After (measured at 8cdde3de): a plain chat costs ≈2,306 (persona 585 + `no_workdir` 90 + 6 schemas 1,630); with `remember` in the core (phase-1 final review) ≈2,438 (7 schemas 1,762), held 60 under 2,500 by `tests/backend/test_prompt_budget.py`. Benchmark (GLM-5.3 Flash, 2026-09-24): ≈7/10, no regression vs phase 0 (≈6) — DeepSeek not yet run |
| Four tools, the rest on demand | built (phases 1 and 4): every run but the two that read and judge — the verifier and the second opinion, which have cores of their own — is shown the same kernel of four — `files` (read, edit), `shell` (run), `find_tool` (find a tool), `clarify` (ask; a question in plain text ends the task) — plus what its evidence says it needs and every tool its own text cites (backticks or `name(`); everything else is one `find_tool` away. `delegate` and `plan_project` left the core for one `find_tool` away (each ranked first for its natural queries; a session with a task tree still sees `plan_project`; plan mode and a plan-task run without a tree no longer do — they write the tree with `task_*`), and `remember` became the `memory` plugin, shown when the person's own message gives a rule. Schemas in a plain chat: 46 ≈10,670 tokens → 6 ≈1,630 (2026-09-24) → 7 ≈1,762 with `remember` → 4 ≈1,148 (2026-09-25; a plain chat ≈1,812 with no repository, ≈1,817 with one, ≈1,824 with two; with no plugin declared ≈1,824). Whether the small model still finds what it needs is the benchmark's call |
| Registered behaviours | built (phase 2): 30 catalogued behaviours, each named, priced and tagged in the transcript when it speaks — 23 in the loop, 7 said by the engine between runs as the next run's task (scope, engine-language, user-test coverage, plan, components, plan-review problems, a plan leaf's retry verdict). 2 live on a hook object (`read_loop`, `quiet_stretch`); the other 21 loop behaviours are attributed to their hook but still said from inside the loop, where they read its locals, each through the one bundle gate; the 7 engine ones are said from the engine's tail and plan executor, not yet from the `before_run` hook. One listing (the context bill) shows every one, its cost and whether the server's bundle carries it |
| Plugins, "off" means absent | declared (phase 4): every capability (godot, engine_gateway, code, skills, github, images, browser, release_gap, business_picture, whole_system, memory) says its own evidence, tools, words and price (`glyph/plugins/`); the engine composes a run from `plugins.declared()`, and every plugin's price is listed (`GET /api/plugins`, beside the context bill). Godot/Fennara and images are plugin PACKAGES (`glyph/plugins/godot/`, `glyph/plugins/images/`: their code, routes, settings, lifespan work and skills); GitHub and the browser still live where they always did. The activation override is the existing per-project disabled-tool/skill toggles, not a new switch |
| The record as the one source | exists (`tool_events`, `messages`); several guards still re-derive |
| Ring 1 | strong: task tree, requirements ledger, executor, verification, git flow |
| Ring 2 | understanding proven (the benchmark); building and testing across repos unproven |
| Ring 3 | absent; web search unreliable |
| The one work list (Improve) | exists and works (121 fixes delivered); findings carry no evidence, rejections return in other words, a large finding cannot become a plan, eight buttons send canned instructions, and no rule says what is worth proposing |
| Trust in Glyph's own reports | two defects found by the benchmark (below) |

---

## Phase 0 — Trust

**Why first:** a colleague who misreports is one you stop reading. The benchmark found two defects in
Glyph's own reporting, on both models.

1. The end-of-run git note says "this run left: 3 uncommitted" for files changed three days earlier,
   by nobody in the run. It must compare against the state when the run started.
2. A run that delivered its full answer is marked `error`. Find why and fix it.

Also: merge the two branches waiting (removal of the offer mechanism, this document).

**Done when:** the benchmark prompt, rerun, ends with no false note and status `done`.

## Phase 1 — Light

**Why:** it is what Glyph was meant to be, it is cheap, and it improves every later run.

1. **The context manifest.** Every contributor to a prompt named and costed; the bill for a turn
   written to the record and readable in the UI.
2. **Tools on demand.** Four always-present tools plus *find a tool*; everything else fetched with a
   narrow schema. Turn on what already exists (dynamic toolsets) and measure before designing more.
3. **The persona on a budget.** A core of a few hundred tokens. Situational guidance — how to plan, how
   to verify, how to work in a Godot project — moves to the behaviour or plugin that needs it, and is
   injected only in the turn it applies to. The planning phases already work this way.

**Done when:** tokens before the first message fall from ~8,400 to ~2,500 or less, and the benchmark
scores no worse on either model.

## Phase 2 — Behaviours become units

**Why:** the rules are Glyph's value, and today they are invisible and inseparable.

1. The five hooks in the loop.
2. The registry and its contract (name, purpose, cost, `avoid_when`, `required`, a test).
3. Move the guards and injections onto it one at a time, each attributed in the transcript so the
   person and the model can see what spoke.
4. Two bundles: small model, large model.

**Done when:** every injection in a run carries its name; one listing shows every behaviour, its cost
and its state; the small and large bundles both pass the benchmark.

**Next for bundles to absorb:** model-tier scaffolding that is still decided outside the bundles, by
`large_model_mode` read directly — the engine's auto-decompose sweep, session compression, strict
(grammar-constrained) tool calling, and the `plan_phases` instruction variants. Each is a guard that
compensates for a weak model (law 9), so each belongs in a bundle; today none can be listed or priced.

## Phase 3 — Ring 2, proven on a real change

**Why:** building across repositories is the unproven part of what the person values most.

What is built is general; the first job it does is a real one. The general mechanisms:

1. **A second opinion on any plan.** A different model reviews it; every citation is checked against
   the code before building starts.
2. **Any multi-repository project runs as a whole.** Its parts are started together from their own
   start instructions, and a part that cannot run in a test — a licensed program, hardware, a paid API
   — gets a stand-in declared by the project, not invented by Glyph.
3. **Ordered cross-repository change,** each intermediate state deployable.
4. **A test that crosses the seam it changed.**

The first job: a real cross-repository pipeline split — three repositories, a worker node that needs
a stand-in for external tooling, a real improvement to a real product.

5. **The gap list:** everything Glyph could not do on its own, written down in general terms.

**Done when:** the split is merged, the cross-repository test is green, the gap list exists — and
nothing added in this phase hardcodes any specific project or external tool outside the job itself.

**Status (2026-09-25, `feat/whole-system`):** items 2–5 are built as general mechanisms, proven on
throwaway multi-repository fixtures, and name no project:
- *Runs as a whole* — `backend/glyph/whole/run.py` starts every part for a test from its own start
  instructions (`resolve_project_plan(for_test=True)`), in process groups of Glyph's own, reaped on
  every exit path, never the person's Dev environment; a stand-in is one more key in the part's own
  `.glyph/dev-env.yaml` (`stand_in:`), and Glyph never supplies one. When a part will not start,
  `whole/ask.py` asks once and remembers only "leave it out".
- *A test that crosses the seam* — `whole/seams.py`: tests declared in `.glyph/seams/*.yaml` count
  only when they fail with their producer stopped; a changed seam no test crosses is named, with
  where to write one.
- *Ordered change* — `whole/order.py`: steps from the seams the change adds, keeps and removes, and
  every intermediate state materialised with `git archive` and run; `deployable` / `not_deployable`
  / `not_measured`, never a pass on an empty run.
- *The gap list* — `knowledge/gaps.py`, fixed sentences written by code; shown read-only in the
  project's Overview, `glyph gaps`, and the `whole_system` tool (`check` / `seams` / `order` /
  `gaps`, on request for 2+ repositories), with `glyph system check|seams|order`.
- *Carried with the code* — Glyph's own ignore rule (`backend/glyph/glyph_ignore.py`) keeps
  `.glyph/*` out of git EXCEPT `dev-env.yaml`, `seams/` and `journeys/`; a rule in the person's own
  files that ignores them is never edited — the exact line to change is named, in the result and on
  the gap list.
- *Asked, not assumed* — a test run starts services in the person's own checkouts only with their
  yes, asked once per project and remembered with its source; without it, "not measured" and a gap.
  Every process group a test run starts is recorded under GLYPH_HOME and reaped at the next boot.

Out of this run by the person's decision: the render/encode job itself. Still open: cross-repository
sub-project 2's train (one train at a time, promotion, `part` on `task_write`) and its gate — the
`find_impact` recall/precision measurement on a real contract change, which needs real repositories.

## Phase 4 — Capabilities become plugins

**Why:** "off means absent" is how a small model stays small, and it is the only way to see what
each capability costs.

1. The plugin contract, shaped by what phase 3 needed.
2. Extract one capability at a time, most expensive and most specialised first: Godot/Fennara, then
   images, browser, GitHub.
3. Activation by evidence; the visible switch is an override.

**Status:** part 1 done — the contract (`glyph/plugins/contract.py`), all nine declared
(`glyph/plugins/builtin.py`), and the engine composes a run from them instead of nine inline rules
(same behaviour, pinned by `tests/backend/test_plugins.py` driving the real engine). Every plugin is
priced — `GET /api/plugins` lists each one active or not, what it costs per turn while active, and
why not when it is off (each declaration's own named evidence — `needs`, in `contract.py` — decides
both, so the two cannot disagree; two probe cases proved they had) — shown beside the context bill.
The honest law-8 test (every declaration removed, the run given EVERY kind of evidence at once)
caught a real leak: the kernel's own working-directory note cited `code_search` in plain text, so a
"plugins off" run still paid for that schema. Moved into the `code` plugin's own words; the honest
test is what a citation leak from the kernel side would have to survive now. Not yet done: item 2,
extracting each capability's own code into its own plugin package (it still lives where it always
did — this phase only moved WHEN it activates, WHAT it exposes and WHAT it costs); the activation
override is the existing per-project disabled-tool/skill toggles, not a new switch.

Part 2: item 2 is done for Godot/Fennara and images. A plugin package is `glyph/plugins/<name>/` — its declaration, its code,
and optionally `routes.py`, `settings.py`, `lifecycle.py` and `skills/`, which the server finds
through `glyph.plugins.packages.discover()`; tool registration keeps its explicit order. Nothing
moved changed behaviour: the registry order, every route, the settings defaults and the built-in
skills are pinned (`tests/backend/plugin_pins/`), and every kernel import of a package is a listed
seam. GitHub follows the same recipe (the plan's last section, with its inventory); the
browser waits on the browser-container plan's rewrite of `tools/browser.py`. What of Godot stays in
the kernel on purpose — the loop, the engine and the dev environment call it inline, and moving it
means hooks, not a move: the shell-intent guards (`agent/engine_detect.py`, `agent/plan_guard.py`),
`plan_phases.GODOT_FENNARA_VERIFICATION`, `project_dirs.godot_project_dirs` and
`devenv.runner.godot_editor_running`. And the kernel is four tools: `delegate` and `plan_project`
are one `find_tool` away, `remember` is the `memory` plugin (activated by the person's own
rule-giving words, English or Danish, and never given to a sub-agent).

**Done when:** with every plugin off, Glyph is a chat with four tools — asserted by a test in tokens
— and each plugin shows its price. Asserted by
`tests/backend/test_plugins.py::test_with_no_plugin_declared_glyph_is_a_chat_with_four_tools`
(four schemas ≤ 1,200 tokens, the whole first prompt ≤ 1,840; measured 1,824 — an upper bound, since
with no declaration the tools a plugin keeps absent come back into find_tool's listing).

## Phase 5 — Ring 3, the business

**Why so late:** an idea that cannot be built is only a longer list of things that will not happen.

1. **Search that works.** The engines block SearXNG's fingerprint; fix that before anything depends on
   the web.
2. **The derived picture:** website ↔ product ↔ record ↔ web, recomputed when its sources change.
3. **The release gap:** for a project with a website, what was built since the website last changed
   and what it does not mention — drafted as a pull request to wherever the website lives.
   *Not covered yet:* a monorepo with the website in a sub-folder of a project that has 0–1 parts.
   The release gap needs the website to be a part of its own (parts that are folders of one
   repository work); a single-part project gets no `release_gap` at all.
4. **Questions at the point of use,** remembered with their source.
5. **Reflection on a rhythm the person sets in words,** producing sourced ideas.

**Status:** built, not yet measured on a real model. Item 1 merged in `98ff18d1` (one search layer:
the search browser, SearXNG, Brave; a provider that cannot answer is said to be unavailable, never
an empty web). Item 3 was built in phase 5 part 1 (`tools/release_gap.py`). Item 2 is the business
picture (`glyph/business/picture.py`, the record in `knowledge/business_picture.py`): five legs —
what the website promises (its headings, each at `part/rel:line`), what the product can do (README
headings), what shipped (merged PRs or commits, 90 days), what the person said (remembered answers
and requirement quotes), what the web says (three code-derived queries, weekly) — each recomputed
only when its own fingerprint (commit shas, the answers' bytes, the ISO week) changes, and a claim
with no source cannot be constructed. A claim IS its quote: its text is the source's own words, a
whole line or sentence of at least 20 characters, never a sentence a model wrote. One bounded
reading pass (`business/extract.py`, thinking off) may select more excerpts; code keeps one only
when it is a whole line or sentence of the source it names and its side fits that source, and counts
the rest. It works on one repository as on four: a strong site is both
the website and the product. It is read by the on-request `business_picture` tool and shown
read-only in the Overview. Item 4: a business question (four fixed keys) is asked only with what it
decides; in a run nobody watches it is recorded for the person instead of guessed, answered in the
Overview or the conversation, remembered with where, and asked again quoting any evidence that
contradicts it. Item 5: a rhythm is set in the person's words (`knowledge/rhythm.py`, English and
Danish, parsed in code; an assumed time is said out loud, a frequency is never guessed; local time
across daylight saving), and an `ideas` rhythm runs an unattended, read-only run that files two or
three ideas through `file_ideas`, which keeps a source only when code finds its quote of at least 20
characters (a picture claim, a URL this run's own search returned, or a file line), and drops an idea
whose names or numbers none of its quotes holds. The run has no browser. The rhythm parser accepts
only what it fully understands and asks back an exception, a negation, a skip or a relative day.
Ideas wait for the person's Build. **Accepted risk:** a rhythm row stores `interval_seconds = 0`, so
a build older than this phase opening the same database (a revert, an older worktree's server on the
same `~/.glyph`) would fire every rhythm on each 5-second poll; the upgrade itself changes no
existing row.
**Measured:** everything above with fake models and fake search providers (the suites). **Not
measured:** the done-when below — no real model has run the picture's reading pass, the web leg or
an ideas rhythm on a multi-repo project or on the second benchmark yet, so whether an idea the person had not
thought of comes out is open.

**Done when:** without the person writing or editing anything, Glyph produces the release gap and one
idea with sources the person had not thought of — first on a multi-repo project, then on a project with a
different shape, with no change to Glyph in between.

## Phase 6 — The colleague works on its own

**Why last:** autonomy multiplies whatever it rests on. On trust (phase 0), building across
repositories (phase 3) and knowing what is worth doing (phase 5), it multiplies value; without them,
it multiplies noise.

1. **A finding carries its evidence:** where, what proves it, what it serves, how large, which
   repositories — and a second model checks it before it reaches the list.
2. **A rejection is remembered with its reason, by meaning,** so the same idea does not come back
   reworded.
3. **Size decides the path:** a small approved finding goes fix → pull request → verification →
   merge; a large one becomes a task tree for the executor.
4. **The Improve tab becomes decisions only:** approve, reject, not now. The eight buttons that send a
   canned instruction go; review and research run on the rhythm the person sets in words.
5. **What is worth proposing** comes from the derived business picture (phase 5), replacing the value
   floor retired on 2026-09-23.
6. **The person's attention is budgeted:** a cap on items awaiting a decision, ranked by what they
   serve, and a digest of the night.

**Until then:** the existing autopilot may keep running, limited to defects with evidence (for example
defects uncovered while planning a multi-repo change).

**Done when:** a night's work on a project produces a short, ranked list the person reads in a few
minutes, where every item has evidence and a reason, nothing rejected returns, and at least one
approved item has been carried to a merged pull request without further help — across projects of
different shapes.

---

## Order and overlap

```
Phase 0 ──► Phase 1 ──► Phase 2 ──► Phase 4 ──► Phase 5 ──► Phase 6
                  └──────► Phase 3 ──────┘
```

Phase 3 can start once phase 1 lands; it does not need phase 2. Phase 4 waits for phase 3, because
the contract should be shaped by a real cross-repository job. Phase 5 waits for phases 3 and 4.
Phase 6 waits for all of them — autonomy is the last thing to add, because it multiplies everything
beneath it.

## What we will not do on the way

No new panel. No stored copy of anything that can be regenerated. Nothing the person has to keep up
to date. No switch as the only way to a capability. No interjection the person did not ask for.
