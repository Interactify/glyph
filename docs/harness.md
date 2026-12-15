# Glyph, built from scratch today

The target. Not a description of the code as it is — a description of what it would be if we started
over with everything we have learned, so every change can be measured against it. Where the code
disagrees, the code is what is wrong; it is not automatically what must change today. The path from
here to there is in [roadmap.md](roadmap.md). The measurement we use along the way is in
[benchmarks/multi-repo-split.md](benchmarks/multi-repo-split.md).

---

## What Glyph is for

**A colleague who helps run a software business.** It works long and with purpose on a plan it keeps
on disk. It delivers through git the way a good engineer does — an issue, a branch, a pull request,
verification, a merge. It understands a system made of several repositories as one system: which
endpoint a render node calls, which change in one repository makes another work better. And around
the code it understands the business the code serves: what the product promises, who it is for,
what the website says, what is built but never told, and what the audience would pay for next.

It must run on small local models without drowning them. That constraint shapes everything below.

**It is built for any project, and proven on real ones.** Multi-repository production systems — an API, a
worker node, a relay and a web app — are where it is tested first and hardest, never what it is
designed for. Nothing in Glyph is named after a project or assumes one: every mechanism is described
in terms any codebase has — parts, seams, states, a website if there is one — and must work on a
project Glyph has never seen, with one repository or many, in any language.

---

## The laws

Twelve rules. Each one is here because breaking it has cost us real time.

1. **Context is a budget with a manifest.** Every turn's prompt is built from named contributors, each
   declaring what it costs. The bill for any turn can be read. When the budget runs short, things are
   dropped in a declared order — never by a heuristic that guesses. *(Measured 2026-09-23: 8,400
   tokens spent before the person's first word, on windows that load at ~38,000. Nobody could see it
   without a script.)*
2. **The record is the one place to ask what happened.** Every run writes an append-only account:
   turns, calls, diffs, verdicts, images. Guards, reports, memory and the UI all read it. Nothing
   re-derives what the record already says. *(Most defects we have fixed were re-derivation: a counter
   measuring something other than it claimed; a guard recognising work by tool name.)*
3. **Nothing the person maintains.** Glyph derives what can be derived from what exists — code, the
   website, merged pull requests, the web with sources — and asks for what cannot, once, at the moment
   the answer matters. Answers are remembered with their date and source. *(The atlas, the capability
   map and recorded journeys all assumed someone would keep them up. Nobody did.)*
4. **Decisions are controls; instructions are words.** Approve, stop, deliver, merge get a control.
   Everything else is said in the conversation. The harness does not interject; proactive work is
   work the person asked for, on a rhythm they set in words.
5. **A claim needs evidence.** Every "it is done" points at something — a command that exited 0, a
   file that exists, an image compared to a reference. The machine check decides; a model's judgement
   is the fallback and is labelled as one. A summary is built from the record, never asked of a model
   invited to remember.
6. **Three layers of state, never four.** The **code** is the truth. The **intent** — what was asked,
   what was decided, why — is what code can never say. The **work** is the plan and the record.
   Anything that can be regenerated is regenerated when needed, not stored.
7. **Everything is bounded, and no wait lies.** Every call has a deadline, every process is reaped as a
   group, every wait is named after what it waits for. Work is written at boundaries; a crash costs at
   most the task that was running.
8. **Everything that is not the kernel is a plugin, and "off" means absent.** No schema, no prompt
   text, no hook, no view, no process. With every plugin off, Glyph is a chat with four tools — and
   that is a test.
9. **Guards compensate for a weak model, so they scale with the model.** A small model gets narrow
   toolsets, constrained grammar and more guards; a large one gets fewer. Model tier is an input to
   composition.
10. **What matters gets a second opinion.** A plan is reviewed by a different model than the one that
    wrote it, and every citation in it is checked against the code. *(Two models planned the same
    multi-repo change: each found things the other missed, and one made a plausible false claim.)*
11. **Nothing is shipped that nothing can reach.** A capability exists when a person can get to it by
    asking. A test that proves a thing works also proves something calls it.
12. **Autonomous work must earn its place.** A change Glyph proposes on its own points at a reason —
    a defect with evidence, something the person asked for, something the website promises, a measured
    cost. The measure of an autonomous colleague is value per minute of the person's attention, not the
    number of pull requests.

---

## The shape

```
┌────────────────────────────────────────────────────────────────────────┐
│ Capabilities — plugins, active only when evidence says they apply       │
│   browser · Godot/Fennara · images · MCP · search · GitHub               │
├────────────────────────────────────────────────────────────────────────┤
│ Ring 3  The business   derived picture · questions · sourced ideas      │
│ Ring 2  The system     parts · seams · whole-system run · cross-repo    │
│ Ring 1  The work       task tree · executor · verification · git flow   │
├────────────────────────────────────────────────────────────────────────┤
│ Kernel                 loop · tools · record · context manifest · hooks │
└────────────────────────────────────────────────────────────────────────┘
```

### The kernel

Small enough to read in a morning, and then it stops changing.

- **The loop.** Messages in, model, tool calls, results, repeat. Nothing else.
- **The tool protocol.** Four tools are always present: read, edit, run, and *find a tool*. Everything
  else is fetched when needed, with the narrowest schema that expresses the call. Small models get
  grammar-constrained output so a malformed call cannot happen.
- **The record.** Append-only, per run.
- **The context manifest.** Every contributor to a prompt is named, costed and ordered for dropping.
- **Hooks.** Five fixed points where behaviour attaches: before a run, before a turn, after a tool
  result, before a final answer, after a run. The kernel calls them; it knows nothing about what hangs
  there.

### Behaviours and plugins

One contract for everything that is not the kernel:

| Field | Meaning |
|---|---|
| `name`, `purpose` | what it is and why it exists |
| `active_when` | the evidence that makes it exist — never only a switch |
| `cost` | tokens per turn while active |
| `tools`, `prompt`, `hooks`, `views` | everything it contributes, living and dying together |
| `avoid_when` | when *not* to have it — written by whoever adds it |
| `required` | safety that cannot be composed away |
| a test | that it works, that something reaches it, and that it can be off |

Activation is evidence. Fennara exists when the project is a Godot project *and* its server answers.
Image generation exists when the environment is installed *and* the person turned it on. GitHub
exists when a credential exists. A switch the person sees is an override, never the only way in.

Every plugin shows its price. "Fennara: ~600 tokens per turn while active" is the number that decides
whether it belongs in a run on a small model.

Bundles name the plugins and guards for a class of model: small, large. One product, composed
differently.

MCP is the external version of the same contract; the internal API looks like it, so there is one
mental model whether a capability lives in this repository or across a socket.

Computer use (`glyph/plugins/computer`) is a plugin like the others, with its guards in code. It
sees and operates a native app on the person's own Mac through Cua Driver, in the background, and
exists when the driver is installed *and* the message or the project points at a native Mac app. It
operates only the apps the person allows on a per-conversation card, and refuses the rest by bundle
id: System Settings, terminals, Keychain Access, browsers, Glyph, the driver itself. It is not a
general desktop agent. It never runs unattended, in a sub-agent or in any session kind but a plain
conversation. It never reaches the driver through the MCP gateway, never uses the foreground, and
never installs anything but the pinned, checksummed driver, from the Settings button. Stop halts the
call in flight.

### Ring 1 — the work

What already works best, kept and made lighter.

- **The task tree is the one planner.** Durable, recursive, resumable across restarts.
- **Requirements trace to tasks.** Code refuses a plan that leaves something the person asked for
  without a task, a phase that is a single task, or a quality goal without a reference.
- **The executor** walks the tree, a leaf at a time, and stops at phase boundaries when the person
  asked it to.
- **Verification** is a machine check first and a model judgement second.
- **The git flow**: issue → branch → pull request → verification → merge, with an autonomy level per
  repository.

### Ring 2 — the system

Several repositories understood and changed as one.

- **Parts.** A project is its repositories.
- **Seams, derived on demand.** Which endpoint is called by whom, which event is emitted where and who
  listens, which states exist and who reads them — found by reading the code when a change is planned,
  never stored as a map that goes stale.
- **The whole system runs.** Every part can be started together, and a part that needs something
  unavailable in a test (After Effects, a licence, hardware) has a fixture mode that stands in for it.
- **Cross-repository change.** One intent, ordered pull requests: what others depend on lands first,
  every intermediate state deployable.
- **Cross-repository tests.** A change is proven by a test that crosses the seam it changed.

### Ring 3 — the business

Understanding that nobody has to maintain.

- **A derived picture.** What the website promises (the website repository), what the product can do
  (the code and the record of merged pull requests), who the audience is and what they use around the
  product (the web, with sources). Recomputed when its sources change; never edited by hand.
- **Questions at the point of use.** What cannot be found — who the most important customers are, what
  they pay for, what the priorities are — is asked once, when it decides something, and remembered
  with its source. Asked again only when evidence contradicts the answer.
- **Proactive work the person asked for.** A reflection on a rhythm set in words ("think about the
  product every Friday") produces a short note: two or three ideas, each with who it is for, which
  repositories it touches, and how we would know it worked. At a release: *what was built since the
  website last changed, and which of it does the website not mention?*
- **Only sourced claims.** Nothing about customers, competitors, prices or results that cannot be
  pointed to. Ideas may be bold; facts must be checkable.

### Working on its own — the one work list

The colleague does not only work when asked. On a rhythm the person sets in words ("go through
this project every night, the payment flow first") it reviews the project and its features and writes
down what it finds.

- **One list: Improve**, mirrored as GitHub issues so the list lives where the work lands.
- **A finding enters only with its evidence:** where (file and line), what proves it (a failing check
  or an observed behaviour), what it serves (a defect, a requirement, a promise on the website, a
  measured cost), and how large it is and which repositories it touches — and only after a second
  model has checked it.
- **The person's decisions are the controls:** approve, reject, not now. A rejection is remembered
  with its reason and by its meaning, not its wording, so the same idea does not return in other words.
- **Size decides the path.** An approved small finding becomes a fix, a pull request, verification
  and a merge, at the autonomy level set for that repository. An approved large one becomes a task tree
  run by the same executor as any other plan.
- **The person's attention is budgeted.** A cap on items awaiting a decision, ranked by what they
  serve; a digest of the night, not a stream of notifications. What the cap turns away from Glyph's
  own runs is refused; what it turns away in a conversation with the person is filed set aside
  (deferred), so a "file them all" never loses a finding to the budget.
- **No button sends a canned instruction.** Review, research and audit happen on the rhythm, or when
  asked for in words.

Three lists, three roles: **Improve is what** (approved by the person), **the task tree is how** (for
anything larger than one pull request), **GitHub issues are the mirror** (where the work is visible).

---

## What Glyph deliberately does not have

- A second copy of the code.
- An inference layer that guesses structure the code already states.
- Anything a person must keep up to date.
- A feature behind a switch nobody finds.
- A panel per capability.
- An interjection the person did not ask for.
- A finding without evidence, or one the person already rejected in other words.
- Anything that "helps" by adding to every prompt.

---

## How to tell whether a change belongs

1. **What does it add to the prompt, every turn?** Anything at all needs a manifest entry and a reason.
2. **Who keeps it true?** If the answer is a person, redesign it.
3. **Is it a second copy of something?** Regenerate instead.
4. **Can a machine check what it produces?** If not, say so where it is used.
5. **Can anything reach it?** If only a test calls it, it is not done.
6. **If it were absent, what exactly would be worse?** If that needs a paragraph, it is not ready.
7. **Would it work on a project Glyph has never seen?** If it names a project, a framework or a
   language it cannot do without, it is a plugin at best — and it is not ready as part of the product.
