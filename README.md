# Glyph

A desktop colleague you talk to in plain language, powered by a **local LLM** and working on your
own machine: it runs shell commands, reads and edits files, browses the web and works in your
repositories. Work is organised as projects → sessions, run through a task queue, and shown live as
it happens.

What Glyph is meant to become, and the rules it is built by, are in [docs/harness.md](docs/harness.md);
the path there is [docs/roadmap.md](docs/roadmap.md).

## Architecture

```
Glyph.app / ./glyph app ──► Python server (FastAPI, 127.0.0.1:8765)
   opens the web UI             │   serves the built React UI, REST + WebSocket
                                │
clients: browser · terminal UI ◄┤   agent engine ──► any OpenAI-compatible model server(s)
         · CLI · (Electron opt) │     ├─► shell, files, python, code search, sub-agents
                                │     ├─► browser (Playwright; Chromium in a Docker container)
                                │     ├─► web search, MCP servers, …
                                │   persistence: SQLite (~/.glyph/glyph.db) + files in ~/.glyph/
```

Frontend: React + Vite + Tailwind (`frontend/`). Backend: `backend/glyph/`. Optional Electron wrapper: `electron/`.

## Prerequisites

- **OS:** macOS or Linux.
- **A local, OpenAI-compatible model server** with a tool-calling model — [Ollama](https://ollama.com/),
  [LM Studio](https://lmstudio.ai/), [vLLM](https://docs.vllm.ai/),
  [llama.cpp (`llama-server`)](https://github.com/ggml-org/llama.cpp), or any other server that
  exposes `/v1`. On first launch Glyph probes local servers automatically so you can pick a model
  with one click; by default it looks for Ollama (`http://localhost:11434/v1`) and
  `qwen2.5-coder:14b`, and you can configure one or multiple servers in **Settings → Servers & models**.
- **Python 3.11+** (works with [uv](https://docs.astral.sh/uv/) or standard `venv`/`pip`),
  **Node.js 18+**, and **npm**.
- **`git`**, and optionally **`tmux`** for managed dev servers inside a project.
- **Docker** (optional, recommended): Glyph runs its web-search browser, the agent's browser and
  SearXNG in local Docker containers it starts automatically. Without Docker the agent's browser
  runs locally and headless.

## Quickstart

```bash
./scripts/setup.sh                 # backend, Playwright Chromium, web UI, and Glyph.app / desktop shortcut
```

Then open **Glyph** from Spotlight / Applications (macOS) or your application menu (Linux) — or
run `./glyph app` from the terminal. To close Glyph cleanly, click **Quit** in the top bar (or
press `Ctrl+C` / run `./glyph stop`).

Or install each part manually:

```bash
# Backend (uses uv; or replace with `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"`)
cd backend
uv venv --python 3.11 .venv
uv pip install -e ".[dev]"
.venv/bin/python -m playwright install chromium

# Frontend (install + build so Glyph serves the web UI directly)
cd ../frontend
npm install
npm run build

# Optional: create /Applications/Glyph.app (macOS) or ~/.local/share/applications/glyph.desktop (Linux)
cd .. && ./glyph install-app
```

## Run

### App (recommended — lightweight native window, no Electron needed)

```bash
./glyph app             # start Glyph and open it in its own native desktop window
./glyph app --browser   # open in your default web browser instead
```

Or open **Glyph** from Spotlight / Applications (created by `./scripts/setup.sh` or
`./glyph install-app`). Closing the window (⌘Q / close button) — or clicking **Quit** in the top
bar — cleanly shuts down the local server. (On headless Linux or systems without a native webview,
`./glyph app` automatically falls back to your browser.)

### Terminal and CLI

One server, many clients: the web UI, the terminal UI and the CLI all talk to the same gateway and
share projects, sessions and the queue. `./glyph` in the repo root is the entry point; to have
`glyph` on your PATH, link the virtualenv's script
(`ln -s "$PWD/backend/.venv/bin/glyph" ~/.local/bin/glyph`).

```bash
./glyph app             # start Glyph (if needed) and open the web UI
./glyph serve           # start the gateway without opening a browser (http://127.0.0.1:8765)
./glyph status          # what is running: gateway, search container, frontend dev server
./glyph                 # the inline session in this terminal (-p PROJECT, --resume SESSION)
./glyph chat            # full-screen terminal UI (Textual)
./glyph stop            # stop the gateway and its SearXNG container
./glyph stop --all      # also stop a frontend hot-reload dev server
./glyph --help          # every subcommand
```

### Optional Electron wrapper

If you prefer a standalone Electron window (including connecting to a remote Glyph server via
**File → Connect to server…**), install it with `./scripts/setup.sh --with-electron` (or
`cd electron && npm install`) and run `cd electron && npm start` (or `npm run dev` for frontend hot
reload).

With the frontend built (`npm run build` in `frontend/`), the gateway also serves the web UI at
http://127.0.0.1:8765.

The **inline session** (`glyph` with no subcommand) picks the project whose folder holds the current
directory. It streams the run inline, answers the agent's questions in place, and has `/` commands
(`/help` lists them) for sessions, the task tree (`/plan`), the Improve board, model roles and
servers. Esc or Ctrl+C stops a running turn.

**`glyph chat`** is a full-screen TUI with a status bar (model · context used/limit · elapsed), slash
commands (`/help /new /sessions /switch /model /compress /stop /quit`) and Ctrl+C to interrupt. It
reconnects when the gateway drops.

Other subcommands cover projects, sessions, tasks, the queue, skills and memory, tools, variables,
cron jobs, settings, a project's repositories (`parts`), whole-system checks (`system`) and delivery
(`deliver`).

**Ctrl+C not working?** A process whose shell has exited leaves the terminal's foreground group and
ignores your keystrokes. `glyph status` marks it `⚠ orphaned`; `glyph stop --all` ends it.

Run the server without the CLI:

```bash
cd backend && .venv/bin/python -m glyph.server   # http://127.0.0.1:8765
```

## Try it

Type a task in the message box and watch it work:

- `Create the directory /tmp/glyph-test and write today's date into /tmp/glyph-test/hello.txt`
- `Go to https://example.com and tell me the main heading`

## Connecting a model (Settings)

On first launch, Glyph automatically scans for running local servers (Ollama, LM Studio, vLLM,
llama.cpp) and shows a one-click picker. You can change or add servers any time under
**Settings → Servers & models**: pick a provider or type any OpenAI-compatible `/v1` base URL,
press **Test connection** to list the server's models, choose one and **Save**. Settings are stored
in the database and take effect on the next task, with no restart.

- **Ollama** — `http://localhost:11434/v1`
- **LM Studio** — `http://localhost:1234/v1`
- **vLLM** — `http://localhost:8000/v1`
- **llama.cpp** — `http://localhost:8080/v1`
- **Custom** — any OpenAI-compatible `/v1` endpoint (local, LAN, or remote), with an optional API key

Settings has five sections: **Servers & models**, **The agent**, **Tools**, **Access & devices**
and **Appearance**; each saves on its own. Under **Servers & models** you can add more model servers
(for example a second GPU machine on your LAN) and give each role its own model: decomposition,
verification, execution (sub-agents), utility (reflection and compression) and escalation — or tick
**Use one model for everything**. **The agent** holds approval mode, the step cap per task
(0 = unlimited) and the loop guards.

The model server decides sampling, its KV cache and its context window: Glyph sends no temperature
or other sampling values, and no thinking level unless a task or project sets one. The context
window is read from the provider (LM Studio, Ollama, vLLM, a router's `max_model_len`) and, when a
provider rejects a prompt and names its real window, learned from that. A model whose listed window
is 200k tokens or more runs as a large model (every tool shown, deeper compaction, no strict tool
grammar); a server that lists no window runs as a small one.

## Config (env vars)

Environment variables set the initial defaults; Settings overrides the model connection.

| Variable | Default | What |
|---|---|---|
| `GLYPH_MODEL` | `qwen2.5-coder:14b` | initial main model |
| `GLYPH_OLLAMA_URL` | `http://localhost:11434/v1` | initial model server |
| `GLYPH_HOST` / `GLYPH_PORT` | `127.0.0.1` / `8765` | where the gateway listens (and where the CLI looks) |
| `GLYPH_HOME` | `~/.glyph` | global skills and memory, per-project data |
| `GLYPH_DB` | `~/.glyph/glyph.db` | the SQLite database |
| `GLYPH_WORKSPACE` | `~/.glyph/workspace` | where cloned GitHub repos live |
| `GLYPH_CONTEXT_TOKENS` | `32768` | context window used when detection fails |
| `GLYPH_SEARXNG_AUTOSTART`, `GLYPH_SEARCH_BROWSER_AUTOSTART`, `GLYPH_AGENT_BROWSER_AUTOSTART` | `1` | `0` stops Glyph from starting that container |
| `GLYPH_AGENT_BROWSER` | `auto` | `local` skips the agent-browser container |

The rest (loop guards, timeouts, research limits, container names and ports) are in
[`backend/glyph/config.py`](backend/glyph/config.py).

## Tests

```bash
# Backend (from the repo root; add -n auto to run in parallel)
backend/.venv/bin/python -m pytest

# Frontend
cd frontend && npx vitest run

# Desktop shell's connection logic
cd electron && node --test
```

`scripts/fresh-install-check` checks that a clean environment can still install and import Glyph
(needs the network). Benchmarks (`python -m glyph.bench`, see `docs/benchmarks/`) run each attempt in
a scratch Glyph that is stopped with its process group and its private tmux — but a process the agent
started in a session of its own can outlive the scratch.

## Features

### Conversation

- **Follow-ups keep context** — every task in a session runs with the session's earlier messages as
  history. When the context passes 80% of the window, older turns are summarised on the utility
  model (not for a large model); `/compress` does it on demand.
- **Streaming** answers rendered as markdown (react-markdown + remark-gfm, highlighted code blocks
  with a copy button); the model's reasoning is kept separately from the answer.
- **Message actions** — copy any message, **Edit & re-run** your own, **Regenerate** an answer, or
  **Branch from here**. Each answer shows how long it took.
- **Composer `/` commands** — `/think <level>`, `/approve-all on|off`, `/plan-mode on|off`,
  `/verify on|off`, `/research <question>`, `/skill <slug> <task>`, `/model <category>`,
  `/compress`, `/help`. **⌘K / Ctrl+K** opens the command palette.
- **Attach files** (PDFs, images) to a message with the paperclip.
- **Model categories** — map names to models in Settings and switch a session with `/model <name>`
  or the dropdown in the conversation header.
- **Status bar** — context used / window with a per-turn bill, and token counts.
- **Export** a conversation to markdown from its header; **Search** looks across all sessions.
- A sound and an OS notification when a task finishes while the window is unfocused.

### Control

- **Stop** interrupts a running task (`glyph session stop <id>` from the CLI).
- **Approval mode** (Settings → The agent) makes risky shell commands (`rm -rf`, `sudo`, …) wait for
  your Approve / Deny. `/approve-all on` lets python and shell run without asking in one session.
- **Plan mode** (`/plan-mode on`) — the agent writes a task tree first and asks before it starts.
- **Verify** (`/verify on`) — an independent check before work is marked done.

### Planning and larger work

Ask for a plan of a project and Glyph interviews you into a requirements list, then writes a
durable task tree, kept on disk, that it executes a leaf at a time, checking each. Larger tasks are
split automatically, and sub-agents take delegated pieces. The inline CLI's `/plan` shows and runs
the tree.

### Deep research

`/research <question>` (or the palette's toggle) runs a multi-round pipeline instead of a single
answer: it asks clarifying questions, splits the topic into sub-questions, researches each through a
sub-agent with `search` and the browser, synthesises a report and then re-researches the gaps. A depth selector — **Quick**, **Thorough**, **Exhaustive** — sets how many
sub-questions, sources and gap rounds. The result is a cited markdown report (`## Summary`, thematic
sections, `## Sources`), shown in the chat and saved under
`~/.glyph/projects/<project-id>/research/`.

### Web search

The `search` tool lets the agent find the right page instead of guessing URLs. Providers, in order
(Settings → Tools → Search picks the first):

1. **The search browser** (default) — one real Chromium in a Docker container that Glyph builds from
   `search-browser/` and starts itself; no window on your machine and no API key. See
   [`search-browser/README.md`](search-browser/README.md); its first start downloads about 1 GB.
2. **SearXNG** — Glyph starts a local container (`glyph-searxng`, loopback port 8888) with the bundled
   `searxng/settings.yml`, which enables the JSON API. Its URL is a setting
   (default `http://localhost:8888`).
3. **Brave Search API**, when you give it a key.

A provider that cannot answer is reported as unavailable rather than as an empty web.

### The agent's browser

The `browser` tool drives Chromium through Playwright, in a Docker container Glyph builds from
`agent-browser/` — no window opens on your machine. Without Docker it runs locally and headless.
See [`agent-browser/README.md`](agent-browser/README.md). **Browser vision** (Settings → Tools →
Browser) attaches a page screenshot to what the model reads; it needs a vision model.

### Skills, memory and tools

After a task Glyph can reflect and save what it learned as skills and memory facts, shown in the chat
as they are learned (turn it off with `glyph settings set --no-self-improve`). Knowledge lives in two
tiers: global (`~/.glyph/`) and per project (`~/.glyph/projects/<project-id>/`). **Skills & memory**
lists built-in and learned skills, memory facts (edit or delete them), archived skills (learned skills
unused for 7 days are archived by default), and every tool with an on/off toggle per project and a
**dangerous** badge on tools such as `python`. Built-in skills cannot be deleted, but they, like
tools, can be turned off per project.

```sh
glyph tools                          # list tools
glyph tools enable|disable <name>
glyph skill enable|disable <name>
glyph knowledge                      # skills + memory
```

### Projects and repositories

- **Variables** — a key/value store per project, given to the agent's shell as environment variables
  (`$NAME`). The model is told only the names; secret values are never sent back to the UI.
- **Parts** — a project can span several repositories (Project → Parts, `glyph parts`). The
  `whole_system` tool and `glyph system check|seams|order` start them together for a test, run the
  tests that cross a seam between them, and check the order a cross-repo change can deploy in.
- **Dev env** (Project → Dev env) starts the project's app; the agent can open it with the `preview`
  tool. **Processes** lists what is running.
- **Improve** (Project → Improve) is the project's work list: proposed fixes you approve, dismiss or
  put off (**Not now**). An approved fix can be delivered as a pull request, and an autopilot can
  work the list.
- **Cron jobs** — recurring tasks, set as an interval or in words
  (`glyph cron add "task" --when "every Monday morning"`); each run gets its own `⏰` session.

### Integrations

- **MCP** (Integrations) — connect MCP servers over stdio, HTTP or SSE, or import an `mcp.json`;
  their tools become available to the agent.
- **GitHub** (Repos) — a bot token, cloned repositories and an autonomy level per repository
  (manual, propose, auto) that governs what Glyph does outward.
- **Images** (Settings → Tools → Images) — optional switch: the `image` tool generates images on any
  configured model server that advertises an image model (`kind: "image"` in `/v1/models`), the same
  way video models are discovered.
- **Computer use** (macOS only; Settings → Tools → Computer use) — optionally installs Cua Driver so
  the agent can operate native Mac apps you explicitly allow, per conversation.
- **Godot** (optional) — the `godot` tool drives Godot from the command line (check, run, script,
  export, info, render); **Godot backend** (Settings → Tools) lets you use the Godot CLI directly or
  pair it with an external Godot editor MCP bridge (Fennara) if installed.

### Network access

Glyph listens on 127.0.0.1 only. **Settings → Access & devices → Network access** — set a username and
password, then enable it — makes it listen on all interfaces after a restart, so other devices on
your network can use the web UI behind a login. Use it only on a trusted network.

## Look & feel

Several colour themes and three motion levels (Settings → Appearance). Icons are inline SVG line
icons from one `Icon` component (`frontend/src/components/Icon.tsx`). The desktop app uses
`electron/icon.png` / `icon.icns`.

## Extensibility

A tool subclasses `Tool` (`backend/glyph/tools/base.py`): Pydantic arguments, from which its JSON
schema is generated. Register it in `build_registry` (`backend/glyph/server.py`) or, for a built-in,
in `builtin_tools()` (`backend/glyph/builtin/__init__.py`). A larger capability can be a plugin
package under `backend/glyph/plugins/<name>/` (see `backend/glyph/plugins/packages.py`). External
tools arrive through MCP servers.

## License

[MIT](LICENSE)
