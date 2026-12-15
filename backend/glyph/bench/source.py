"""Read the person's database — read-only, by allowlist, and never a key.

Everything here opens the source with ``mode=ro``. The settings a scratch instance needs are
selected by an ALLOWLIST: a denylist would have to know every secret Glyph stores (model keys, the
search and image keys, the bot token, the login hash, project variables, surface
accounts) and would silently leak the next one added. `llm_model_servers` rows carry keys, so the
key is removed INSIDE SQLite (`json_remove`) and never reaches Python. Which servers had a key is
read as ids and booleans only.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

#: The model settings a scratch instance is seeded with. Nothing else is copied.
MODEL_SETTING_KEYS: frozenset[str] = frozenset({
    "llm_base_url", "llm_model", "llm_utility_model",
    "llm_execution_model", "llm_decomposition_model", "llm_verification_model",
    "llm_escalation_model", "llm_single_model",
    "llm_max_steps", "llm_loop_nudge",
    "llm_loop_stop", "llm_verify_before_done", "llm_auto_decompose", "llm_model_routing",
    "llm_browser_vision", "llm_search_provider", "llm_searxng_url", "llm_search_browser_url",
})
#: Context windows, per model, learned from a rejection.
MODEL_SETTING_PREFIXES: tuple[str, ...] = ("ctx_learned_",)

#: The server list, each row rebuilt field by field by SQLite itself: a field a later version adds
#: (a header, a token) is never copied, and the key never reaches Python.
SERVER_FIELDS = ("id", "name", "base_url", "parallel")
_SERVERS_WITHOUT_KEYS = (
    "SELECT json_group_array(json_object("
    + ", ".join(f"'{f}', json_extract(j.value, '$.{f}')" for f in SERVER_FIELDS) + ")) "
    "FROM settings s, json_each(s.value) j "
    "WHERE s.key = 'llm_model_servers' AND json_valid(s.value) AND json_type(s.value) = 'array' "
    "AND json_type(j.value) = 'object'")
#: The ids of the servers that have a key — never the key.
_SERVER_IDS_WITH_KEYS = (
    "SELECT json_extract(j.value, '$.id') FROM settings s, json_each(s.value) j "
    "WHERE s.key = 'llm_model_servers' AND json_valid(s.value) AND json_type(s.value) = 'array' "
    "AND json_type(j.value) = 'object' AND coalesce(json_extract(j.value, '$.api_key'), '') != ''")

#: Settings that hold a URL: any credentials in it (`https://user:token@host`) are dropped.
URL_SETTINGS = ("llm_base_url", "llm_searxng_url", "llm_search_browser_url")

_PROJECT_FIELDS = ("id", "name", "role", "goal", "reasoning_effort", "root_dir")
_PART_FIELDS = ("name", "root_dir", "repo_slug", "kind", "is_default")


class SourceError(ValueError):
    """The source database cannot answer what was asked (no such project, an ambiguous name)."""


@dataclass(frozen=True)
class SourcePart:
    name: str
    root_dir: str
    repo_slug: str | None = None
    kind: str = ""
    is_default: bool = False


@dataclass(frozen=True)
class SourceProject:
    name: str
    role: str = ""
    goal: str = ""
    reasoning_effort: str = ""
    root_dir: str = ""
    parts: list[SourcePart] = field(default_factory=list)


def connect_ro(path: str | Path) -> sqlite3.Connection:
    """The source database, opened read-only. A missing file is an error, never a new database."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"no database at {p}")
    return sqlite3.connect(f"file:{quote(str(p))}?mode=ro", uri=True)


def without_userinfo(url: str) -> str:
    """`url` with any `user:password@` removed. A server that needs them gets them some other way
    (GLYPH_API_KEYS); they are never copied."""
    from urllib.parse import urlsplit, urlunsplit
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if "@" not in parts.netloc:
        return url
    return urlunsplit(parts._replace(netloc=parts.netloc.rsplit("@", 1)[1]))


def _has_table(con: sqlite3.Connection, table: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                       (table,)).fetchone() is not None


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def read_model_settings(db: str | Path) -> dict[str, str]:
    """The allowlisted model settings, plus `llm_model_servers` with every key removed."""
    con = connect_ro(db)
    try:
        if not _has_table(con, "settings"):
            return {}
        exact = sorted(MODEL_SETTING_KEYS)
        where = " OR ".join(["key IN (%s)" % ",".join("?" * len(exact))]
                            + ["substr(key, 1, ?) = ?"] * len(MODEL_SETTING_PREFIXES))
        args: list = list(exact)
        for prefix in MODEL_SETTING_PREFIXES:
            args += [len(prefix), prefix]
        out = {k: ("" if v is None else str(v))
               for k, v in con.execute(f"SELECT key, value FROM settings WHERE {where}", args)}
        if con.execute("SELECT 1 FROM settings WHERE key = 'llm_model_servers'").fetchone():
            try:
                row = con.execute(_SERVERS_WITHOUT_KEYS).fetchone()
            except sqlite3.Error:
                row = None                 # an unreadable list is not copied; the primary still is
            if row and row[0] and row[0] != "[]":
                import json
                rows = json.loads(row[0])
                for r in rows:
                    if isinstance(r.get("base_url"), str):
                        r["base_url"] = without_userinfo(r["base_url"])
                out["llm_model_servers"] = json.dumps(rows)
        for key in URL_SETTINGS:
            if out.get(key):
                out[key] = without_userinfo(out[key])
        return out
    finally:
        con.close()


def servers_with_keys(db: str | Path) -> list[str]:
    """The ids of the servers that had a key in the source: ids only. `"primary"` stands for the
    top-level `llm_api_key` (the first server's), read as a boolean."""
    con = connect_ro(db)
    try:
        if not _has_table(con, "settings"):
            return []
        try:
            ids = [str(r[0]) for r in con.execute(_SERVER_IDS_WITH_KEYS) if r[0]]
        except sqlite3.Error:
            ids = []
        if con.execute("SELECT 1 FROM settings WHERE key = 'llm_api_key' AND value IS NOT NULL "
                       "AND value != ''").fetchone():
            ids.append("primary")
        return list(dict.fromkeys(ids))
    finally:
        con.close()


def read_effort_calibration(path: str | Path, settings: dict[str, str]) -> dict[str, dict]:
    """The runner's measured effort levels (`<GLYPH_HOME>/effort_calibration.json`) for the servers
    `settings` seeds, keyed as the scratch's client looks them up: the seeded URL, credential-free,
    without a trailing slash. Without it every scratch starts measuring in the background on its
    first call, and that measurement shares the server with the run it is timing (2026-11-15: two
    streams decode at 29 tok/s each against 42 alone). Missing or unreadable reads as {}."""
    import json
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    urls = {without_userinfo(settings.get("llm_base_url") or "").rstrip("/")}
    try:
        servers = json.loads(settings.get("llm_model_servers") or "[]")
    except (ValueError, TypeError):
        servers = []
    for r in servers if isinstance(servers, list) else []:
        if isinstance(r, dict) and isinstance(r.get("base_url"), str):
            urls.add(without_userinfo(r["base_url"]).rstrip("/"))
    urls.discard("")
    out: dict[str, dict] = {}
    for k, entry in data.items():
        url, sep, model = str(k).partition("|")
        url = without_userinfo(url).rstrip("/")
        if sep and model and url in urls and isinstance(entry, dict):
            out[f"{url}|{model}"] = entry
    return out


def first_server_id(settings: dict[str, str]) -> str:
    """The id of the first (primary) server in `read_model_settings`' output, or "primary"."""
    import json
    try:
        rows = json.loads(settings.get("llm_model_servers") or "[]")
        if rows and isinstance(rows[0], dict) and rows[0].get("id"):
            return str(rows[0]["id"])
    except (ValueError, TypeError):
        pass
    return "primary"


def read_project(db: str | Path, ref: str) -> SourceProject:
    """A project by id or by exact name, with its parts. A name that matches more than one project
    is refused with the candidates' ids. Only the fields a benchmark needs are read — never its
    surfaces, preview URL, variables or secrets."""
    con = connect_ro(db)
    try:
        if not _has_table(con, "projects"):
            raise SourceError("the source database has no projects")
        cols = [c for c in _PROJECT_FIELDS if c in _columns(con, "projects")]
        select = ", ".join(cols)
        rows = con.execute(f"SELECT {select} FROM projects WHERE id = ?", (ref,)).fetchall()
        if not rows:
            rows = con.execute(f"SELECT {select} FROM projects WHERE name = ?", (ref,)).fetchall()
        if not rows:
            raise SourceError(f"no project with the id or name {ref!r}")
        if len(rows) > 1:
            ids = ", ".join(str(dict(zip(cols, r))["id"]) for r in rows)
            raise SourceError(f"{len(rows)} projects are named {ref!r}; name one by id: {ids}")
        p = dict(zip(cols, rows[0]))
        parts: list[SourcePart] = []
        if _has_table(con, "project_part"):
            pcols = [c for c in _PART_FIELDS if c in _columns(con, "project_part")]
            order = "created_at, rowid" if "created_at" in _columns(con, "project_part") else "rowid"
            for r in con.execute(f"SELECT {', '.join(pcols)} FROM project_part "
                                 f"WHERE project_id = ? ORDER BY {order}", (p["id"],)):
                d = dict(zip(pcols, r))
                parts.append(SourcePart(name=str(d.get("name") or ""),
                                        root_dir=str(d.get("root_dir") or ""),
                                        repo_slug=d.get("repo_slug") or None,
                                        kind=str(d.get("kind") or ""),
                                        is_default=bool(d.get("is_default"))))
        return SourceProject(name=str(p.get("name") or ""), role=str(p.get("role") or ""),
                             goal=str(p.get("goal") or ""),
                             reasoning_effort=str(p.get("reasoning_effort") or ""),
                             root_dir=str(p.get("root_dir") or ""), parts=parts)
    finally:
        con.close()
