"""Pull every concrete requirement out of what the person wrote — and keep only the ones they said.

One bounded model call. It runs outside run_agent's step accounting, and an unbounded call there is
how runs stall silently, hence wait_for. Every candidate taken from a message must quote it; the
quote is checked in code (requirements.quote_in) and a candidate whose quote is not in any message
is dropped and counted. Every failure is an empty result with a reason — the interview then starts
from scratch, which is the old behaviour, never a broken run."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field

from glyph.knowledge.requirements import KINDS, quote_in
from glyph.agent.offclock import bounded

EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {"requirements": {"type": "array", "items": {
        "type": "object",
        "properties": {"area": {"type": "string"}, "text": {"type": "string"},
                       "kind": {"type": "string", "enum": list(KINDS)},
                       "quote": {"type": "string"},
                       "done_nodes": {"type": "array", "items": {"type": "string"}}},
        "required": ["area", "text", "kind", "quote"]}}},
    "required": ["requirements"],
}

_INSTRUCTION = """You extract a project's requirements from what its owner wrote. The text may be \
in any language; write "area" and "text" in the same language as the owner.

List EVERY concrete thing the owner asks for, however small: each feature, each quality goal \
("AAA look", "smooth"), each constraint ("runs locally", "only on the NVIDIA machine"). Split \
compound sentences into one requirement each. Group them into areas (e.g. Units, Buildings, \
Graphics, Sound, World map, Tools).

For each: "kind" is feature (something it must do/have), quality (how good/how it must look or \
feel) or constraint (a limit on how it is built). "quote" is the owner's EXACT words it comes from, \
copied character for character — never paraphrase, never translate. A requirement you cannot quote \
must be left out.

Answer with JSON only: {"requirements": [{"area", "text", "kind", "quote"}]}"""

_REST = """

The project is already partly built. Its existing tasks are listed below. For each requirement, \
add "done_nodes": the ids of tasks marked done that already deliver it ([] if none)."""


@dataclass
class ExtractResult:
    candidates: list[dict] = field(default_factory=list)
    rejected: int = 0
    failed: str = ""
    truncated: int = 0


def _prompt(messages: list[str], brief: str, nodes) -> tuple[str, int]:
    """Build prompt, selecting whole messages: keep FIRST, then add from most recent backwards.

    Returns (prompt_string, truncated_count).
    """
    parts = [_INSTRUCTION + (_REST if nodes else "")]

    # Select whole messages: always keep first, add from most recent backwards until budget exceeded
    budget = 24000
    separator = "\n\n---\n\n"
    included_indices = set()
    selected_msgs = []
    used = 0
    truncated = 0

    if messages:
        # Always include the first message (states the project)
        first_msg = messages[0].strip()
        first_len = len(first_msg)
        if first_len <= budget:
            included_indices.add(0)
            selected_msgs.append((0, first_msg))
            used = first_len
        else:
            # First message alone exceeds budget: truncate it and mark as truncated
            included_indices.add(0)
            selected_msgs.append((0, first_msg[:budget]))
            used = budget
            truncated = 1

        # Add messages from most recent backwards until budget exceeded
        for idx in range(len(messages) - 1, 0, -1):
            if idx in included_indices:
                continue
            msg = messages[idx].strip()
            msg_len = len(msg)
            sep_len = len(separator) if selected_msgs else 0  # separator before this message

            if used + sep_len + msg_len <= budget:
                included_indices.add(idx)
                selected_msgs.append((idx, msg))
                used += sep_len + msg_len
            else:
                # This message wouldn't fit; count it as truncated
                truncated += 1

        # Sort by original index order to emit chronologically
        selected_msgs.sort(key=lambda x: x[0])
        msg_texts = [m[1] for m in selected_msgs]
        msg_block = separator.join(msg_texts)
    else:
        msg_block = ""

    parts.append("<owner_messages>\n" + msg_block + "\n</owner_messages>")
    if brief:
        parts.append(f"<brief>\n{brief[:4000]}\n</brief>")
    if nodes:
        rows = [f"- {n.id} [{n.status}] {n.title}" for n in nodes][:200]
        parts.append("<existing_tasks>\n" + "\n".join(rows) + "\n</existing_tasks>")

    return "\n\n".join(parts), truncated


async def extract_requirements(llm, messages: list[str], *, brief: str = "", nodes=None,
                               timeout: float = 600.0) -> ExtractResult:
    """`timeout` bounds a hung server, not a slow one. Measured against a real reasoning model
    (GLM-5.3-Flash) on a real 2193-character RTS message: with the caller's thinking left on, the
    call timed out at the old 180s bound (0 candidates, silent fallback to "could not pre-fill");
    with thinking off it took 48s for 38 candidates, 0 rejected. This is a mechanical read-and-cite
    job — chain-of-thought buys it nothing and costs the timeout — so callers should pass a client
    with thinking off (see Engine._prepare_ledger). 600s leaves headroom on a call made once per
    project, without waiting forever on a truly hung server."""
    msgs = [m for m in (messages or []) if (m or "").strip()]
    if not msgs:
        return ExtractResult(failed="no messages")

    prompt_text, truncated = _prompt(msgs, brief, nodes)

    try:
        async with bounded(timeout):         # not counting a wait at the video gate
            turn = await llm.complete([{"role": "user", "content": prompt_text}], [],
                                      response_schema=EXTRACT_SCHEMA)
    except asyncio.TimeoutError:
        return ExtractResult(truncated=truncated, failed="timed out")
    except Exception as exc:                                  # noqa: BLE001 — never raise into the run
        return ExtractResult(truncated=truncated, failed=f"model error: {type(exc).__name__}")
    text = (getattr(turn, "content", "") or "").strip()
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start:end + 1]) if start != -1 and end > start else None
    except ValueError:
        data = None
    items = data.get("requirements") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return ExtractResult(truncated=truncated, failed="no usable answer")
    done = {n.id for n in (nodes or []) if getattr(n, "status", "") == "done"}
    out, rejected = [], 0
    for it in items:
        if not isinstance(it, dict):
            continue
        quote = str(it.get("quote") or "").strip()
        if not quote_in(quote, msgs):
            rejected += 1
            continue
        kind = it.get("kind") if it.get("kind") in KINDS else "feature"
        # done_nodes: accept only lists; anything else becomes []
        done_nodes_raw = it.get("done_nodes")
        if isinstance(done_nodes_raw, list):
            done_nodes = [str(x) for x in done_nodes_raw if str(x) in done]
        else:
            done_nodes = []
        out.append({"area": str(it.get("area") or "General").strip() or "General",
                    "text": str(it.get("text") or "").strip() or quote,
                    "kind": kind, "quote": quote,
                    "done_nodes": done_nodes})
    if not out:
        return ExtractResult(truncated=truncated, rejected=rejected, failed="no requirement could be verified against your messages")
    return ExtractResult(candidates=out, rejected=rejected, truncated=truncated)
