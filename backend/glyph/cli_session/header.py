"""The session's header and its status line (spec §4, the approved CLI artboard).

The header is the pixel wordmark beside a box: the project (+ how many repositories it is), the
model on each server that runs one, with a slot meter, and the verifier. Its data is what the web
app reads — `GET /api/settings` (`model`, the role models, `model_servers`) and the project and its
parts — turned into a `HeaderInfo` here with no I/O, so the session loop fetches and this only draws.

What the slot meter counts depends on what the server says:
- a server that reports its load (`GET /api/model-servers/load`, then every `llm_queue` event) —
  `n` is the model calls that server is serving right now, from every session and run, and the row
  adds `· k waiting` for the calls queued for one of its slots;
- an older server that does not (the route answers 404) — `n` is the sub-agents THIS session has
  running, on the server sub-agents run on, never another session's calls.
The two are never mixed: a load that is known replaces the session's own count on every meter.

`/servers` and `/model` (cli_session/models.py) read the same settings through the same functions
here (`servers`, `where`, `slots`): one cached `GET /api/settings` on the SessionApp feeds the header,
the status line's meter and both commands, so they can never show two different answers.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from rich import box
from rich.console import Console, RenderableType
from rich.measure import Measurement
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

# The artboard's wordmark, three rows of block characters.
WORDMARK = (
    "█▀▀ █   █ █ █▀█ █ █",
    "█ █ █   ▀▄▀ █▀▀ █▀█",
    "▀▀▀ ▀▀▀  ▀  ▀   ▀ ▀",
)
#: The wordmark's colour cycle while it is live: accent → purple → cyan, in steps (steps(3), 4 s).
CYCLE_ROLES = ("accent", "agent", "tool")
CYCLE_SECONDS = 4.0
#: The box needs this much room beside the wordmark; a narrower terminal gets the box alone.
_WORDMARK_GAP = 4
_METER_CELLS = 8          # a server that takes more calls than this is drawn in 8 cells

#: The header's words — the app is English-facing.
LABELS = {"project": "project", "model": "model", "agents": "agents", "verify": "verify",
          "repo": "repo", "repos": "repos", "unknown": "…"}
_LABEL_WIDTH = max(len(LABELS[k]) for k in ("project", "model", "agents", "verify"))


@dataclass(frozen=True)
class ModelRow:
    label: str          # model | agents | verify
    server_id: str
    server: str         # the server's name, as the person named it
    model: str
    parallel: int
    meter: bool         # this row carries its server's slot meter (each server's meter shows once)


@dataclass(frozen=True)
class HeaderInfo:
    project: str = ""
    repos: int = 0
    rows: tuple[ModelRow, ...] = ()
    agent_server: str = ""      # the server id sub-agents run on — where the running count goes
    agent_parallel: int = 0


# ---- the data ---------------------------------------------------------------------
@dataclass(frozen=True)
class Server:
    """A configured model server as `GET /api/settings` shows it (model_servers.public_rows).
    Its key is never here: only whether one is set."""
    id: str
    name: str
    base_url: str
    parallel: int
    key_set: bool


def servers(settings: Mapping | None) -> list[Server]:
    """The configured servers, primary first; none configured is ONE primary
    (glyph.model_servers.servers_from_settings). The primary's address is the top-level
    `base_url` when a row has none (an older server)."""
    settings = settings or {}
    out = []
    for row in settings.get("model_servers") or []:
        if not isinstance(row, Mapping) or not row.get("id"):
            continue
        try:
            parallel = max(1, int(row.get("parallel") or 1))
        except (TypeError, ValueError):
            parallel = 1
        base_url = str(row.get("base_url") or (settings.get("base_url") if not out else "") or "")
        # A value that is not the mask is still never shown: it only says that a key is set.
        out.append(Server(str(row["id"]), str(row.get("name") or row["id"]), base_url, parallel,
                          bool(row.get("api_key_set") or row.get("api_key"))))
    if not out:
        top = settings.get("api_key_set") or settings.get("api_key")
        out = [Server("primary", "Primary", str(settings.get("base_url") or ""), 1, bool(top))]
    return out


# An address's credentials: the userinfo of any URL (`//user:pw@`), and the value of a query
# parameter that carries a secret (`?key=…`, `&api_key=…`, `token`, `password`, `sig`, …).
_USERINFO = re.compile(r"(?<=//)[^/\s@]*@")
_SECRET_PARAM = re.compile(
    r"(?i)([?&;](?:api[_-]?key|key|x-api-key|token|access[_-]?token|auth|authorization|secret|"
    r"client[_-]?secret|password|passwd|pwd|pw|sig|signature)=)[^&;#\s'\"]*")


def strip_credentials(text: str) -> str:
    """Any text with the credentials an address can carry taken out: `//user:pw@host` → `//host`,
    `?key=abc` → `?key=••••••••`. The ONE stripper for everything a server hands the CLI to print —
    the host column, and every error text (an httpx error names the whole URL it asked)."""
    from glyph.key_mask import KEY_MASK

    return _SECRET_PARAM.sub(lambda m: m.group(1) + KEY_MASK, _USERINFO.sub("", text or ""))


def host(base_url: str) -> str:
    """`http://user:pw@gpubox.lan:8000/v1` → `gpubox.lan:8000`: the host only — never a path, and
    never credentials an address might carry."""
    from urllib.parse import urlsplit

    base_url = strip_credentials(base_url)
    try:
        u = urlsplit(base_url if "//" in base_url else "//" + base_url)
        name = u.hostname or ""
        port = u.port
    except ValueError:
        return ""
    return f"{name}:{port}" if name and port else name


def where(settings: Mapping | None, ref: str) -> tuple[Server, str]:
    """The server a model reference is attributed to, and its plain id: the server it names, else
    the primary (the client cannot see the listings the server resolves an unqualified id with)."""
    from glyph.model_servers import split_ref

    rows = servers(settings)
    sid, model = split_ref(ref or "")
    return next((s for s in rows if s.id == sid), rows[0]), model


def effective(settings: Mapping | None, ref: str | None) -> str:
    """The reference a role runs: its own, or the main model when empty — and the main model in
    single-model mode unless it names ANOTHER server (glyph.model_servers.effective_ref)."""
    from glyph.model_servers import split_ref

    settings = settings or {}
    main_ref = str(settings.get("model") or "")
    ref = str(ref or "") or main_ref
    if settings.get("single_model"):
        sid, _ = split_ref(ref)
        ids = {s.id for s in servers(settings)}
        if not (sid in ids and sid != where(settings, main_ref)[0].id):
            return main_ref
    return ref


#: server id → (running, queued) model calls, as the server reports them; None = not reported.
Load = Mapping[str, tuple[int, int]]


def slots(info: "HeaderInfo | None", server_id: str, running: int,
          load: "Load | None" = None) -> int:
    """How many of `server_id`'s slots the meter fills. With the server's own `load`: the calls it
    is serving now. Without it (an older server): the sub-agents this session has running, on the
    server they run on; 0 on every other server."""
    if load is not None:
        return load.get(server_id, (0, 0))[0]
    return running if info is not None and server_id == info.agent_server else 0


def waiting(server_id: str, load: "Load | None") -> int:
    """The calls queued for one of `server_id`'s slots; 0 when the load is not known."""
    return load.get(server_id, (0, 0))[1] if load is not None else 0


def _shown_model(model: str) -> str:
    """`Qwen/Qwen3.6-27B-AWQ` → `Qwen3.6-27B-AWQ`: the organisation is noise in a one-line box."""
    return model.rsplit("/", 1)[-1] or model


def header_info(settings: Mapping | None, project: Mapping | None = None,
                parts: Iterable | None = None) -> HeaderInfo:
    """What the header shows, from `GET /api/settings`, the project row and its parts.

    A model reference qualified with a server (`mac::qwen-27b`) runs there; an unqualified one — and
    one naming a server that is not configured — is attributed to the primary, which is where the
    server resolves it unless another server lists it and the primary does not (the client cannot
    see the listings). In single-model mode every role runs the main model unless it names another
    server (glyph.model_servers.effective_ref)."""
    # (`where`/`effective` import glyph.model_servers lazily: it brings asyncio (~20 ms), and the
    # header paints before the settings arrive.)
    settings = settings or {}
    main_server, main_model = where(settings, str(settings.get("model") or ""))
    rows = [ModelRow("model", main_server.id, main_server.name, _shown_model(main_model),
                     main_server.parallel, True)]
    agent_server, agent_model = where(settings, effective(settings, settings.get("execution_model")))
    if (agent_server.id, agent_model) != (main_server.id, main_model):
        rows.append(ModelRow("agents", agent_server.id, agent_server.name,
                             _shown_model(agent_model), agent_server.parallel,
                             agent_server.id != main_server.id))
    verify_server, verify_model = where(settings,
                                        effective(settings, settings.get("verification_model")))
    rows.append(ModelRow("verify", verify_server.id, verify_server.name,
                         _shown_model(verify_model), verify_server.parallel, False))
    return HeaderInfo(
        project=str((project or {}).get("name") or ""),
        repos=sum(1 for _ in (parts or [])),
        rows=tuple(rows),
        agent_server=agent_server.id,
        agent_parallel=agent_server.parallel,
    )


def plan_progress(nodes: Iterable[Mapping]) -> tuple[int, int]:
    """(done, total) over a task tree's TASKS — its leaves — as the web counts it
    (frontend/src/lib/planProgress.ts): a milestone is not a unit of work of its own.
    A cancelled task is no work: it is in neither count."""
    tasks = [n for n in nodes if not (n.get("children") or []) and n.get("status") != "cancelled"]
    return sum(1 for n in tasks if n.get("status") == "done"), len(tasks)


# ---- small formats ----------------------------------------------------------------
def meter(n: int, parallel: int) -> str:
    """`▮▮▯▯`: one cell per slot, filled for each one in use (never more than there are)."""
    p = max(1, parallel)
    cells = min(p, _METER_CELLS)
    filled = min(cells, round(max(0, n) * cells / p))
    return "▮" * filled + "▯" * (cells - filled)


def short_count(n: int) -> str:
    """A token count the way a status line says it: 999, 1.2k, 184k, 1.2M."""
    n = max(0, int(n))
    if n < 1000:
        return str(n)
    if n < 10_000:
        return f"{n / 1000:.1f}".rstrip("0").rstrip(".") + "k"
    if round(n / 1000) < 1000:
        return f"{round(n / 1000)}k"
    return f"{n / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"


def wordmark_role(elapsed: float) -> str:
    """The wordmark's colour role `elapsed` seconds after it appeared — a step, never a blend."""
    step = CYCLE_SECONDS / len(CYCLE_ROLES)
    return CYCLE_ROLES[int(max(0.0, elapsed) / step) % len(CYCLE_ROLES)]


# ---- drawing ----------------------------------------------------------------------
def _rows(info: HeaderInfo, running: int,
          load: "Load | None" = None) -> list[tuple[str, list[tuple[str, str | None]]]]:
    """The box's rows as (label, [(text, role)]) — shared by the box and plain mode."""
    unknown = [(LABELS["unknown"], "dim")]
    project: list[tuple[str, str | None]] = [(info.project, None)] if info.project else unknown
    if info.project and info.repos:
        project.append((f" · {info.repos} {LABELS['repo' if info.repos == 1 else 'repos']}", None))
    out = [(LABELS["project"], project)]
    if not info.rows:
        out.append((LABELS["model"], unknown))
    for row in info.rows:
        value: list[tuple[str, str | None]] = [(f"{row.server} · {row.model}", None)]
        if row.meter:
            n = slots(info, row.server_id, running, load)
            value += [(" " + meter(n, row.parallel), "accent"), (f" {n}/{row.parallel}", "dim")]
            q = waiting(row.server_id, load)
            if q > 0:
                value.append((f" · {q} waiting", "dim"))
        out.append((LABELS[row.label], value))
    return out


def header_lines(info: HeaderInfo, running: int = 0, load: "Load | None" = None) -> list[str]:
    """The header for a pipe: the box's rows as plain lines (no art, no meter cells, no colour)."""
    lines = []
    for label, value in _rows(info, running, load):
        text = "".join(t for t, _ in value if not (t.strip() and set(t.strip()) <= set("▮▯")))
        lines.append(f"{label.ljust(_LABEL_WIDTH)}  {text}".rstrip())
    return lines


def render_header(info: HeaderInfo, theme, console: Console, *, role: str = "accent",
                  running: int = 0, load: "Load | None" = None) -> RenderableType:
    """The wordmark (in `role`'s colour) beside the info box; the box alone when the terminal is
    too narrow for both."""
    grid = Table.grid()
    grid.add_column(no_wrap=True)
    grid.add_column(no_wrap=True)
    for label, value in _rows(info, running, load):
        line = Text(no_wrap=True, overflow="ellipsis")
        for text, r in value:
            line.append(text, theme.style(r) if r else None)
        grid.add_row(Text(label.ljust(_LABEL_WIDTH) + "  ", style=theme.style("dim")), line)
    panel = Panel(grid, box=box.SQUARE, border_style=theme.style("border"), padding=(0, 1),
                  expand=False)
    art_width = max(len(ln) for ln in WORDMARK) + _WORDMARK_GAP
    box_width = Measurement.get(console, console.options, panel).maximum
    if box_width + art_width > console.width:
        return panel
    layout = Table.grid(padding=(0, _WORDMARK_GAP, 0, 0))
    layout.add_column(vertical="middle", no_wrap=True)
    layout.add_column(no_wrap=True)
    layout.add_row(Text("\n".join(WORDMARK), style=theme.style(role)), panel)
    return layout


def status_line(theme, *, ctx: tuple[int, int] | None = None, slots: tuple[int, int] | None = None,
                plan: tuple[int, int] | None = None, words: Mapping[str, str],
                marks: Sequence[tuple[str, str]] = (), plan_role: str = "ok") -> Text:
    """`? shortcuts · ctx 184k/850k · slots ▮▮▯▯ · plan 3/8 · tokyo night` — a part the session
    does not know yet is left out rather than shown as a zero. `marks` are (text, colour role)
    pills that say what is ON — the session's switches and its composer choices — straight
    after the shortcuts, where the eye lands first."""
    line = Text(style=theme.style("dim"), no_wrap=True, overflow="ellipsis")
    parts: list[list[tuple[str, str | None]]] = [[(words["shortcuts"], None)]]
    parts += [[(text, role)] for text, role in marks]
    if ctx is not None:
        used, limit = ctx
        value = short_count(used) + (f"/{short_count(limit)}" if limit else "")
        parts.append([("ctx ", None), (value, "muted")])
    if slots is not None:
        parts.append([("slots ", None), (meter(*slots), "accent")])
    if plan is not None and plan[1]:
        parts.append([("plan ", None), (f"{plan[0]}/{plan[1]}", plan_role)])
    parts.append([(theme.name.lower(), None)])
    for i, part in enumerate(parts):
        if i:
            line.append(" · ")
        for text, role in part:
            line.append(text, theme.style(role) if role else None)
    return line
