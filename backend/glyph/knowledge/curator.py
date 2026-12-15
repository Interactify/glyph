"""Post-run reflection — the engine of self-improvement.

After a task finishes, the employee looks back over the transcript and extracts
genuinely reusable knowledge: skills (procedures) and memory (durable facts),
each tagged with a tier. It saves them automatically (the user's "den gemmer
selv" choice); the skills browser is the manual prune-junk safety net.
"""
from __future__ import annotations

import json
import re

from glyph.agent import events as ev
from glyph.knowledge.models import Skill
from glyph.knowledge.store import KnowledgeStore

REFLECTION_SYSTEM = """You just finished a task as the user's employee. Reflect on the \
transcript and extract ONLY genuinely reusable knowledge for next time.

Return a single JSON object and nothing else:
{"skills":[{"name":"...","description":"...","body":"...","tier":"global|project"}],
 "memory":[{"fact":"...","tier":"global|project"}],
 "replaces":[{"old":"<a fact from Already remembered that this task showed to be wrong or outdated>","new":"<the corrected fact, or empty to forget it>"}],
 "used_skills":["<name of an EXISTING skill you actually applied to this task>"]}

- skills = a reusable PROCEDURE you worked out (how to do X). "body" = concrete steps/commands.
- memory = a durable FACT worth remembering (an address, where a credential lives, a preference).
- replaces = ONLY when this task showed a remembered fact wrong (the user corrected it, or a \
command/file contradicted it). Never to reword a fact that still holds.
- used_skills = names of EXISTING skills (from the list below, if any) you actually used this task.
- tier = "global" if broadly useful across ALL projects (e.g. how to use a CLI tool, a credential),
  "project" if specific to this project.
- If nothing is genuinely worth saving, return empty arrays. Do NOT save trivial or one-off details.
- Do NOT return a fact that is already in "Already remembered" below — not even re-worded. Hitting
  the same wall again is not a new fact. Return it again ONLY if you can now state it more
  completely (a cause, a command, a caveat the stored version lacks); then return the whole,
  improved version rather than the addition on its own.
- Do NOT save this project's root/working-directory path, or any absolute filesystem path to the
  project itself, as a durable memory fact — it is run-specific and changes between builds (the
  same project may be rebuilt in a different folder next time), so a remembered path only misleads
  future runs."""


def _extract_json(text: str) -> dict | None:
    if not text:
        return None
    for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL):
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            pass
    return None


# Matches a candidate fact that declares a project's OWN root/working directory as an
# absolute path, e.g. "Project root directory: /Users/alice/web/gta-clone" or
# "working directory = /home/x/y". Deliberately narrow: it must NOT match facts about
# where something else *lives inside* the project (e.g. "Project config path: /etc/...",
# "the project secrets directory: /Users/.../creds.json") — those are legitimate facts the
# curator is meant to keep.
_PROJECT_PATH_RE = re.compile(
    r"(?i)\b(project\s+root|project\s+directory|project\s+path|root\s+directory|"
    r"working\s+directory|repo(?:sitory)?\s+root)\b\s*[:=]\s*/\S+"
)


def _is_project_path_fact(fact: str, work_dir: str = "") -> bool:
    """True if `fact` embeds an absolute filesystem path to THIS project (its root/working
    directory). Such facts are run-specific — a project can be rebuilt in a different folder
    next time — so persisting them bleeds a stale path into a future, unrelated working dir.
    This is deterministic (not trusting the reflection LLM to police itself), per the project's
    "keep deterministic control logic in code" principle."""
    if not fact:
        return False
    if work_dir and work_dir in fact:
        return True
    return bool(_PROJECT_PATH_RE.search(fact))


def _transcript_text(transcript: list[dict]) -> str:
    lines = []
    for m in transcript:
        if m.get("role") == "system":
            continue
        lines.append(f"{m.get('role')}: {(m.get('content') or '')[:1000]}")
    return "\n".join(lines)


async def reflect_and_save(transcript: list[dict], llm, store: KnowledgeStore,
                           emit=None, default_tier: str = "project", lesson_hint: str = "",
                           role: str = "", work_dir: str = "") -> dict:
    existing = store.list_skills()
    system = f"{role}\n\n{REFLECTION_SYSTEM}" if (role or "").strip() else REFLECTION_SYSTEM
    if lesson_hint:
        system += "\n\n" + lesson_hint
    if existing:
        listing = "\n".join(f"- {s.name}: {s.description}" for s in existing)
        system += (
            "\n\nExisting skills — REUSE a skill's exact name to IMPROVE it (do not create a "
            "near-duplicate); only create a new skill for a genuinely new procedure:\n" + listing
        )
    # Show what is already remembered. Without it the model cannot tell a new lesson from one it
    # has learned (and saved) five times before, and memory grows by re-statement.
    tiers = ("project", "employee", "global") if store.project_memory_enabled else ("employee", "global")
    known = [f for tier in tiers for f in store.read_memory().get(tier, [])]
    if known:
        listing, budget = [], 4000
        for f in known:
            if budget - len(f) < 0:
                listing.append(f"- … and {len(known) - len(listing)} more")
                break
            listing.append(f"- {f}")
            budget -= len(f)
        system += "\n\nAlready remembered — do not return these again:\n" + "\n".join(listing)
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": _transcript_text(transcript)},
    ]
    turn = await llm.complete(messages, [], None)
    data = _extract_json(turn.content) or {}

    saved = {"skills": [], "memory": [], "replaced": []}
    # Builtins are canonical — never write a learned copy under a builtin's name (it can't be
    # improved in place and would just shadow the builtin as a duplicate in every listing).
    builtin_names = {s.name for s in existing if s.tier == "builtin"}
    for s in data.get("skills") or []:
        if not isinstance(s, dict) or not s.get("name"):
            continue
        if s["name"] in builtin_names:
            continue
        skill = Skill(
            name=s["name"],
            description=s.get("description", ""),
            body=s.get("body", ""),
            # Auto-learning is scoped to THIS project (default_tier), ignoring any 'global'
            # the model suggests — so one project's lessons don't bloat every other project.
            tier=default_tier,
            origin="agent",
        )
        store.save_skill(skill)
        saved["skills"].append(skill.name)

    for f in data.get("memory") or []:
        fact = f.get("fact") if isinstance(f, dict) else None
        if not fact:
            continue
        if _is_project_path_fact(fact, work_dir):
            continue  # never persist this run's project path — see _is_project_path_fact
        if store.append_memory(fact, default_tier):    # refused while the project's memory is off
            saved["memory"].append(fact)

    # A correction replaces the fact it corrects instead of being remembered beside it.
    for r in data.get("replaces") or []:
        old_fact = r.get("old") if isinstance(r, dict) else None
        if not old_fact or not isinstance(old_fact, str):
            continue
        new_fact = r.get("new") if isinstance(r.get("new"), str) else ""
        if new_fact and _is_project_path_fact(new_fact, work_dir):
            continue        # never persist this run's project path — and never turn that into a deletion
        if store.replace_memory(old_fact, new_fact, default_tier):
            saved["replaced"].append(old_fact)
            if new_fact:
                saved["memory"].append(new_fact)     # what the person sees as learned is the correction

    # bump the "used" timestamp on existing skills the model says it applied (the
    # relevance signal that keeps actively-used skills out of the archive)
    existing_by_name = {s.name: s.tier for s in existing if s.tier in ("global", "project")}
    for name in data.get("used_skills") or []:
        if name in existing_by_name:
            store.touch_skill(name, existing_by_name[name])

    if emit and (saved["skills"] or saved["memory"] or saved["replaced"]):
        emit(ev.KnowledgeLearned(skills=saved["skills"], memory=saved["memory"]))
    return saved
