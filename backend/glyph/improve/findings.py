"""Turn a review that happened in chat into items on the Improve board.

`propose_improvements` gave the agent a write path, but reaching for it is a choice it makes
mid-run, and in the session that prompted this work it did not: a four-repo review produced eight
screens of prose, a prioritised to-do list and a closing "which part shall I start with?" — and
nothing on the board. The findings died in the transcript, which is the exact failure the tool was
built to end.

So the user gets a button instead of a hope. It dispatches a read-only run whose whole job is to
re-read the answers already given, check each claim against the files, and file what survives. The
checking is not optional politeness: the same review put three of one repository's dependencies
under another repository's heading, so a run that transcribed the prose faithfully would fill the
board with work nobody can do.

Mirrors `dispatch_explore_run`: create_session with the gating kind, set the working directory,
enqueue the directive.
"""
from __future__ import annotations

import uuid

#: An answer shorter than this cannot hold a review. Offering the button on "yes, that's right"
#: would mean spending a run to discover there was nothing to file.
MIN_REPORT_CHARS = 800

#: How much of the conversation's own answers to hand back. Generous — this run's entire job is to
#: read them — but bounded, because a long session's transcript would otherwise fill the window
#: before any file could be opened.
MAX_REPORT_CHARS = 40_000


def report_text(messages: list[dict], *, max_chars: int = MAX_REPORT_CHARS) -> str:
    """The assistant's own answers in this session, oldest last-first, bounded.

    Only `assistant` rows: `thought`, `note` and `learned` are UI-only and never described a
    finding. Filled from the most recent backwards — the consolidated report is the last thing
    written, and if anything must be dropped it should be the early exploratory answers."""
    answers = [str(m.get("content") or "").strip() for m in (messages or [])
               if str(m.get("role") or "") == "assistant"]
    answers = [a for a in answers if a]
    kept: list[str] = []
    spent = 0
    for text in reversed(answers):
        if spent + len(text) > max_chars and kept:
            break
        kept.append(text)
        spent += len(text)
    kept.reverse()
    return "\n\n---\n\n".join(kept)


def _directive(report: str, parts: list[str]) -> str:
    where = (
        "This project has several repositories: "
        + ", ".join(sorted(parts))
        + ". Every item MUST name the one it belongs to in `part`.\n\n"
    ) if len(parts) >= 2 else ""
    return (
        "Below is the review you already gave in this conversation. Your job now is to put its "
        "findings on the Improve board as tasks, so they can be worked one at a time instead of "
        "sitting in a transcript.\n\n"
        "You cannot change any file, run any command, or touch git — this run reads and files, "
        "nothing else.\n\n"
        "WORK ITEM BY ITEM. For each finding in the review:\n"
        "1. Open the file it concerns and read the relevant part. Do not trust the review — it was "
        "written from a conversation that may have lost the evidence, and its version numbers, "
        "line numbers and file paths are exactly what goes wrong first.\n"
        "2. If the claim does not hold in the code as it is now, DROP it. A finding you cannot "
        "confirm is not a smaller finding; it is a wrong one, and it costs someone a day.\n"
        "3. If it holds, file it with `propose_improvements`, quoting what you just read in "
        "`evidence` and giving the real `file` (and `line`, if you have it). These are checked "
        "against the files before the item is written; a rejected item tells you why — fix and "
        "resend it only when the refusal is about what you wrote, never one the person already "
        "rejected.\n\n"
        + where +
        "Call `propose_improvements` ONCE with everything that survived, not once per item.\n\n"
        "Finish by saying what you filed, and — just as plainly — what you dropped and why. A "
        "finding you could not confirm is the most useful thing you can report.\n\n"
        "=== THE REVIEW ===\n" + report
    )


async def dispatch_findings_run(db, engine, project_id: str, session_id: str) -> dict:
    """Read this session's answers and file what holds up as board items."""
    session = await db.get_session(session_id)
    if not session or str(session.get("project_id") or "") != project_id:
        return {"ok": False, "session_id": None, "error": "no such session"}

    report = report_text(await db.get_messages(session_id))
    if len(report) < MIN_REPORT_CHARS:
        return {"ok": False, "session_id": None,
                "error": "there is no review in this conversation to file"}

    for other in await db.list_sessions(project_id):
        if (str(other.get("kind") or "") == "findings"
                and str(other.get("parent_session_id") or "") == session_id
                and other.get("status") in ("running", "queued")):
            return {"ok": False, "session_id": None,
                    "error": "already filing the findings from this conversation"}

    parts = await db.list_parts(project_id)
    root = str(session.get("working_dir") or "")
    if not root:
        proj = await db.get_project(project_id)
        root = str((proj or {}).get("root_dir") or "")
        if not root and parts:
            root = str(parts[0].get("root_dir") or "")
    if not root:
        return {"ok": False, "session_id": None, "error": "no project directory"}

    child = uuid.uuid4().hex
    await db.create_session(child, project_id, f"File findings: {session.get('title') or ''}"[:80],
                            kind="findings", parent_session_id=session_id)
    await db.set_session_working_dir(child, root)
    directive = _directive(report, [str(p.get("name") or "") for p in parts if p.get("name")])
    await engine.enqueue(child, project_id, directive, verify=False)
    return {"ok": True, "session_id": child, "error": ""}
