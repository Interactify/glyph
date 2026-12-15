"""Answers asked once, remembered with their date and source (docs/harness.md law 3: "Nothing the
person maintains ... asks for what cannot, once, at the moment the answer matters. Answers are
remembered with their date and source.").

A per-project JSON ledger (`project_facts.json` in the project's Glyph dir) of key -> Fact, plus
`ask_once`: the one place a run should ask a question whose answer ought to be remembered rather
than re-asked every time. It prefers a remembered answer that still holds; it asks through the
run's own `clarify` asker only when there is nothing remembered or the remembered answer no longer
holds; it never guesses when there is no asker to ask (an unattended run) or the answer comes back
empty — the caller is left to say plainly that it could not decide.

Layer-pure: no glyph.agent.* imports (mirrors knowledge/improve.py's ProposalStore).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable, Optional

from glyph.knowledge.atomic_json import load_object, save_object


@dataclass(frozen=True)
class Fact:
    key: str
    value: str
    source: str        # "asked" | "derived:<evidence>"
    at: str             # UTC ISO date, e.g. "2026-09-24"
    where: str = ""                 # "in the conversation" | "in the project overview"
    contested: dict | None = None   # {"ref", "quote", "at"}: evidence that contradicts it


#: What cannot be derived from the code (docs/harness.md "Questions at the point of use"): the only
#: keys a business question may ask. A fixed set on purpose — an open key space becomes a store
#: nobody keeps true; adding a key is a code change with a reason.
BUSINESS_KEYS: dict[str, str] = {
    "audience": "Who are the most important customers or users?",
    "pays_for": "What do they pay for, or what would they pay for?",
    "priorities": "What matters most for this project right now?",
    "website_part": "Which repository is the website?",
}
#: Where open questions live in the same file — a key no fact can have (facts are business keys and
#: release gap's own), skipped by every reader of facts.
_OPEN = "_open_questions"


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class ProjectFacts:
    """A small JSON ledger of remembered answers, one file per project.

    Atomic writes: written to a `.tmp` file in the same directory, then renamed into place, so a
    crash or a full disk mid-write never leaves a truncated `project_facts.json`. A file that
    fails to parse (bad JSON, not an object, not UTF-8) is treated as empty rather than raised —
    but the loss is never silent: the unreadable file is preserved as `project_facts.json.bak`,
    and a later corruption as `.bak.1`, `.bak.2`, … — no backup ever overwrites an earlier one.
    """

    def __init__(self, project_dir: str):
        self.path = Path(project_dir) / "project_facts.json"

    # ---- internals (knowledge/atomic_json.py: atomic writes, corrupt files quarantined) --------
    def _load(self) -> dict:
        return load_object(self.path)

    def _save(self, data: dict) -> None:
        save_object(self.path, data)

    @staticmethod
    def _fact_from_dict(key: str, d: dict) -> Optional[Fact]:
        try:
            contested = d.get("contested")
            return Fact(key=key, value=str(d["value"]), source=str(d["source"]), at=str(d["at"]),
                        where=str(d.get("where") or ""),
                        contested=dict(contested) if isinstance(contested, dict) else None)
        except (KeyError, TypeError, AttributeError):
            return None

    @staticmethod
    def _fact_to_dict(fact: Fact) -> dict:
        d = {"value": fact.value, "source": fact.source, "at": fact.at}
        if fact.where:
            d["where"] = fact.where
        if fact.contested:
            d["contested"] = dict(fact.contested)
        return d

    # ---- public API -----------------------------------------------------
    def get(self, key: str) -> Fact | None:
        d = self._load().get(key)
        if not isinstance(d, dict):
            return None
        return self._fact_from_dict(key, d)

    def set(self, key: str, value: str, *, source: str, where: str = "") -> Fact:
        """Remember `value` — a new answer replaces the old one and whatever contradicted it."""
        fact = Fact(key=key, value=value, source=source, at=_today(), where=where)
        data = self._load()
        data[key] = self._fact_to_dict(fact)
        self._save(data)
        return fact

    def forget(self, key: str) -> None:
        data = self._load()
        if key in data:
            del data[key]
            self._save(data)

    # ---- questions at the point of use ----------------------------------------------------
    def open_question(self, key: str, question: str, options: list[str], decides: str,
                      asked_by: str) -> dict:
        """Record a question for the person (a run could not ask it). REPLACES any open question for
        `key` — asking again never piles up copies."""
        q = {"key": key, "question": question, "options": [str(o) for o in options or []],
             "decides": decides, "asked_by": asked_by, "at": _today()}
        data = self._load()
        opened = data.get(_OPEN) if isinstance(data.get(_OPEN), dict) else {}
        opened[key] = q
        data[_OPEN] = opened
        self._save(data)
        return q

    def open_questions(self) -> list[dict]:
        opened = self._load().get(_OPEN)
        if not isinstance(opened, dict):
            return []
        return [dict(q) for q in opened.values() if isinstance(q, dict) and q.get("key")]

    def answer(self, key: str, value: str, *, where: str) -> Fact:
        """The person's answer, remembered with where they gave it; closes the open question."""
        fact = Fact(key=key, value=value, source="asked", at=_today(), where=where)
        data = self._load()
        data[key] = self._fact_to_dict(fact)
        opened = data.get(_OPEN)
        if isinstance(opened, dict) and key in opened:
            del opened[key]
            if not opened:
                del data[_OPEN]
        self._save(data)
        return fact

    def contest(self, key: str, *, ref: str, quote: str) -> Fact:
        """Mark a remembered answer as contradicted by evidence (the caller verified the quote). It
        stops holding: `ask_once` asks again, quoting the evidence."""
        fact = self.get(key)
        if fact is None:
            raise KeyError(key)
        from dataclasses import replace
        fact = replace(fact, contested={"ref": ref, "quote": quote, "at": _today()})
        data = self._load()
        data[key] = self._fact_to_dict(fact)
        self._save(data)
        return fact

    def describe(self, fact: Fact) -> str:
        if fact.source == "asked":
            said = f"the person said on {fact.at}"
            return f"{said} {fact.where}" if fact.where else said
        if fact.source.startswith("derived:"):
            return f"derived from {fact.source.split(':', 1)[1]}"
        return f"{fact.source} on {fact.at}"


_RECOMMENDED_SUFFIX = " (recommended)"

#: What the engine wires as the `clarify` asker: `asker(question, options) -> answer`. The real
#: asker also takes `multi`/`extra` kwargs with defaults, so calling it positionally with just
#: these two is safe.
Asker = Callable[[str, list[str]], Awaitable[Optional[str]]]


async def ask_once(facts: ProjectFacts, key: str, question: str, options: list[str], *,
                   asker: Asker | None,
                   still_true: Callable[[str], bool] = lambda v: True,
                   recommended: str | None = None) -> Fact | None:
    existing = facts.get(key)
    if existing is not None and existing.contested is None and still_true(existing.value):
        return existing
    if existing is not None and existing.contested:
        # Evidence contradicts the remembered answer: ask again, and say what contradicts it.
        c = existing.contested
        question = (f"You said {existing.value!r} on {existing.at}; {c.get('ref', '')} says "
                    f"'{c.get('quote', '')}'. Is {existing.value!r} still right? {question}")

    if asker is None:
        return None  # unattended: no one to ask — never guess

    ordered = list(options)
    if recommended is not None and recommended in ordered:
        ordered.remove(recommended)
        ordered.insert(0, recommended)
    labeled = [o + _RECOMMENDED_SUFFIX if o == recommended else o for o in ordered]

    answer = await asker(question, labeled)
    if not answer:
        return None  # empty answer: the caller must say it could not decide, never guess
    value = answer.strip()
    if recommended is not None and value == recommended + _RECOMMENDED_SUFFIX:
        value = recommended  # marker was only for display; store the plain answer
    if not value:
        return None

    return facts.set(key, value, source="asked")
