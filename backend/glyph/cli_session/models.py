"""`/model` and `/servers`: the model each role runs, and the model servers (plan CLI B2, Task 4).

- `/model` lists the six roles the way Settings names them, each with its model (`server · model`),
  or `inherits <the main model>` when it runs the main model.
- `/model <role>` asks every configured server for its models at once
  (`GET /api/model-servers/{id}/models`, which the server bounds at 10 s) under a spinner line, then
  offers them in one choice list with each one's context window where the server reports it.
  Picking one sets that ONE field (`PUT /api/settings/roles`) — never the whole settings, which
  would also carry the servers and their keys.
- `/servers` lists the configured servers: name, host, a meter of the calls each is serving now
  out of its slots, and how many wait (GET /api/model-servers/load, read at the same time as the
  settings) — or, from an older server that does not report its load, the slots alone as a
  capacity — and the key exactly as the server masks it. `/servers test <name>` asks one server
  for its model list and says ok with the count, or the error.

What the choice list offers is what the Settings screen's pickers offer
(frontend/src/components/SettingsPanel.tsx):
- the roles, their order and their names (:670-676), and which of them offer "(inherit main)";
- a model on the primary is stored unqualified and one on any other server as `<id>::<model>`
  (lib/modelServers.ts `qualify`), so a role set here reads in the web's picker as the model it is;
- "Type a model name…" for a model a server runs but does not list (ModelPicker);
- with "Use one model for everything" on, a role other than the main model can only be moved to
  ANOTHER server than the main model's, or run as the main model (OtherServerPicker, :686-694);
  with no other server there is nothing to choose, and the web greys the field out.

`/servers add`, `/servers edit <name>` and `/servers remove <name>` (cli_session/servers.py) change
one server through its own narrow route, with its key typed masked and sent only in that server's
own request. Nothing here ever prints a key — only the mask the server shows in its place.

The settings these read are the SessionApp's one cached `GET /api/settings`, which the header and
the status line's slot meter read too (header.py `servers`, `where`, `slots`).

This module is imported with the session's first paint: nothing heavy at module level.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping

from glyph.cli_session.header import Server, effective, host, servers, where

if TYPE_CHECKING:
    from rich.text import Text

    from glyph.cli_session.app import SessionApp

MODEL_ARGS = "[role]"
SERVERS_ARGS = "[add | edit <name> | remove <name> | test <name>]"
#: How long the server lets one listing take (server.model_server_models) — what the person is told.
SERVER_BOUND_SECONDS = 10
#: How long the CLI waits for one listing: no longer than the server's own bound.
MODELS_SECONDS = float(SERVER_BOUND_SECONDS)
#: A choice that keeps the role as it is: picking it sends nothing.
KEEP = object()


@dataclass(frozen=True)
class Role:
    word: str           # what `/model <role>` takes
    label: str          # the web's name for it
    field: str          # the settings field
    inherit: bool       # the web offers "(inherit main)" for it
    help: str           # the web's description, for completion


#: SettingsPanel.tsx:670-676, in its order.
ROLES = (
    Role("orchestrator", "Orchestrator", "model", False,
         "Plans, reasons, coordinates tasks — the main model"),
    Role("decomposition", "Decomposition", "decomposition_model", True,
         "Breaks large tasks into subtasks"),
    Role("verification", "Verification", "verification_model", True,
         "Checks results before reporting done"),
    Role("execution", "Execution", "execution_model", False, "Runs delegated leaf subtasks"),
    Role("utility", "Utility", "utility_model", False, "Reflection, compression, title generation"),
    Role("escalation", "Escalation", "escalation_model", True,
         "Handles stuck or ambiguous situations"),
)


def find_role(arg: str) -> Role | None:
    want = arg.strip().casefold()
    return next((r for r in ROLES if want in (r.word, r.field, r.label.casefold())), None)


def _shown(model: str) -> str:
    """`Qwen/Qwen3.6-27B-AWQ` → `Qwen3.6-27B-AWQ`, as the header shows it."""
    return model.rsplit("/", 1)[-1] or model


def describe(settings: Mapping, ref: str) -> str:
    server, model = where(settings, ref)
    return f"{server.name} · {_shown(model)}"


# ---- /model ---------------------------------------------------------------------------------------
def role_lines(settings: Mapping, theme: Any) -> list["Text"]:
    """One line per role: `Verification   mac · qwen-27b`, or `inherits sparks · GLM-5.3` for a
    role that runs the main model — also one whose own model single-model mode sets aside."""
    from rich.text import Text

    from glyph.cli_session.app import SAY

    width = max(len(r.label) for r in ROLES) + 2
    main = str(settings.get("model") or "")
    dim = theme.style("dim")
    lines = []
    for r in ROLES:
        line = Text(r.label.ljust(width))
        stored = str(settings.get(r.field) or "")
        if r.field == "model" or (stored and effective(settings, stored) == stored):
            line.append(describe(settings, stored))
        else:
            line.append(SAY["inherits"].format(model=describe(settings, main)), style=dim)
            if stored:
                line.append(SAY["one_model"], style=dim)
        lines.append(line)
    return lines


async def run_model(app: "SessionApp", arg: str) -> None:
    arg = arg.strip()
    if not arg:
        await app._refresh_settings()
        app.renderer.say(role_lines(app._settings, app.renderer.theme), "info")
        return
    role = find_role(arg)
    if role is None:
        app._error(app.SAY["no_role"].format(role=arg, roles=", ".join(r.word for r in ROLES)))
        return
    await choose(app, role)


def complete_model(app: Any, arg: str) -> list[tuple[str, str]]:
    if " " in arg:
        return []
    return [(r.word, r.help) for r in ROLES]


async def fetch_models(app: "SessionApp", server: Server) -> dict:
    """`GET /api/model-servers/{id}/models` — `{"ok", "models", "context"}` or `{"ok": False,
    "error"}`. Never raises, and never waits longer than the server's own bound."""
    import asyncio
    from urllib.parse import quote

    import httpx

    late = app.SAY["no_answer"].format(name=server.name, s=SERVER_BOUND_SECONDS)
    try:
        async with asyncio.timeout(MODELS_SECONDS):  # not wait_for: 3.11 can drop a cancel (gh-86296)
            answer = await app.api.get(f"/api/model-servers/{quote(server.id, safe='')}/models",
                                       timeout=MODELS_SECONDS)
    except (TimeoutError, httpx.TimeoutException):
        return {"ok": False, "error": late}
    except httpx.HTTPStatusError as e:
        return {"ok": False, "error": _error_of(e.response)}
    except httpx.HTTPError as e:
        return {"ok": False, "error": str(e) or type(e).__name__}
    if not isinstance(answer, dict):
        return {"ok": False, "error": app.SAY["no_answer_at_all"]}
    return answer


def _error_of(response: Any) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and (body.get("error") or body.get("detail")):
        return str(body.get("error") or body.get("detail"))
    return f"HTTP {response.status_code}"


def _about(name: str, error: str) -> str:
    """`mac: Connection refused` — but not `mac: mac did not answer…`: the server's own messages
    already name the server."""
    return error if error.startswith(name) else f"{name}: {error}"


def _asking(app: "SessionApp", rows: list[Server]) -> str:
    names = ", ".join(s.name for s in rows)
    return app.SAY["asking_models" if len(rows) > 1 else "asking_model"].format(names=names)


def _option(server: Server, model: str, context: Mapping) -> str:
    from glyph.cli_session.header import short_count

    label = f"{server.name} · {model}"
    try:
        window = int(context.get(model) or 0)
    except (TypeError, ValueError):
        window = 0
    return label + (f" · {short_count(window)} ctx" if window else "")


def _main_server_id(settings: Mapping, rows: list[Server], listed: dict[str, list[str]]) -> str:
    """The main model's server, decided as Settings decides it (SettingsPanel.tsx:226-231, after
    model_servers.resolve): the server it names, else the first whose list has it, else the
    primary."""
    from glyph.model_servers import split_ref

    sid, plain = split_ref(str(settings.get("model") or ""))
    if sid and any(s.id == sid for s in rows):
        return sid
    return next((s.id for s in rows if plain in listed.get(s.id, [])), rows[0].id)


def stale_label(value: str, rows: list[Server]) -> str:
    """A saved model no server offers, as Settings' ModelPicker labels it
    (SettingsPanel.tsx:20-25 `staleLabel`)."""
    from glyph.model_servers import split_ref

    sid, model = split_ref(value)
    if not sid:
        return f"{value} — not offered by this provider"
    server = next((s for s in rows if s.id == sid), None)
    return f"{model} — not listed by {server.name}" if server else f"{model} on {sid} (missing server)"


def stale_other_label(value: str, others: list[Server], main_sid: str) -> str:
    """The same, while one model runs everything (SettingsPanel.tsx:96-103, OtherServerPicker)."""
    from glyph.model_servers import split_ref

    sid, model = split_ref(value)
    if not sid:
        return f"{value} — runs as the main model while one model is on"
    server = next((s for s in others if s.id == sid), None)
    if server:
        return f"{model} — not listed by {server.name}"
    if sid == main_sid:
        return f"{model} on {sid} — runs as the main model while one model is on"
    return f"{model} on {sid} (missing server)"


async def choose(app: "SessionApp", role: Role) -> None:
    """Offer every server's models for `role`, and set the one picked. The role's current state is
    always an option, and the highlighted one: a model no server lists is offered labelled, as
    Settings keeps it, and a role that inherits and has no inherit choice opens on "Keep inheriting
    <main>" — so Enter never changes a role to something the person did not pick."""
    import asyncio

    from glyph.cli_session.prompts import WORDS

    say = app.SAY
    async with app._busy(_asking(app, servers(app._settings))):
        await app._refresh_settings()
        rows = servers(app._settings)
        if app.interactive:                    # name the servers this read found, not the old ones
            app.renderer.set_busy(_asking(app, rows))
        answers = await asyncio.gather(*(fetch_models(app, s) for s in rows))
    settings = app._settings
    listed: dict[str, list[str]] = {}
    contexts: dict[str, Mapping] = {}
    for s, a in zip(rows, answers):
        if a.get("ok"):
            listed[s.id] = [str(m) for m in a.get("models") or []]
            ctx = a.get("context")
            contexts[s.id] = ctx if isinstance(ctx, Mapping) else {}
        else:
            app._say(_about(s.name, str(a.get("error") or say["no_answer_at_all"])), "warn")

    options: list[tuple[str, Any]] = []       # (label, value); None = type a name; KEEP = as is
    current = str(settings.get(role.field) or "")
    single = bool(settings.get("single_model")) and role.field != "model"
    if single:
        main_sid = _main_server_id(settings, rows, listed)
        others = [s for s in rows if s.id != main_sid]
        if not others:                                # the web greys the field out
            app._note(say["one_model_only"])
            return
        options.append((WORDS["same_as_main"], ""))
        for s in others:
            options += [(_option(s, m, contexts[s.id]), f"{s.id}::{m}")
                        for m in listed.get(s.id, [])]
    else:
        if role.inherit:
            options.append((WORDS["inherit_main"], ""))
        for i, s in enumerate(rows):
            options += [(_option(s, m, contexts[s.id]), m if i == 0 else f"{s.id}::{m}")
                        for m in listed.get(s.id, [])]
        options.append((WORDS["type_model"], None))

    labels = [label for label, _ in options]
    default = next((i for i, (_, v) in enumerate(options) if v == current), None)
    if default is not None:
        labels[default] = WORDS["current"].format(option=labels[default])
    elif not current and role.field != "model":
        # Inheriting, on a role with no inherit choice (Execution, Utility): the first option
        # keeps it so, and is the one highlighted.
        main = describe(settings, str(settings.get("model") or ""))
        options.insert(0, (say["keep_inheriting"].format(model=main), KEEP))
        labels.insert(0, options[0][0])
        default = 0
    elif current:
        # Saved, and no server offers it: Settings keeps it as a labelled option, straight after
        # its empty one (SettingsPanel.tsx:71, 107).
        label = stale_other_label(current, others, main_sid) if single \
            else stale_label(current, rows)
        at = 1 if options and options[0][1] == "" else 0
        options.insert(at, (label, KEEP))
        labels.insert(at, WORDS["current"].format(option=label))
        default = at
    else:
        default = 0
    i = await app._choose(say["pick_model"].format(role=role.label), labels, default=default)
    if i is None:
        return
    value = options[i][1]
    if value is KEEP:                          # as it is: nothing to send
        return
    if value is None:
        typed = await app._ask_text(say["type_model"])
        if typed is None or not typed.strip():
            return
        value = typed.strip()
    await set_model(app, role, value)


async def set_model(app: "SessionApp", role: Role, model: str) -> None:
    import httpx

    say = app.SAY
    what = say["setting_model"].format(role=role.label)
    try:
        answer = await app.api.put("/api/settings/roles", {"role": role.field, "model": model})
    except httpx.HTTPStatusError as e:
        app._error(say["failed"].format(what=what, error=_error_of(e.response)))
        return
    if not isinstance(answer, dict) or not answer.get("ok"):
        error = answer.get("error") if isinstance(answer, dict) else None
        app._error(say["failed"].format(what=what, error=error or "refused"))
        return
    model = str(answer.get("model", model))
    app._settings[role.field] = model
    app._update_header()                       # the header's rows and the status line's meter
    shown = describe(app._settings, model) if model else say["inherits_main"]
    app._note(say["model_set"].format(role=role.label, model=shown))


# ---- /servers -------------------------------------------------------------------------------------
def _slot_cell(s: Server, load: "Mapping[str, tuple[int, int]] | None") -> list[tuple[str, str]]:
    """(text, role) parts of a server's slots: its capacity (`4 slots`) when the server does not
    report a load, else its meter, `n/p` and what waits (`▮▮▯▯ 2/4 · 1 waiting`)."""
    from glyph.cli_session.app import SAY
    from glyph.cli_session.header import meter

    if load is None:
        return [(SAY["slots"].format(n=s.parallel, s="" if s.parallel == 1 else "s"), "accent")]
    running, queued = load.get(s.id, (0, 0))
    parts = [(meter(running, s.parallel), "accent"), (f" {running}/{s.parallel}", "dim")]
    if queued > 0:
        parts.append((f" · {queued} waiting", "dim"))
    return parts


def server_lines(settings: Mapping, theme: Any,
                 load: "Mapping[str, tuple[int, int]] | None" = None) -> list["Text"]:
    """`sparks  gpubox.lan:8000  ▮▮▯▯ 2/4 · 1 waiting  key ••••••••` per server, then where the rest
    is. The meter is the calls each server is serving now, as the server reports them; an older
    server that does not report them shows its capacity only (`4 slots`), never a load it did not
    give."""
    from rich.text import Text

    from glyph.cli_session.app import SAY
    from glyph.key_mask import KEY_MASK

    rows = servers(settings)
    cells = [(s, host(s.base_url) or "—", _slot_cell(s, load)) for s in rows]
    name_w = max(len(s.name) for s in rows) + 2
    host_w = max(len(h) for _, h, _ in cells) + 2
    slot_w = max(sum(len(t) for t, _ in c) for _, _, c in cells) + 2
    dim = theme.style("dim")
    lines = []
    for s, h, cell in cells:
        line = Text(s.name.ljust(name_w))
        line.append(h.ljust(host_w), style=theme.style("muted"))
        for text, role in cell:
            line.append(text, style=theme.style(role))
        line.append(" " * (slot_w - sum(len(t) for t, _ in cell)))
        # the mask the server shows for a stored key — whatever else a server might send
        line.append(SAY["key"].format(mask=KEY_MASK) if s.key_set else SAY["no_key"], style=dim)
        lines.append(line)
    lines.append(Text(SAY["servers_in_app"], style=dim))
    return lines


def _server_named(rows: list[Server], name: str) -> Server | None:
    want = name.strip().casefold()
    return next((s for s in rows if s.id == name.strip()), None) or \
        next((s for s in rows if want in (s.id.casefold(), s.name.casefold())), None)


async def run_servers(app: "SessionApp", arg: str) -> None:
    word, _, rest = arg.strip().partition(" ")
    if not word:
        import asyncio

        async with app._busy(app.SAY["reading_servers"]):     # the settings read probes (~3 s)
            await asyncio.gather(app._refresh_settings(), app._refresh_load())
        app.renderer.say(server_lines(app._settings, app.renderer.theme, app._load), "info")
    elif word == "test":
        await test_server(app, rest.strip())
    elif word in ("add", "edit", "remove"):
        from glyph.cli_session import servers as edit_servers

        if word == "add":
            await edit_servers.add(app)
        elif word == "edit":
            await edit_servers.edit(app, rest.strip())
        else:
            await edit_servers.remove(app, rest.strip())
    else:
        app._error(app.SAY["servers_usage"].format(usage=SERVERS_ARGS))


async def test_server(app: "SessionApp", name: str) -> None:
    say = app.SAY
    ids = lambda: ", ".join(s.id for s in servers(app._settings))   # noqa: E731
    if not name:
        app._error(say["test_usage"].format(ids=ids()))
        return
    server = _server_named(servers(app._settings), name)
    if server is None:                        # added in the app since this session read them?
        await app._refresh_settings()
        server = _server_named(servers(app._settings), name)
    if server is None:
        app._error(say["no_server"].format(name=name, ids=ids()))
        return
    async with app._busy(say["asking_model"].format(names=server.name)):
        answer = await fetch_models(app, server)
    if answer.get("ok"):
        n = len(answer.get("models") or [])
        app._ok(say["server_ok"].format(name=server.name, n=n, s="" if n == 1 else "s"))
    else:
        app._error(_about(server.name, str(answer.get("error") or say["no_answer_at_all"])))


def complete_servers(app: Any, arg: str) -> list[tuple[str, str]]:
    """`add`, `edit`, `remove`, `test`, then a server id from the cache (never the primary for
    `remove`, which cannot be removed). No I/O."""
    word, space, rest = arg.partition(" ")
    if not space:
        return [("add", "add a model server"), ("edit", "change a server's name, address, key "
                                                          "or parallel calls"),
                ("remove", "remove a server"), ("test", "ask one server for its model list")]
    if word not in ("edit", "remove", "test") or " " in rest:
        return []
    rows = servers(getattr(app, "_settings", None))
    return [(s.id, s.name) for s in (rows[1:] if word == "remove" else rows)]
