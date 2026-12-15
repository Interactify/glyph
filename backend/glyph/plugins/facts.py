"""Gather a run's `RunFacts` — once per run, from what the run already knows.

The engine's `Engine.facts_and_registry` calls this once per run, and again to answer
`/api/plugins`'s listing for a session outside a run (`glyph.plugins`) — with the run-kind gating
`facts_and_registry` already applied to the registry and the disabled-tool/-skill sets it passes
in, so the two cannot disagree about a session's evidence. This function itself stays a pure,
narrower thing: every read here is local and side-effect free — the database, the knowledge store,
the filesystem for the Fennara launcher. Nothing here starts a process, touches the network, or
decides which tools a run's KIND blocks (that is `_run_kind_blocked_tools`, in the engine).
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from glyph.model_servers import main_spare_slots
from glyph.plugins.contract import RunFacts

#: The words a standing rule is given in — English and Danish (the person's own languages). Whole
#: words, any case: "nevertheless" and "rememberance" give no rule.
_RULE_WORDS = re.compile(r"\b(remember|always|never|from now on|husk|altid|aldrig|fremover|fra nu af)\b",
                         re.IGNORECASE)


def asks_for_rule(text: str) -> bool:
    """Does the person's message give a standing rule ("remember…", "always…", "never…", "from now
    on…", or the Danish "husk", "altid", "aldrig", "fremover", "fra nu af")? The memory plugin's
    evidence. A miss costs one `find_tool` call; a false positive the 113 tokens of `remember`."""
    return bool(_RULE_WORDS.search(text or ""))


#: The words a clip is asked for in — English and Danish. Whole words: "clipboard" and "klipklapper"
#: ask for nothing. "film" is left out: a film SCRIPT is writing, not rendering.
_VIDEO_WORDS = re.compile(r"\b(videos?|video\w+|clips?|klip(?:pet|pene|s)?|mp4)\b", re.IGNORECASE)


def _plain(text: str) -> str:
    return re.sub(r"[\s_-]+", " ", (text or "").lower()).strip()


def asks_for_video(text: str, model: str = "") -> bool:
    """Does the person's message ask for a clip — by the words above, or by naming the router's
    video `model` ("use minimax h3 to create this", 2026-11-11, said neither "video" nor "clip")?
    The model counts whole ("MiniMax-H3", "minimax h3") or by a long part of its name ("minimax");
    a short part alone never does ("h3" is a heading). The video plugin's evidence: a miss costs a
    `find_tool` call the model may never make, a false positive one tool schema."""
    t = text or ""
    if _VIDEO_WORDS.search(t):
        return True
    m = _plain(model)
    if not m:
        return False
    plain = f" {_plain(t)} "
    if f" {m} " in plain:
        return True
    return any(len(part) >= 5 and f" {part} " in plain for part in m.split())


#: A message is LARGE by its size, never its punctuation (the rule `looks_large` applies to a
#: leaf's acceptance counted "ok. thanks. bye." as three criteria, and missed a ten-item comma list).
_MIN_WORDS = 12        # under this, never large — whatever its shape
_MANY_WORDS = 60       # this long is large on length alone
_LIST_LINES = 3        # this many bullet or numbered lines
_LISTED_ITEMS = 4      # one sentence naming this many things, by commas and "and"/"og"
_WORD = re.compile(r"\w+(?:[-'’]\w+)*")
_LIST_LINE = re.compile(r"^\s*(?:[-*•+]|\d{1,3}[.)])\s+\S", re.MULTILINE)
_SENTENCE_END = re.compile(r"(?<=[.!?;])\s+|\n+")
_ITEM_SEP = re.compile(r"\s*,\s*|\s+(?:and|og)\s+", re.IGNORECASE)


def message_looks_large(text: str) -> bool:
    """Is the person's message a large task, by its SIZE — the delegation plugin's evidence. Large
    when it has 60 or more words, 3 or more list lines (bullets or numbers), or one sentence that
    lists 4 or more items separated by commas or "and"/"og". A message under 12 words never is:
    "ok. thanks. bye." and "Tak og farvel og god weekend" are small talk, not three parts."""
    t = text or ""
    words = len(_WORD.findall(t))
    if words < _MIN_WORDS:
        return False
    if words >= _MANY_WORDS or len(_LIST_LINE.findall(t)) >= _LIST_LINES:
        return True
    return any(len([i for i in _ITEM_SEP.split(s) if i.strip(" \t.!?;:")]) >= _LISTED_ITEMS
               for s in _SENTENCE_END.split(t))


async def count_parts(db, project_id: str) -> int:
    """How many repositories (parts) the project has. Failure-safe: a store that cannot answer is a
    project with no parts."""
    try:
        return len(await db.list_parts(project_id)) if project_id else 0
    except Exception:                                   # noqa: BLE001
        return 0


async def early_facts(db, *, project_id: str) -> RunFacts:
    """The evidence known before a run's registry exists — enough for `absent_when_off` plugins
    (`plugins.gated_off`). `Engine.facts_and_registry` reads it first, builds the registry without
    the tools it says are absent, and hands its `parts` on to `gather_run_facts` so the count is
    read once and the full facts carry the same number the gate used."""
    return RunFacts(project_id=project_id or "", parts=await count_parts(db, project_id),
                    has_root=await has_root_dir(db, project_id))


async def has_root_dir(db, project_id: str) -> bool:
    """Does the project have its own root dir? (A project made before parts existed may have one
    and no part row.) Failure-safe: a store that cannot answer is a project without one."""
    try:
        proj = await db.get_project(project_id) if project_id else None
    except Exception:                                   # noqa: BLE001
        return False
    return bool(((proj or {}).get("root_dir") or "").strip())


async def gather_run_facts(db, store, *, project_id: str, session: Mapping[str, Any] | None,
                           settings: Mapping[str, Any], engine: str, registry=None,
                           disabled_skills: Iterable[str] = (), disabled_tools: Iterable[str] = (),
                           session_id: str = "",
                           parts: int | None = None, has_root: bool | None = None,
                           task_text: str = "", spare_slots: int | None = None) -> RunFacts:
    """`engine` is engine_detect's answer for this run (the engine detects it with the task text);
    `registry` the run's own registry, whose tool names are evidence ("the tool is registered");
    `disabled_skills`/`disabled_tools` the project's own switched-off skills/tools — `disabled_tools`
    BEFORE engine or run-kind gating, so a plugin can tell "the project switched this off" apart
    from "it isn't registered for some other reason" (images/skills's probe cases). `settings` is
    read for the two booleans a plugin actually activates on (never stored raw — a secret like the
    GitHub bot token never becomes a value on the returned facts at all). `parts` the project's repository count when the caller
    already read it (`early_facts`); left out, it is read here. `task_text` the person's message,
    the memory plugin's evidence ("" outside a run: a listing reports memory inactive) and the
    delegation plugin's size (`message_looks_large`). `spare_slots` the run's live count when the
    caller knows its server; left out, the main server's (`main_spare_slots`), for a listing — a
    run replaces it with its own server's once that is known (`Engine._run`)."""
    session = session or {}
    kind = session.get("kind") or ""
    # Glyph's own built-in skills do not count — they are always there. Failure-safe: no store, none.
    off = set(disabled_skills)
    try:
        _user_skills = [s for s in store.list_skills() if s.tier != "builtin"]
        user_skills = any(s.name not in off for s in _user_skills)
        # A distinct reason from "none exist": the project HAS one, but every one is switched off.
        user_skill_disabled = any(s.name in off for s in _user_skills)
    except Exception:                                   # noqa: BLE001
        user_skills = False
        user_skill_disabled = False
    # The project's repositories — the same list the engine reads for the working-directory note.
    if parts is None:
        parts = await count_parts(db, project_id)
    if has_root is None:
        has_root = await has_root_dir(db, project_id)
    from glyph.plugins.godot.provision import fennara_launcher
    try:
        registered = frozenset(registry.names()) if registry is not None else frozenset()
    except Exception:                                   # noqa: BLE001 — a test double
        registered = frozenset()
    computer_ready, native_app, asks_computer = _computer_evidence(
        session.get("working_dir") or "", task_text)
    browser = await _browser_in_use(db, session_id)
    video_on = bool(settings.get("video_gen_enabled"))
    video_model = _video_model(settings) if video_on else ""
    return RunFacts(
        project_id=project_id or "",
        engine=engine or "",
        engine_backend=settings.get("godot_backend", "both"),
        work_dir=session.get("working_dir") or "",
        session_kind=kind,
        user_skills=user_skills,
        user_skill_disabled=user_skill_disabled,
        fennara_installed=bool(fennara_launcher()),
        registered=registered,
        disabled_tools=frozenset(disabled_tools),
        github_credential=bool(settings.get("github_bot_token") or settings.get("github_apps")),
        image_gen_on=bool(settings.get("image_gen_enabled")),
        video_gen_on=video_on,
        asks_video=video_on and asks_for_video(task_text, video_model),
        video_model=video_model,
        parts=parts,
        has_root=has_root,
        asks_rule=asks_for_rule(task_text),
        spare_slots=(main_spare_slots(settings) if spare_slots is None else spare_slots),
        large_task=message_looks_large(task_text),
        computer_ready=computer_ready,
        native_mac_app=native_app,
        asks_computer=asks_computer,
        browser_in_use=browser,
    )


def _video_model(settings: Mapping[str, Any]) -> str:
    """The router's video model as discovery last saw it — the cache only, never the network.
    Failure-safe: nothing seen is no name."""
    from glyph import model_servers
    from glyph.media import discovery
    try:
        return discovery.cached_model("video", model_servers.servers_from_settings(settings)) or ""
    except Exception:                                   # noqa: BLE001
        return ""


async def _browser_in_use(db, session_id: str) -> str:
    """The browser the person allowed in this conversation (computer.evidence). Failure-safe: a
    store that cannot answer is a conversation with none."""
    if not session_id:
        return ""
    from glyph.plugins.computer import evidence
    try:
        return evidence.browser_in_use(await db.get_tool_events_of(session_id, "computer"))
    except Exception:                                   # noqa: BLE001
        return ""


def _computer_evidence(work_dir: str, task_text: str) -> tuple[bool, bool, bool]:
    """(driver installed, project holds a native Mac app, message asks to operate one). Each read
    is local — a file-system check, a bounded walk of the working directory, the application
    folders' names (cached for a minute) — and a failure reads as False."""
    from glyph.plugins.computer import driver, evidence
    try:
        ready = driver.installed()
    except Exception:                                   # noqa: BLE001
        ready = False
    try:
        native = evidence.native_mac_app(work_dir)
    except Exception:                                   # noqa: BLE001
        native = False
    try:
        asks = evidence.asks_for_computer(task_text, evidence.installed_app_names())
    except Exception:                                   # noqa: BLE001
        asks = False
    return ready, native, asks
