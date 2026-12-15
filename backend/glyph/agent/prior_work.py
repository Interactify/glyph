"""What the earlier sub-tasks of this session already concluded, as a bounded text block.

A delegated sub-agent starts with fresh context on purpose — the parent conversation is noise it
does not need. But "fresh" was taken to mean "empty", and a real session paid for it: five
sub-tasks mapped four repositories, and the fifth was dispatched with the brief

    "5. COLLECT THE FINDINGS IN ONE REPORT: concrete recommendations, a prioritised to-do list…"

and nothing else. No findings were attached. Starting blank, it produced a report that put one
repository's dependencies under another's heading, quoted versions no file states, and cited a
line number past the end of the file — while the very sub-task before it had read those files
correctly.

So: siblings' conclusions travel forward, the parent's conversation still does not. Deterministic
and hard-capped, in the manner of `blueprint.orientation_block` and `knowledge/component_block` —
the caps matter here as much as anywhere, because this block is added to every sub-agent's system
text and a review can run a dozen sub-tasks.
"""
from __future__ import annotations

#: Never carry more than this many earlier sub-tasks, however many the session ran. The most
#: recent are the ones the current task follows on from.
MAX_ITEMS = 6

#: Whole-block ceiling. Callers scale it down for a small window (see `block_budget`).
MAX_CHARS = 6000


def block_budget(context_limit: int) -> int:
    """How much of a sub-agent's window this block may take: about 15%, never more than
    `MAX_CHARS`. A share rather than a constant, because the same 6,000 characters is a footnote
    in a 262k window and a third of an 8k one."""
    if context_limit <= 0:
        return MAX_CHARS
    return max(600, min(MAX_CHARS, int(context_limit * 4 * 0.15)))


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n…[cut after {limit:,} of {len(text):,} characters]"


def prior_work_block(rows: list[dict], *, current_id: str = "", exclude_ids=(),
                     max_chars: int = MAX_CHARS, max_items: int = MAX_ITEMS) -> str:
    """The finished sibling sub-tasks of one session, oldest first. Empty string when there are
    none — an empty heading reads as "nothing was found", which is a different claim.

    `exclude_ids`: rows left out — a plan leaf on a branch is not told what a sibling found whose
    work did not land in its checkout (parallel C3)."""
    skip = set(exclude_ids or ())
    done = [r for r in (rows or [])
            if str(r.get("id") or "") != current_id
            and str(r.get("id") or "") not in skip
            and str(r.get("status") or "") == "done"
            and str(r.get("result") or "").strip()]
    if not done:
        return ""
    done = done[-max_items:]
    per_item = max(200, max_chars // max(1, len(done)))

    parts: list[str] = []
    spent = 0
    # Fill from the most recent backwards — when the budget runs out it is the oldest sub-task
    # that is dropped, not the one this task most likely follows from.
    for row in reversed(done):
        task = _clip(str(row.get("task") or "").strip().splitlines()[0] if row.get("task") else "", 160)
        body = _clip(str(row.get("result") or ""), per_item)
        entry = f"### Earlier sub-task: {task}\n{body}"
        if spent + len(entry) > max_chars and parts:
            break
        parts.append(entry)
        spent += len(entry)
    parts.reverse()

    return (
        "## What the earlier sub-tasks of this session found\n"
        "These are the conclusions of sub-tasks that ran before yours, in this same session. They "
        "are your material — do not go and rediscover them from scratch, and do not leave them out "
        "of a summary.\n"
        "They are also not evidence. Before you restate a version number, a dependency, a path or "
        "a line number from them, open the file and confirm it. A fact from one repository put "
        "under another repository's heading is the exact mistake this block exists to prevent.\n\n"
        + "\n\n".join(parts)
    )
