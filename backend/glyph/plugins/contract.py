"""The one contract for a capability that is not the kernel (docs/harness.md, "Behaviours and plugins").

A plugin says what it is (`name`, `purpose`), the evidence that makes it exist (`needs` — never
only a switch, and never free text: each condition is a named, callable check, so `active_when`
(all pass) and `why_inactive` (the first that fails) cannot disagree about what the evidence says),
what it brings to a run (`tools` exposed before the first turn, `contributors` to the system prompt,
`verifier_tools` for a judge of the work), which tools it owns that stay one `find_tool` away
(`on_request`), and when not to have it (`avoid_when`). Its `price` is what it costs per turn while
active, in the same chars/4 estimate as the context bill.

Law 8: "off" means absent. An inactive plugin adds no schema and no prompt text; with every plugin
inactive a plain run is the kernel core and nothing else (tests/backend/test_plugins.py).

What a run IS (review, explore, findings, diagnose, a GitHub dispatch, plan mode) is not a plugin —
those are run kinds and their rules stay in the engine. A plugin is a thing Glyph can do.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

#: Where in a run's system prompt a plugin's words go, in prompt order. A slot is a position the
#: engine's composition already had before plugins were declared — each plugin speaks exactly where
#: its inline code used to, so moving the rules changed no prompt:
#: - after_role: right after the project's role, before the charter (the engine hint, Fennara)
#: - after_workdir: after where the run works and any plan-mode instruction (the code_search hint)
#: - after_research_note: after the deep-research note (the skills hint)
#: - after_run_directives: after the plan phase / chosen skill
SLOTS = ("after_role", "after_workdir", "after_research_note", "after_run_directives")


@dataclass(frozen=True)
class RunFacts:
    """The evidence one run is composed from — gathered once per run (`plugins.facts`).

    Only derived booleans and names, never a raw settings dict: equality then means what activation
    itself reads (two runs with the same evidence are the same facts, whatever else the project's
    settings hold), and a secret (the GitHub bot token) is never a value carried on the object at
    all, so it cannot leak through a repr or a listing by forgetting to mark a field."""
    project_id: str = ""
    engine: str = ""                 # engine_detect's result ("" = none)
    engine_backend: str = ""         # the godot_backend setting
    work_dir: str = ""               # the session's working directory ("" = none chosen)
    session_kind: str = ""
    user_skills: bool = False        # a non-built-in, not-switched-off skill the project has exists
    user_skill_disabled: bool = False   # ...exists but every one is switched off (a distinct reason)
    fennara_installed: bool = False
    registered: frozenset[str] = frozenset()   # tool names the run's registry holds, shown or not
    disabled_tools: frozenset[str] = frozenset()   # the PROJECT's own tool toggles (not engine gating)
    github_credential: bool = False  # a GitHub bot token is configured
    image_gen_on: bool = False       # image generation is turned on (settings, not installed/registered)
    video_gen_on: bool = False       # video generation is turned on (settings, not discovered/registered)
    asks_video: bool = False         # the person's message asks for a clip or names the video model (facts.asks_for_video)
    video_model: str = ""            # the router's video model as discovery last saw it ("" = not seen)
    parts: int = 0                   # how many repositories (parts) the project has
    has_root: bool = False           # the project has its own root dir (a repository with no part row)
    asks_rule: bool = False          # the person's message gives a standing rule (facts.asks_for_rule)
    spare_slots: int = 0             # sub-agents the run's model server could run at once now (model_servers.spare_slots)
    large_task: bool = False         # the person's message is large by its size (facts.message_looks_large)
    computer_ready: bool = False     # Cua Driver is installed on a Mac that can run it (computer.driver)
    native_mac_app: bool = False     # the working directory holds a native Mac app (computer.evidence)
    asks_computer: bool = False      # the person's message asks to operate a Mac app (computer.evidence)
    browser_in_use: str = ""         # the browser the person let `computer` open in this conversation (computer.evidence)


def _none(*_a) -> list:
    return []


@dataclass(frozen=True)
class Plugin:
    name: str
    purpose: str
    avoid_when: str
    #: The evidence, as named checks in the order they are judged: (why-not text, check). A plugin
    #: is active when every check passes; `why_inactive` is the first failing one's own text — the
    #: same declaration answers both questions, so they cannot disagree (the bug this replaced: a
    #: reason worded from `active_when`'s combined condition, by hand, drifted from what actually
    #: made it false). The why-not text may be a function of the facts when the reason is a count
    #: the facts carry ("the project has 1 repository…") — still the same entry as its check.
    needs: tuple[tuple[str | Callable[["RunFacts"], str], Callable[["RunFacts"], bool]], ...]
    tools: Callable[[Any, "RunFacts"], list[str]]                  # (registry, facts) -> tool names
    contributors: Callable[["RunFacts"], list[tuple[str, str]]] = _none   # (contributor name, text)
    verifier_tools: Callable[[Any, "RunFacts"], list[str]] = _none
    slot: str | None = None              # where its contributors go (SLOTS); None = it has no words
    on_request: tuple[str, ...] = ()     # tools it owns that are one `find_tool` away, not exposed
    #: Off means absent for its on-request tools too: while inactive they are not registered at all,
    #: so `find_tool` neither lists nor loads them. Decided BEFORE the registry is built, from
    #: `early_facts` — so such a plugin's `needs` may read only `project_id`, `parts` and `has_root`.
    absent_when_off: bool = False
    #: Its tools are shown to a top-level run only, never to a sub-agent, plan leaf or research
    #: sub-question (`evidence_tools(..., top_level=False)`).
    top_level_only: bool = False

    def active_when(self, facts: RunFacts) -> bool:
        return all(check(facts) for _why, check in self.needs)

    def why_inactive(self, facts: RunFacts) -> str:
        """The first check `facts` fails, in its own words; '' when every check passes."""
        for why, check in self.needs:
            if not check(facts):
                return why(facts) if callable(why) else why
        return ""


def declared() -> tuple[Plugin, ...]:
    """Every declared plugin, read live from the declarations (not a copy taken at import) — what
    a listing of the plugins shows."""
    from glyph.plugins import builtin      # at call time: builtin imports this module
    return tuple(builtin.PLUGINS)


def _declared(plugins):
    return plugins if plugins is not None else declared()


def active(facts: RunFacts, plugins=None) -> list[Plugin]:
    """The plugins this run's evidence says exist, in declaration order."""
    return [p for p in _declared(plugins) if p.active_when(facts)]


def gated_off(facts: RunFacts, plugins=None) -> set[str]:
    """The on-request tools that are absent under `facts`: those of every inactive plugin that
    declares `absent_when_off`. The engine adds them to the run's disabled tools, so the main
    registry and every sub-agent registry are built without them."""
    return {t for p in _declared(plugins) if p.absent_when_off and not p.active_when(facts)
            for t in p.on_request}


def evidence_tools(registry, facts: RunFacts, *, verifier: bool = False, top_level: bool = True,
                   plugins=None) -> list[str]:
    """The tools the active plugins bring to `registry` before its first turn (each once). A name
    the registry does not hold — a tool the project disabled — is simply not shown. `top_level`
    False (a sub-agent's registry) leaves out the `top_level_only` plugins."""
    names: list[str] = []
    for p in active(facts, plugins):
        if p.top_level_only and not top_level:
            continue
        names += (p.verifier_tools if verifier else p.tools)(registry, facts)
    return list(dict.fromkeys(names))


def contributors(facts: RunFacts, slot: str | None = None, plugins=None) -> list[tuple[str, str]]:
    """The active plugins' prompt contributors — those of one `slot`, or all of them in slot order."""
    if slot is None:
        return [c for s in SLOTS for c in contributors(facts, s, plugins)]
    out: list[tuple[str, str]] = []
    for p in active(facts, plugins):
        if p.slot == slot:
            out += [(n, t) for n, t in p.contributors(facts) if t and t.strip()]
    return out


def price(plugin: Plugin, registry, facts: RunFacts) -> int:
    """Tokens per turn this plugin costs under `facts`, in the bill's chars/4 estimate: the schemas
    of the tools it exposes, PLUS the schema of any OTHER tool its own words cite — the loop exposes
    a tool the run's text names (`agent.manifest.cited_tools`, applied to everything a run is told),
    so a plugin whose hint sends the model to a tool it does not itself list in `tools()` (the
    non-Godot engine hint cites `skills`) still pays for that schema in a real run, and the price
    said so here. A name already in TOP_LEVEL_CORE is never added — the kernel pays for it either
    way, not this plugin. Zero while inactive (law 8): the early return below, and the words
    themselves come from the module `contributors()`, which already filters by `active()`."""
    if not plugin.active_when(facts):
        return 0
    from glyph.agent.engine import TOP_LEVEL_CORE
    from glyph.agent.manifest import cited_tools

    priced: set[str] = set()
    schemas = 0
    for name in dict.fromkeys(plugin.tools(registry, facts)):
        tool = registry.get(name) if registry is not None else None
        if tool is not None and name not in priced:
            schemas += len(json.dumps(tool.json_schema())) // 4
            priced.add(name)
    words_pairs = contributors(facts, plugin.slot, plugins=(plugin,))
    words = sum(len(t) // 4 for _n, t in words_pairs)
    text = "\n\n".join(t for _n, t in words_pairs)
    if registry is not None and text:
        for name in cited_tools(text, registry):
            if name in priced or name in TOP_LEVEL_CORE:
                continue
            tool = registry.get(name)
            if tool is not None:
                schemas += len(json.dumps(tool.json_schema())) // 4
                priced.add(name)
    return schemas + words
