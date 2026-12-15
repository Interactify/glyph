"""The system prompt as a list of NAMED contributors, each of which can say what it costs.

A prompt built by string appends cannot answer "what is this turn made of" — the persona, the
project's role, a hint about skills are all one string by the time the model sees it, and the only
way to find what made the prompt heavy was to read the code that grew it. Here every part keeps its
name, `render()` is the string the model is given, and `bill()` prices each part, each exposed tool
schema and the conversation so far in the same char/4 estimate the context meter uses — so the bill
and the bar agree, and the bill for any turn can be read off the record (docs/harness.md, law 1).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

#: A backticked span, and the tool-name-shaped token that leads it ("`skills action=load`" → skills).
_TICK_SPAN = re.compile(r"`([^`\n]+)`")
_LEAD = re.compile(r"\s*([A-Za-z_][\w-]*)(?=$|[\s(])")
#: A name written as a call: `name(` not preceded by a name character ("research(" is not search).
_CALL = re.compile(r"(?<![\w.-])([A-Za-z_][\w-]*)\(")


def cited_tools(text: str, registry) -> list[str]:
    """The registry's tools that `text` CITES, each once, in order of first citation.

    Cited means named the way instructions name a tool: in backticks (`browser`, or leading a
    backticked call such as `skills action=load`) or written as a call (`checklist(`). A plain
    word never counts — "search the web" in prose is not a request for `search`, and counting it
    would put a schema in every prompt that happens to use the word.

    One mechanism for docs/harness.md's "nothing unreachable": what a run is told names a tool,
    so the run is shown that tool. `run_agent` applies it to everything the run is told but the
    persona; a loaded skill's body is applied when it enters the run."""
    try:
        names = set(registry.names())
    except Exception:                                    # noqa: BLE001 — a test double
        return []
    found: list[tuple[int, str]] = []
    for m in _TICK_SPAN.finditer(text or ""):
        lead = _LEAD.match(m.group(1))
        if lead and lead.group(1) in names:
            found.append((m.start(), lead.group(1)))
    for m in _CALL.finditer(text or ""):
        if m.group(1) in names:
            found.append((m.start(), m.group(1)))
    return list(dict.fromkeys(n for _pos, n in sorted(found)))


@dataclass
class Contributor:
    name: str   # stable snake_case id, e.g. "persona", "charter", "project_map"
    text: str


class Manifest:
    def __init__(self) -> None:
        self._items: list[Contributor] = []

    def add(self, name: str, text: str) -> None:
        """Add `text` under `name`. Empty text is not a contributor — a part that says nothing has
        nothing to bill. A name added twice keeps its first position and gains the second text, so
        one name is always one row of the bill."""
        if not text or not text.strip():
            return
        for c in self._items:
            if c.name == name:
                c.text = f"{c.text}\n\n{text}"
                return
        self._items.append(Contributor(name=name, text=text))

    def names(self) -> list[str]:
        return [c.name for c in self._items]

    def contributors(self) -> list[Contributor]:
        """Copies, so a caller cannot change a manifest by editing what it read out of it."""
        return [Contributor(name=c.name, text=c.text) for c in self._items]

    def render(self) -> str:
        return "\n\n".join(c.text for c in self._items)

    def bill(self, *, tools: list[dict], history: list[dict]) -> list[dict]:
        """One row per contributor in order, one per exposed tool schema, then the history."""
        # Imported here: the loop builds manifests, so a module-level import would be circular.
        from glyph.agent.loop import _estimate_tokens

        rows = [{"name": c.name, "tokens": len(c.text) // 4} for c in self._items]
        for schema in tools:
            name = (schema.get("function") or {}).get("name") or schema.get("name") or "?"
            rows.append({"name": f"tools:{name}", "tokens": len(json.dumps(schema)) // 4})
        rows.append({"name": "history", "tokens": _estimate_tokens(history) if history else 0})
        return rows
