"""The single source of the project-context preamble injected into every agent and
sub-agent, so a delegated builder/researcher has the same facts the orchestrator does."""
from __future__ import annotations

_BRIEF_HEADER = (
    "PROJECT BRIEF — authoritative facts for this task. Build from THESE. NEVER invent "
    "placeholder names, addresses, prices, or team members; if you're missing a fact, use the brief "
    "or ask, rather than making something up."
)


def add_project_context(manifest, store, brief: str, disabled_skills=None, budget: int = 0) -> None:
    """Add durable memory as `memory` and the authoritative session brief as `brief` — two rows of
    the run's bill rather than one opaque preamble, so each can say what it costs. Empty parts add
    nothing (Manifest.add drops them). `budget`: the run's token budget; memory takes its share of it
    (knowledge/store.memory_chars), never less than the small-window floor."""
    from glyph.knowledge.store import memory_chars
    memory = ""
    if store is not None:
        try:
            memory = store.render_context(disabled_skills or set(), max_chars=memory_chars(budget)) or ""
        except Exception:
            memory = ""
    manifest.add("memory", memory)
    if (brief or "").strip():
        manifest.add("brief", f"{_BRIEF_HEADER}\n\n{brief.strip()}")


def project_context_block(role: str, store, brief: str, disabled_skills=None) -> str:
    """Compose project role + durable memory + the authoritative session brief into one
    preamble, for the callers that still want one string. Empty parts are omitted."""
    from glyph.agent.manifest import Manifest
    m = Manifest()
    m.add("project_role", role or "")
    add_project_context(m, store, brief, disabled_skills)
    return m.render()
