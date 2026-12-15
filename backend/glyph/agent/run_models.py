"""Which models one run uses — the only module that reads the role settings.

A conversation may choose its own model (`sessions.model`, a qualified ``"<server>::<model>"``).
The choice replaces the roles that DO the work: the agent (and its coordinator), decomposition and
execution. Verification, the second opinion, escalation and utility stay as Settings define them:
a check by a different model, a stronger model when stuck and a cheap bookkeeper are the safety net,
and a conversation that says "use Qwen" means the work is done by Qwen, not the judging.

Before this there was no choke point: sub-agents read `config.EXECUTION_MODEL`, plan leaves and the
verifier read their roles off the settings dict, each where it stood. A choice made in one place
would have been honoured by some of them. The engine resolves `RunModels` once at run start and
every site reads it (tests/backend/test_session_model_engine.py guards that by AST).

Field values keep the settings' meaning: "" is "not set — use the run's own client", exactly as
each site treated an empty role before.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Mapping

from glyph import config
from glyph import model_servers as _ms


#: Sentinel for `sessions.worker_model`: explicitly match the conversation's main model,
#: even when Settings defines a separate `execution_model`.
WORKER_SAME = "same"


@dataclass(frozen=True)
class RunModels:
    main: str
    decomposition: str
    execution: str
    escalation: str
    verification: str
    utility: str
    chosen: bool
    fallback_note: str = ""   # set when the chosen model was unavailable and Settings were used
    fallback_reason: str = ""  # why: "not listed" or "unreachable" (availability's words)
    window: int = 0           # the main model's listed context window; 0 = unknown
    worker_chosen: bool = False  # True when `sessions.worker_model` explicitly chose execution
    worker_fallback_note: str = ""  # set when chosen worker_model was unavailable


#: A model is "large" (no strict grammar, deeper compaction, no large-leaf split)
#: from this window up.
LARGE_WINDOW = 200_000


def large_tier(window: int | None) -> bool:
    """Whether a model behaves as a large-context model: its window, as the server lists it. An
    unknown window (0) is the small tier — the safe side for a model nobody has measured."""
    return int(window or 0) >= LARGE_WINDOW


def settings_models(session: Mapping, settings: Mapping) -> tuple[str, str]:
    """(main, utility) as Settings decide them. With model_routing on, the session's category picks
    the main model; single-model mode puts every role on the one model, except a utility model
    explicitly placed on another server."""
    main = str(settings.get("model") or "")
    if settings.get("single_model"):
        util = str(settings.get("utility_model") or "")
        return main, (util if _ms.honoured_role(util, settings) else main)
    if settings.get("model_routing", True):
        cat = (session or {}).get("category")
        main = next((c["model"] for c in settings.get("categories", []) or []
                     if c.get("name") == cat and c.get("model")), None) or main
    return main, str(settings.get("utility_model") or "") or main


def availability(listing: Iterable[_ms.ServerModels] | None) -> Callable[[str], str]:
    """A sync check over one chat listing: "" when `ref` is usable, else "not listed" or
    "unreachable". `None` (the listing itself did not answer in time) reads as unreachable."""
    rows = list(listing) if listing is not None else None

    def check(ref: str) -> str:
        if rows is None:
            return "unreachable"
        sid, model = _ms.split_ref(ref or "")
        servers = [s for s in rows if sid is None or s.id == sid]
        if any(model in {m.id for m in s.models} for s in servers):
            return ""
        if servers and all(not s.reachable for s in servers):
            return "unreachable"
        return "not listed"
    return check


def fallback_note(chosen: str, used: str, settings: Mapping, reason: str = "not listed") -> str:
    """Names the chosen model's own server and the model the run really used; when that is not
    known (no main model configured) it says Settings alone. A server that did not answer is said
    to be unreachable — "not available" would send the person looking for a missing model."""
    sid, model = _ms.split_ref(chosen)
    names = {s.id: s.name for s in _ms.servers_from_settings(settings)}
    server = names.get(sid or "", sid or "") or "its server"
    ran_on = f"{_ms.plain(used)} (Settings)" if used else "the Settings model"
    if reason == "unreachable":
        return f"could not reach {server} — this message ran on {ran_on}."
    return f"{model} is not available on {server} — this message ran on {ran_on}."


def run_models(session: dict, settings: dict, *, available: Callable[[str], str] = lambda ref: "",
               resolve: Callable[[dict], tuple] | None = None, window: int = 0) -> RunModels:
    """`available(ref)` returns "" when usable, else a reason ("not listed" / "unreachable").

    `resolve` is the engine's injected `model_resolver` (session → (main, utility)); without one,
    `settings_models` decides. Either way it is only consulted for the roles a choice does not fix.
    `window` is the chosen model's listed context window, kept only when the choice stands; for a
    run that follows Settings the caller reads the Settings main model's own (engine).
    """
    session = session or {}
    settings = settings or {}
    if resolve is not None:
        main, util = resolve(session)
    else:
        main, util = settings_models(session, settings)
    main, util = main or "", util or ""
    execution = str(settings.get("execution_model") or config.EXECUTION_MODEL or "")
    decomposition = str(settings.get("decomposition_model") or "")
    escalation = str(settings.get("escalation_model") or "")
    verification = str(settings.get("verification_model") or "")

    chosen = str(session.get("model") or "")
    reason = available(chosen) if chosen else ""
    worker_raw = str(session.get("worker_model") or "")

    # Effective main/decomposition when session.model is chosen vs falling back to Settings.
    main_note = ""
    main_reason = ""
    if chosen and reason:
        main_note = fallback_note(chosen, main or str(settings.get("model") or ""), settings, reason)
        main_reason = reason
        eff_main = main
        eff_decomp = decomposition
        eff_chosen = False
        eff_verif = verification
        eff_window = 0
    elif chosen:
        eff_main = chosen
        eff_decomp = chosen
        eff_chosen = True
        # An unset verification role means "the main model": the SETTINGS main here, so the judge of
        # the chosen model's work is not silently that same model.
        eff_verif = verification or main
        eff_window = int(window or 0)
    else:
        eff_main = main
        eff_decomp = decomposition
        eff_chosen = False
        eff_verif = verification
        eff_window = 0

    # Resolve worker/execution model (Option 1A):
    # - `worker_model == "same"` → always match the conversation's main model.
    # - `worker_model == "<server>::<model>"` → explicit worker model (checked for availability).
    # - `worker_model == ""` (Follow Settings) → use Settings' execution_model when configured and
    #   honoured (not collapsed by single_model); otherwise inherit the conversation's main model.
    honoured_settings_exec = bool(execution) and _ms.honoured_role(execution, settings)
    default_exec = execution if honoured_settings_exec else (eff_main if eff_chosen else execution)

    worker_chosen = False
    worker_note = ""
    if worker_raw == WORKER_SAME:
        eff_exec = eff_main
        worker_chosen = eff_chosen
    elif worker_raw:
        w_reason = available(worker_raw)
        if w_reason:
            worker_note = fallback_note(worker_raw, default_exec or eff_main, settings, w_reason)
            eff_exec = default_exec
        else:
            eff_exec = worker_raw
            worker_chosen = True
    else:
        eff_exec = default_exec

    return RunModels(eff_main, eff_decomp, eff_exec, escalation, eff_verif, util, eff_chosen,
                     main_note, main_reason, window=eff_window,
                     worker_chosen=worker_chosen, worker_fallback_note=worker_note)
