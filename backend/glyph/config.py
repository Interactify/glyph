"""Single source of runtime config. Everything overridable via env."""
import os

MODEL = os.environ.get("GLYPH_MODEL", "qwen2.5-coder:14b")
# Model-tiering: when set, delegated sub-agents (execution) run on this model while the main
# orchestrator keeps its (possibly stronger, planning) model. Empty = use the same model.
EXECUTION_MODEL = os.environ.get("GLYPH_EXECUTION_MODEL", "")
OLLAMA_BASE_URL = os.environ.get("GLYPH_OLLAMA_URL", "http://localhost:11434/v1")
MAX_STEPS = int(os.environ.get("GLYPH_MAX_STEPS", "25"))
CONTEXT_TOKENS = int(os.environ.get("GLYPH_CONTEXT_TOKENS", "32768"))
TOOL_TIMEOUT = int(os.environ.get("GLYPH_TOOL_TIMEOUT", "180"))

#: How much of a delegation's result rides back in the orchestrator's context. The WHOLE result is
#: already persisted (`delegation.result`, db.py:1010) and reachable with `delegation_read`, so
#: nothing is lost — this only decides what a thorough investigation costs by default. Without it a
#: long result is either truncated into a summary that drops what mattered, or pasted whole into the
#: context that delegation exists to protect.
DELEGATION_RESULT_CAP = int(os.environ.get("GLYPH_DELEGATION_RESULT_CAP", "4000"))

# Loop detection: a small model can get stuck repeating the same text within one generation.
# complete() detects a verbatim block repeated this many times and retries once, then cuts off.
LOOP_DETECT = os.environ.get("GLYPH_LOOP_DETECT", "1") == "1"
LOOP_REPEATS = int(os.environ.get("GLYPH_LOOP_REPEATS", "5"))        # conservative
LOOP_MIN_UNIT = int(os.environ.get("GLYPH_LOOP_MIN_UNIT", "40"))     # min repeated-block size (chars)
LOOP_TAIL = int(os.environ.get("GLYPH_LOOP_TAIL", "4000"))          # only inspect the recent tail
# Near-verbatim "circling" loop: the same N-word phrase repeated >= M times in the tail. Catches a
# reasoning model re-stating the same idea in slightly different words (which the exact-block check
# above misses). Generous by default so long, genuinely-progressing thinking is never cut.
LOOP_PHRASE_WORDS = int(os.environ.get("GLYPH_LOOP_PHRASE_WORDS", "8"))    # phrase length (words)
LOOP_PHRASE_REPEATS = int(os.environ.get("GLYPH_LOOP_PHRASE_REPEATS", "5"))  # times before it's a loop

# A model stream that goes silent. After the first streamed token (answer or reasoning) a gap of
# STREAM_STALL_S with no chunk at all closes the call: a model mid-answer streams continuously, and
# on 2026-10-10 one sent "The" and then nothing for minutes while its router stayed healthy. Before
# the first token the model is still reading the prompt (or the router is swapping models in), which
# legitimately takes long — 550 measured calls had a p99 of 36 s and a worst of 65 s — so that wait
# gets STREAM_FIRST_TOKEN_S. A stalled call is retried once, then ends as an error that says so.
STREAM_STALL_S = float(os.environ.get("GLYPH_STREAM_STALL_S", "90"))
STREAM_FIRST_TOKEN_S = float(os.environ.get("GLYPH_STREAM_FIRST_TOKEN_S", "300"))

# Deep research is bounded by INACTIVITY, not total time: a sub-question that keeps making
# progress (search/browse/tokens) is never interrupted — only one that goes silent this long is
# treated as genuinely stuck and skipped. The single orchestration calls (decompose/synthesise/
# gaps) have no intermediate progress, so they keep a plain wall-clock ceiling.
RESEARCH_SUBQ_INACTIVITY = float(os.environ.get("GLYPH_RESEARCH_SUBQ_INACTIVITY", "180"))
RESEARCH_ORCH_TIMEOUT = float(os.environ.get("GLYPH_RESEARCH_ORCH_TIMEOUT", "300"))

# The prompt router is a quick model-classification call; bound it so a stalled router never
# blocks the queue before a task even starts. On timeout we fall back to the default model.
ROUTER_TIMEOUT = float(os.environ.get("GLYPH_ROUTER_TIMEOUT", "20"))

# SearXNG (web search backend) runs as a local Docker container. Glyph brings it up on startup
# best-effort: it never blocks boot and never launches Docker Desktop — if the daemon is down,
# search just shows its "start Docker" message until it's available.
SEARXNG_AUTOSTART = os.environ.get("GLYPH_SEARXNG_AUTOSTART", "1") == "1"
SEARXNG_CONTAINER = os.environ.get("GLYPH_SEARXNG_CONTAINER", "glyph-searxng")
SEARXNG_PORT = os.environ.get("GLYPH_SEARXNG_PORT", "8888")
SEARXNG_IMAGE = os.environ.get("GLYPH_SEARXNG_IMAGE", "searxng/searxng")

# The search browser (search_provider "browser"): one headful Chromium in a virtual display inside a
# Docker container Glyph builds from this repository's search-browser/ and starts itself, beside
# SearXNG and under the same rules — best-effort, never blocking boot, bound to 127.0.0.1 only.
SEARCH_BROWSER_AUTOSTART = os.environ.get("GLYPH_SEARCH_BROWSER_AUTOSTART", "1") == "1"
SEARCH_BROWSER_CONTAINER = os.environ.get("GLYPH_SEARCH_BROWSER_CONTAINER", "glyph-search-browser")
SEARCH_BROWSER_IMAGE = os.environ.get("GLYPH_SEARCH_BROWSER_IMAGE", "glyph-search-browser")
SEARCH_BROWSER_PORT = os.environ.get("GLYPH_SEARCH_BROWSER_PORT", "8890")

# The agent's own browser (BrowserTool): Playwright's server in a Docker container Glyph builds from
# this repository's agent-browser/ and starts itself, under the same rules as the search browser.
# Each connection gets its own headful Chromium on the container's virtual display. When Docker is not
# running the tool falls back to a local HEADLESS browser. `GLYPH_AGENT_BROWSER=local` (read at call
# time, in glyph.tools.browser_container.mode) skips the container: for tests and development only.
AGENT_BROWSER_AUTOSTART = os.environ.get("GLYPH_AGENT_BROWSER_AUTOSTART", "1") == "1"
AGENT_BROWSER_CONTAINER = os.environ.get("GLYPH_AGENT_BROWSER_CONTAINER", "glyph-agent-browser")
AGENT_BROWSER_IMAGE = os.environ.get("GLYPH_AGENT_BROWSER_IMAGE", "glyph-agent-browser")
AGENT_BROWSER_PORT = os.environ.get("GLYPH_AGENT_BROWSER_PORT", "8891")
# Cap container CPU (default 2 cores): software WebGL (SwiftShader) otherwise spawns a thread per
# host core and burns 1000%+ CPU on any 3D/Three.js page. Set to "0" to uncap.
AGENT_BROWSER_CPUS = os.environ.get("GLYPH_AGENT_BROWSER_CPUS", "2").strip()
SERVER_HOST = os.environ.get("GLYPH_HOST", "127.0.0.1")
SERVER_PORT = int(os.environ.get("GLYPH_PORT", "8765"))
# The loopback listener `tailscale serve` forwards to (glyph/phone/proxied.py).
SERVE_PORT = int(os.environ.get("GLYPH_SERVE_PORT", "8767"))


def reserved_ports() -> frozenset[int]:
    """Glyph's own ports. Nothing Glyph starts may take them: the phone door forwards 443 to
    SERVE_PORT whether or not its listener is up right now, so whatever held that port would be
    served to the phone. Read at call time, so a port set after import (or in a test) counts."""
    return frozenset({SERVER_PORT, SERVE_PORT})


def reserved_port_refusal(port, what: str) -> str:
    """The refusal for starting `what` on `port`, or "" when the port is not Glyph's own."""
    try:
        p = int(port)
    except (TypeError, ValueError):
        return ""
    if p not in reserved_ports():
        return ""
    whose = ("Glyph's phone door (GLYPH_SERVE_PORT)" if p == SERVE_PORT
             else "Glyph's own server (GLYPH_PORT)")
    return (f"{what} asks for port {p}, which is {whose} — not starting it there; "
            f"give it another port")
DB_PATH = os.environ.get("GLYPH_DB", os.path.expanduser("~/.glyph/glyph.db"))
# Mirrors the same-named constant in server.py/cli.py/tui.py — the project id used when nothing
# more specific applies.
DEFAULT_PROJECT = "default"

# Knowledge tiers (M2). Global spans all projects; project is per-project.
GLYPH_HOME = os.path.expanduser(os.environ.get("GLYPH_HOME", "~/.glyph"))
GLOBAL_DIR = GLYPH_HOME
PROJECT_DIR = os.environ.get("GLYPH_PROJECT_DIR", os.path.join(GLYPH_HOME, "projects", "default"))

# The hidden project that owns chats started without one, and the folder each of them works in
# (CHATS_DIR/<session_id>).
NO_PROJECT_ID = "no-project"
CHATS_DIR = os.path.join(GLYPH_HOME, "chats")

# Titles Glyph gives the chats it starts itself. Only the migration reads them: a chat that
# existed before `sessions.started_by` did is Glyph's when its title opens with one of these.
GLYPH_TITLE_PREFIXES: tuple[str, ...] = (
    "Fix:", "Review:", "Explore:", "Plan:", "Build:", "File findings:", "Second checks",
    "Take over:", "Define project charter", "Test the product as a user",
)

# Safe default working directory when a session has no project folder chosen. WITHOUT this the
# shell would inherit the backend's own cwd (the Glyph repo) and the agent could edit Glyph itself.
DEFAULT_WORKSPACE = os.environ.get("GLYPH_WORKSPACE", os.path.join(GLYPH_HOME, "workspace"))

PLAN_NUDGE_MAX = int(os.environ.get("GLYPH_PLAN_NUDGE_MAX", "3"))  # nudges carry the plan review's concrete gaps, so attempts converge
SCOPE_NUDGE_MAX = int(os.environ.get("GLYPH_SCOPE_NUDGE_MAX", "2"))
USERTEST_NUDGE_MAX = int(os.environ.get("GLYPH_USERTEST_NUDGE_MAX", "2"))  # send a looking-only user test back to actually drive the pages

# No-progress detector: a model that keeps retrying the SAME FAILING action without
# advancing gets nudged (at NUDGE) and then stopped (at STOP) to prevent open-ended loops.
NOPROGRESS_NUDGE = int(os.environ.get("GLYPH_NOPROGRESS_NUDGE", "4"))
NOPROGRESS_STOP  = int(os.environ.get("GLYPH_NOPROGRESS_STOP",  "7"))
#: Every category the Improve board shows a control for. It lived in two places — a nine-name list
#: inside get_improve_config and a fourteen-name list in the panel — and the read DROPPED any stored
#: level whose category was not in its own list. Five categories took the click, wrote the row and
#: read back 'propose'; one of them (health) is a safety setting a person uses to stop Glyph
#: touching something, and it was silently ignored.
IMPROVE_CATEGORIES = (
    "build", "bugfix", "security", "dependencies", "performance",     # verifiable
    "ui", "ux", "design", "improvement",                              # subjective
    "research", "health", "initiative", "issue", "integration",
)

STUCK_SENTINEL   = "⟂STUCK⟂"
# Control marker: a plan leaf ran out of context budget mid-execution and should be decomposed into
# smaller subtasks (measured, not guessed from description length). Handled by the plan executor.
SPLIT_SENTINEL   = "⟂SPLIT⟂"
# Run-level unproductive-turn circuit-breaker: counts consecutive turns that make no
# progress (no real tool call executed, no final answer). Nudge at LOOP_NUDGE; abort at LOOP_STOP.
LOOP_NUDGE = int(os.environ.get("GLYPH_LOOP_NUDGE", "3"))
LOOP_STOP  = int(os.environ.get("GLYPH_LOOP_STOP",  "5"))
# Context-based decomposition: while a plan leaf runs, if measured context usage crosses this fraction
# of the window before it finishes, stop early and decompose the node into smaller subtasks. Per-node
# split cap prevents runaway.
CONTEXT_SPLIT_RATIO = float(os.environ.get("GLYPH_CONTEXT_SPLIT_RATIO", "0.65"))
MAX_CONTEXT_SPLITS  = int(os.environ.get("GLYPH_MAX_CONTEXT_SPLITS", "2"))
# Compaction gates at 0.75 of the window and trims down to 0.70. Still at or above this afterwards
# means it could not do its job — the bulk is something it may not touch (the task itself, assistant
# turns, the last few results). Say so; a silent overrun ends at the provider's rejection.
COMPACT_FAILED_RATIO = float(os.environ.get("GLYPH_COMPACT_FAILED_RATIO", "0.85"))
# Still at or above this after trimming: the run folds — the model writes a handoff note and
# everything between the task and its last few turns is replaced by it. Below COMPACT_FAILED_RATIO,
# so the warning only fires when even a fold could not make room.
FOLD_RATIO = float(os.environ.get("GLYPH_FOLD_RATIO", "0.80"))

# Glyph's own install/repo root (…/glyph). The agent must not read or edit Glyph's own source
# while working on a USER project — it kept wandering in here and mistaking it for the project.
GLYPH_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def resolve_working_dir(wd: str) -> str:
    """Expand '~' and resolve to an ABSOLUTE path — never leave a bare/relative working dir
    lying around, since it would resolve against whatever process happens to use it (e.g. the
    backend's own cwd) instead of the user's project. A bare name or relative path resolves
    under the user's home. Pure (no side effects / no directory creation) so every caller can
    apply its own error handling around the mkdir it does itself. '' -> ''."""
    wd = wd.strip()
    if not wd:
        return ""
    wd = os.path.expanduser(wd)
    if not os.path.isabs(wd):
        wd = os.path.join(os.path.expanduser("~"), wd)
    return os.path.abspath(wd)


# ── Image generation, on a model server's image model (specs/2026-10-10-images-from-the-server) ───
IMAGE_LONG_EDGE = 1024          # the long edge the tool asks for; the router takes up to 2048
IMAGE_TOOL_TIMEOUT = 900        # the image tool's own bound; time waiting at the media gate is off it


# ── Computer use: Cua Driver (docs/superpowers/plans/2026-09-25-computer-use.md) ────────────────────
#: The one release Glyph installs, verified against the release API's digest AND checksums.txt.
CUA_DRIVER_VERSION = "0.29.1"
CUA_APP_PATH = "/Applications/CuaDriver.app"
CUA_RELEASE_API = "https://api.github.com/repos/trycua/cua/releases/tags/cua-driver-rs-v{version}"
CUA_ASSET = "cua-driver-rs-{version}-darwin-universal.tar.gz"
COMPUTER_CALL_TIMEOUT = 30          # every driver call, on the dedicated manager (decision D12)
COMPUTER_CONNECT_TIMEOUT = 20
COMPUTER_MAX_IMAGE_DIMENSION = 1280 # the driver scales the window picture; Glyph never rescales it
COMPUTER_TREE_CHARS = 6000          # the accessibility elements a look returns, capped
COMPUTER_TYPE_MAX_CHARS = 500       # one `type` action (D13: short, so Stop lands between actions)
COMPUTER_SCROLL_MAX = 20
