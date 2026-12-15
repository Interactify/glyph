"""The run's own answers among a session's message rows.

A session's `messages` table holds more than the conversation's own words: a sub-agent's final
message is persisted on the parent session too, stamped with its `delegation_id`, and UI-only rows
(`thought`, `note`, `learned`) sit alongside. A reader that wants "what the run answered" — an
initiative's summary, a client's transcript — and takes the last
`assistant` row without looking at the stamp picks up whatever sub-agent or judge spoke last.
"""
from __future__ import annotations


def is_own_answer(m: dict, *, nonempty: bool = True) -> bool:
    """An `assistant` row the run itself wrote — not a sub-agent's — and, with `nonempty`, one
    that says something."""
    return (m.get("role") == "assistant" and not m.get("delegation_id")
            and (not nonempty or bool((m.get("content") or "").strip())))


def last_own_answer(messages: list[dict], *, after_seq: int | None = None,
                    nonempty: bool = True) -> dict | None:
    """The newest own answer, optionally only one written after `after_seq`."""
    for m in reversed(messages or []):
        if (is_own_answer(m, nonempty=nonempty)
                and (after_seq is None or (m.get("seq") or 0) > after_seq)):
            return m
    return None
