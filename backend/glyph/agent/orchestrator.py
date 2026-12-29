"""Orchestrates one task end-to-end: inject what the employee has learned →
run the task → return the transcript (reflection now runs in the background,
scheduled by the Engine after the task is marked done).
"""
from __future__ import annotations

from glyph.agent.loop import run_agent
from glyph.agent.manifest import Manifest
from glyph.knowledge.store import KnowledgeStore
from glyph.tools.base import ToolRegistry


async def run_task(task: str, llm, registry: ToolRegistry, store: KnowledgeStore,
                   emit, *, role: str = "", brief: str = "", max_steps: int = 25,
                   history: list[dict] | None = None, context_limit: int = 8192,
                   model: str = "", should_stop=None,
                   think: bool = True,
                   disabled_skills: set[str] | None = None,
                   verify_before_done: bool = True,
                   verifier=None, on_verify_escalate=None,
                   persist_calib=None, record_turn=None, on_context_overflow=None, on_model_answered=None,
                   large_model: bool = False,
                   push_when_asking: bool = True,
                   read_only_intent: bool = False,
                   attachments: dict | None = None,
                   classify_ending=None,
                   manifest: Manifest | None = None,
                   inbox=None,
                   context_budget: int | None = None,
                   plan_continue=None) -> list[dict]:
    # The run's prompt: the caller's named contributors (the engine's project role and everything
    # it composed after it), or just `role` as `project_role` for a caller without a manifest —
    # then durable memory and the session brief, each under its own name. A copy, so the caller's
    # manifest is not changed by this run's additions.
    from glyph.agent.context import add_project_context
    _manifest = Manifest()
    if manifest is None:
        _manifest.add("project_role", role)
    else:
        for _c in manifest.contributors():
            _manifest.add(_c.name, _c.text)
    from glyph.knowledge.store import memory_chars
    _mem_budget = context_budget or context_limit
    add_project_context(_manifest, store, brief, disabled_skills or set(), budget=_mem_budget)
    # Surface durable memory in play for this run. Skills are NOT pre-listed here — they're
    # loaded on demand via the 'skills' tool, which emits its own KnowledgeUsed when one loads.
    from glyph.agent import events as ev
    # What the run is actually carrying, not what the store holds: the cap in context_facts means
    # those are different numbers, and the person only ever sees this one.
    in_play, _total = store.context_facts(memory_chars(_mem_budget))
    if in_play:
        emit(ev.KnowledgeUsed(skills=[], memory=len(in_play)))
    transcript = await run_agent(
        task, llm, registry, emit, max_steps=max_steps, manifest=_manifest,
        history=history, context_limit=context_limit, model=model, should_stop=should_stop,
        think=think, verify_before_done=verify_before_done, verifier=verifier,
        on_verify_escalate=on_verify_escalate, persist_calib=persist_calib, record_turn=record_turn,
        on_context_overflow=on_context_overflow, on_model_answered=on_model_answered,
        large_model=large_model, push_when_asking=push_when_asking,
        read_only_intent=read_only_intent, attachments=attachments,
        classify_ending=classify_ending, inbox=inbox, context_budget=context_budget,
        plan_continue=plan_continue,
    )
    return transcript
