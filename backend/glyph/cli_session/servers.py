"""`/servers add`, `/servers edit <name>`, `/servers remove <name>`: one model server at a time, with
its key typed masked (plan CLI B3, Task 2).

Each asks what the Settings screen's server card asks, in its order and with its labels
(frontend/src/components/SettingsPanel.tsx:575-600): the name, the address, the key, the parallel
calls. Each saves through its own narrow route — `POST /api/model-servers`,
`PUT /api/model-servers/{id}` with only the fields that changed, `DELETE /api/model-servers/{id}` —
which saves the servers exactly as the full settings save does, and nothing else. Then, as the web
lists a server again after a save (store/settings.ts:143, 316), the server is asked for its models.

A KEY
- is typed only through the masked prompt (`SessionApp._ask_secret`), never echoed, printed,
  logged or put in any history — scrollback says `sent` or `none`;
- is sent in exactly one request: the one naming its own server. Never in another server's row,
  never to `POST /api/models`, never to a model server by the CLI — the listing after a save goes
  through the server, by id, where the key is held;
- is never read from a pipe: the key step says so and goes on without one.

Where the CLI differs from the web, on purpose:
- An address that changes on a server with a stored key asks what to do with the key
  (`Keep the stored key`, the web's silent behaviour and the default; `Type a new key…`;
  `Remove key`). The web keeps it without asking; a key is never carried to a new address unasked.
- Removing a server confirms first (`[Keep (recommended), Remove]`): the web removes the row and
  the save is the confirmation, but here the one command IS the save.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping

from glyph.cli_session.header import Server, host, servers

if TYPE_CHECKING:
    from glyph.cli_session.app import SessionApp

PARALLEL_MIN, PARALLEL_MAX = 1, 16        # lib/modelServers.ts:11-12
#: Settings' role fields, by the name `/model` gives them — for "which roles run on it".
_ROLE_FIELDS = (("Orchestrator", "model"), ("Decomposition", "decomposition_model"),
                ("Verification", "verification_model"), ("Execution", "execution_model"),
                ("Utility", "utility_model"), ("Escalation", "escalation_model"))


def _path(server_id: str) -> str:
    from urllib.parse import quote

    return f"/api/model-servers/{quote(server_id, safe='')}"


async def _named(app: "SessionApp", name: str) -> Server | None:
    """The server `name` names (id or name), re-reading the settings once when it is not known —
    it may have been added in the app since this session read them."""
    from glyph.cli_session.models import _server_named

    server = _server_named(servers(app._settings), name)
    if server is None:
        await app._refresh_settings()
        server = _server_named(servers(app._settings), name)
    return server


async def _parallel(app: "SessionApp", default: int) -> int | None:
    """Parallel calls, 1–16 (the web's field): Enter keeps `default`; anything else is asked again
    with the range. None = cancelled."""
    say = app.SAY
    while True:
        typed = await app._ask_text(say["server_parallel"], hint=say["server_parallel_hint"])
        if typed is None:
            return None
        typed = typed.strip()
        if not typed:
            return default
        if typed.isdigit() and PARALLEL_MIN <= int(typed) <= PARALLEL_MAX:
            return int(typed)
        app._error(say["parallel_range"])


def _roles_on(settings: Mapping, server_id: str) -> list[str]:
    from glyph.model_servers import split_ref

    return [label for label, field in _ROLE_FIELDS
            if split_ref(str(settings.get(field) or ""))[0] == server_id]


def _cache_row(app: "SessionApp", row: Mapping, *, primary: bool = False) -> None:
    """The server's row as the route answered it (the mask, never a key) into the ONE settings
    cache the header and `/servers` read — no settings read."""
    rows = [dict(r) for r in app._settings.get("model_servers") or [] if isinstance(r, Mapping)]
    at = next((i for i, r in enumerate(rows) if r.get("id") == row.get("id")), None)
    if at is None:
        rows.append(dict(row))
    else:
        rows[at] = dict(row)
    app._settings["model_servers"] = rows
    if primary:
        app._settings["base_url"] = row.get("base_url", app._settings.get("base_url"))
        app._settings["api_key_set"] = bool(row.get("api_key_set"))
    app._update_header()


async def _send(app: "SessionApp", what: str, method: str, path: str,
                body: dict | None = None) -> dict | None:
    """One request; a refusal (400, 404, `ok: false`) said in the error colour with the server's
    own text. The answer, or None."""
    import httpx

    from glyph.cli_session.models import _error_of

    say = app.SAY
    try:
        async with app._busy(what + "…"):
            if method == "POST":
                answer = await app.api.post(path, body)
            elif method == "PUT":
                answer = await app.api.put(path, body)
            else:
                answer = await app.api.delete(path)
    except httpx.HTTPStatusError as e:
        app._error(say["failed"].format(what=what, error=_error_of(e.response)))
        return None
    except httpx.HTTPError as e:
        app._error(say["failed"].format(what=what, error=str(e) or type(e).__name__))
        return None
    if not isinstance(answer, dict) or not answer.get("ok"):
        error = answer.get("error") if isinstance(answer, dict) else None
        app._error(say["failed"].format(what=what, error=error or "refused"))
        return None
    return answer


async def _list_again(app: "SessionApp", server_id: str) -> None:
    """After a save, the server is asked for its models — through Glyph, by id, where its key is
    held (the web lists a saved server by id: store/settings.ts:77-83) — and the web's line said."""
    from glyph.cli_session.models import _about, fetch_models

    server = next((s for s in servers(app._settings) if s.id == server_id), None)
    if server is None:
        return
    say = app.SAY
    async with app._busy(say["asking_model"].format(names=server.name)):
        answer = await fetch_models(app, server)
    if answer.get("ok"):
        app._ok(say["models_found"].format(name=server.name, n=len(answer.get("models") or [])))
    else:
        app._error(_about(server.name, str(answer.get("error") or say["no_answer_at_all"])))


# ---- add ------------------------------------------------------------------------------------------
async def add(app: "SessionApp") -> None:
    say = app.SAY
    name = await app._ask_text(say["server_name"], hint=say["server_name_hint"], required=True)
    if name is None or not name.strip():
        return
    address = await app._ask_text(say["server_address"], hint=say["server_address_hint"],
                                  required=True)
    if address is None or not address.strip():
        return
    key = await _new_key(app)
    if key is None:
        return
    parallel = await _parallel(app, PARALLEL_MIN)
    if parallel is None:
        return
    body: dict[str, Any] = {"name": name.strip(), "base_url": address.strip(),
                            "parallel": parallel}
    if key:
        body["api_key"] = key            # only in this server's own request
    answer = await _send(app, say["adding_server"], "POST", "/api/model-servers", body)
    key = ""
    body.pop("api_key", None)
    if answer is None:
        return
    row = answer.get("server") if isinstance(answer.get("server"), Mapping) else None
    if row is None or not row.get("id"):
        await app._refresh_settings()
        return
    _cache_row(app, row)
    app._note(say["added_server"].format(name=row.get("name") or row["id"]))
    await _list_again(app, str(row["id"]))


async def _new_key(app: "SessionApp") -> str | None:
    """The key step: masked in a terminal ("" = none, None = cancelled); a pipe never reads one."""
    if not app.interactive:
        app._note(app.SAY["key_in_terminal"])
        return ""
    return await app._ask_secret(app.SAY["server_key"])


# ---- edit -----------------------------------------------------------------------------------------
async def edit(app: "SessionApp", name: str) -> None:
    from glyph.cli_session.prompts import WORDS

    say = app.SAY
    ids = ", ".join(s.id for s in servers(app._settings))
    if not name:
        app._error(say["edit_usage"].format(ids=ids))
        return
    server = await _named(app, name)
    if server is None:
        app._error(say["no_server"].format(name=name, ids=ids))
        return
    shown = host(server.base_url) or "—"
    # The primary's card has its own labels in the web (SettingsPanel.tsx:534, 543): its address
    # and key ARE the connection.
    primary = server.id == servers(app._settings)[0].id
    address_label = say["server_base_url" if primary else "server_address"]
    key_label = say["server_key_primary" if primary else "server_key"]
    fields = [say["field_name"].format(value=server.name),
              say["field_base_url" if primary else "field_address"].format(value=shown),
              say["field_key"].format(value=say["key_stored" if server.key_set else "key_none"]),
              say["field_parallel"].format(value=server.parallel)]
    i = await app._choose(say["edit_what"].format(name=server.name), fields)
    if i is None:
        return
    body: dict[str, Any] = {}
    if i == 0:
        typed = await app._ask_text(say["server_name"], hint=server.name, required=True)
        if typed is None or not typed.strip() or typed.strip() == server.name:
            return
        body["name"] = typed.strip()
    elif i == 1:
        typed = await app._ask_text(address_label, hint=shown, required=True)
        if typed is None or not typed.strip() or typed.strip() == server.base_url:
            return
        body["base_url"] = typed.strip()
        if server.key_set:
            # The web keeps the stored key without asking. Here the person is asked — the key was
            # saved for the old address, and it is never carried to a new one unasked.
            j = await app._choose(say["key_was_for"].format(host=shown),
                                  [WORDS["keep_stored_key"], WORDS["type_new_key"],
                                   WORDS["remove_key"]], default=0)
            if j is None:
                return
            if j == 1:
                if not app.interactive:
                    app._note(say["key_in_terminal"])
                    app._say(say["not_saved"].format(name=server.name), "warn")
                    return
                # The person declined to keep the key: an empty entry is asked again, never read
                # as "keep" — that would carry the stored key to the new address after all.
                key = await _required_key(app, key_label)
                if key is None:
                    app._say(say["not_saved"].format(name=server.name), "warn")
                    return
                body["api_key"] = key
            elif j == 2:
                body["api_key"] = ""
    elif i == 2:
        if not app.interactive:
            app._note(say["key_in_terminal"])
            return
        if server.key_set:            # the web's KeyInput: type to replace, or Remove key
            j = await app._choose(say["key_what"], [WORDS["type_new_key"], WORDS["remove_key"]])
            if j is None:
                return
            if j == 1:
                body["api_key"] = ""
        if "api_key" not in body:
            key = await app._ask_secret(key_label)
            if not key:                # Esc, or nothing typed: nothing changes
                return
            body["api_key"] = key
    else:
        parallel = await _parallel(app, server.parallel)
        if parallel is None or parallel == server.parallel:
            return
        body["parallel"] = parallel
    answer = await _send(app, say["changing_server"].format(name=server.name), "PUT",
                         _path(server.id), body)
    body.clear()
    if answer is None:
        return
    row = answer.get("server") if isinstance(answer.get("server"), Mapping) else None
    if row is None:
        await app._refresh_settings()
        row = {"id": server.id, "name": server.name}
    else:
        _cache_row(app, row, primary=servers(app._settings)[0].id == server.id)
    app._note(say["changed_server"].format(name=row.get("name") or server.id))
    await _list_again(app, server.id)


async def _required_key(app: "SessionApp", label: str) -> str | None:
    """A key that must be typed: an empty entry says so and asks again; Esc = None."""
    while True:
        key = await app._ask_secret(label)
        if key is None or key:
            return key
        app._error(app.SAY["key_needed"])


# ---- remove ---------------------------------------------------------------------------------------
async def remove(app: "SessionApp", name: str) -> None:
    from glyph.cli_session.prompts import WORDS

    say = app.SAY
    rows = servers(app._settings)
    ids = ", ".join(s.id for s in rows[1:])
    if not name:
        app._error(say["remove_usage"].format(ids=ids))
        return
    server = await _named(app, name)
    if server is None:
        app._error(say["no_server"].format(name=name, ids=ids))
        return
    if server.id == servers(app._settings)[0].id:        # the server's own refusal, said here
        app._error(say["primary_stays"])
        return
    roles = _roles_on(app._settings, server.id)
    body = say["roles_on_it"].format(
        roles=", ".join(roles[:-1]) + " and " + roles[-1] if len(roles) > 1 else "".join(roles),
        verb="run" if len(roles) > 1 else "runs") if roles else ""
    # The web removes the row with no confirm (the save is the confirmation); here the one command
    # is the save, so it confirms first — with the web's own name for the button's action.
    if not await app._confirm(say["remove_q"].format(name=server.name), WORDS["remove"], body):
        return
    answer = await _send(app, say["removing_server"].format(name=server.name), "DELETE",
                         _path(server.id))
    if answer is None:
        return
    app._settings["model_servers"] = [
        dict(r) for r in app._settings.get("model_servers") or []
        if isinstance(r, Mapping) and r.get("id") != server.id]
    app._update_header()
    app._note(say["removed_server"].format(name=server.name))
    for warning in answer.get("warnings") or []:
        app._say(str(warning), "warn")
