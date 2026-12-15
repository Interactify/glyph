"""Context compression. Summarise older conversation turns into a
compact summary so long sessions don't blow the context window. Runs on the
utility model (it's a summarisation job). Triggered automatically over a
threshold, or manually via /compress.
"""
from __future__ import annotations

import uuid

SUMMARY_PROMPT = (
    "Summarise the following conversation between a user and their AI employee. "
    "Be concise but preserve everything needed to continue the work: facts, decisions, "
    "file paths, identifiers, and open threads. Output only the summary."
)


def needs_compression(used_tokens: int, limit: int, threshold: float = 0.8) -> bool:
    return limit > 0 and used_tokens >= threshold * limit


TITLE_PROMPT = (
    "Give a very short topic title (3-5 words) for a work session that begins with the "
    "user's instruction below. Output only the title — no quotes, no punctuation at the end."
)


async def make_title(text: str, llm) -> str:
    turn = await llm.complete(
        [{"role": "system", "content": TITLE_PROMPT},
         {"role": "user", "content": text[:500]}],
        [], None,
    )
    return turn.content.strip().strip('"').strip().rstrip(".")[:60]


async def summarize(messages: list[dict], llm, role: str = "") -> str:
    system = f"{role}\n\n{SUMMARY_PROMPT}" if (role or "").strip() else SUMMARY_PROMPT
    convo = [{"role": "system", "content": system}] + messages
    turn = await llm.complete(convo, [], None)
    return turn.content.strip()


async def compress_session(db, session_id: str, llm, keep_recent: int = 4, role: str = "") -> str | None:
    """Fold older turns (and any prior summary) into a single summary message,
    keeping the most recent `keep_recent` user/assistant turns. Returns the new
    summary, or None if there was nothing to compress."""
    msgs = [m for m in await db.get_messages(session_id) if not m.get("folded")]
    summaries = [m for m in msgs if m["role"] == "summary"]
    # Same exclusion as _build_history: folding a sub-agent's report into the summary would put it
    # back into the orchestrator's context by another route.
    convo = [m for m in msgs if m["role"] in ("user", "assistant") and not m.get("delegation_id")]
    if len(convo) <= keep_recent:
        # Even a short chat can carry hundreds of KB of tool outputs in `session_context`;
        # drop that snapshot when compression is requested so the next turn starts clean.
        forget = getattr(db, "delete_session_context", None)
        if forget is not None:
            await forget(session_id)
        return None

    old, _recent = convo[:-keep_recent], convo[-keep_recent:]
    to_summarize = (
        [{"role": "system", "content": "Earlier summary: " + s["content"]} for s in summaries]
        + [{"role": m["role"], "content": m["content"]} for m in old]
    )
    summary = await summarize(to_summarize, llm, role=role)

    # Folded, not deleted: the person keeps every row they can read; only the prompt leaves them out.
    fold = getattr(db, "fold_messages", None)
    if fold is not None:
        await fold([m["id"] for m in old + summaries])
    else:
        for m in old + summaries:
            await db.delete_message(m["id"])
    await db.add_message(uuid.uuid4().hex, session_id, "summary", summary)
    # The rows are folded now; a carried snapshot (agent/carried.py) would still hand the model what
    # they said, so a compression asked for by hand would change nothing it is given.
    forget = getattr(db, "delete_session_context", None)
    if forget is not None:
        await forget(session_id)
    return summary
