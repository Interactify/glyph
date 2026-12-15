"""What counts as a quote that stands for something (HARD RULE: never invent real-world claims).

The final review of phase 5 showed a "source that checks out" could be three characters — "the" is in
every web page — with the model's own sentence ("Trusted by Maersk and 4,000 paying customers")
shown beside it. So a quote is only evidence when it is SUBSTANTIVE and code finds it:

- `whole_excerpt` — a claim IS its quote: a whole line or a whole sentence of the source, at least
  MIN_QUOTE characters. A fragment is not a claim.
- `holds` — an idea's source: at least MIN_QUOTE characters, found at word boundaries.
- `unsourced_facts` — an idea's own text may be the model's, but every number and proper name in it
  must appear in one of its verified quotes.

Layer-pure: stdlib only.
"""
from __future__ import annotations

import html
import re

MIN_QUOTE = 20

_TAG = re.compile(r"<[^>]*>")
_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_EMPHASIS = re.compile(r"[*_`]+")
_WS = re.compile(r"\s+")
_EDGES = " \t.!?;:,\"'“”‘’«»()[]{}…–—-•·|"
_SENTENCE = re.compile(r"(?<=[.!?…])\s+")


def visible(line: str) -> str:
    """A line as a reader sees it: tags, markdown links/emphasis and heading marks removed,
    entities decoded, whitespace collapsed. So `<h1>Fast <em>sync</em></h1>` reads "Fast sync"."""
    s = _TAG.sub(" ", line or "")
    s = _MD_LINK.sub(r"\1", s)
    s = re.sub(r"^\s*#+\s*", "", s)
    s = _EMPHASIS.sub("", s)
    return _WS.sub(" ", html.unescape(s)).strip()


def norm(s: str) -> str:
    """Whitespace collapsed, case folded, edge punctuation trimmed."""
    return _WS.sub(" ", (s or "")).strip().casefold().strip(_EDGES)


def long_enough(quote: str) -> bool:
    return len(norm(quote)) >= MIN_QUOTE


def units(text: str) -> dict[str, str]:
    """Every whole line of `text` (as a reader sees it) and every whole sentence within a line:
    normalised form -> the source's own words."""
    out: dict[str, str] = {}
    for raw in (text or "").splitlines():
        line = visible(raw)
        if not line:
            continue
        out.setdefault(norm(line), line)
        for sentence in _SENTENCE.split(line):
            if sentence.strip():
                out.setdefault(norm(sentence), sentence.strip())
    return out


def find_excerpt(quote: str, text: str) -> str | None:
    """The source's own words when `quote` is a whole line or a whole sentence of `text` of at least
    MIN_QUOTE characters — so what is stored is the source verbatim, not the model's copy of it."""
    q = norm(quote)
    if len(q) < MIN_QUOTE:
        return None
    return units(text).get(q)


def whole_excerpt(quote: str, text: str) -> bool:
    return find_excerpt(quote, text) is not None


def holds(quote: str, text: str) -> bool:
    """Is `quote` (at least MIN_QUOTE characters) in `text`, starting and ending on word boundaries?"""
    q = norm(quote)
    if len(q) < MIN_QUOTE:
        return False
    body = _WS.sub(" ", visible_all(text)).casefold()
    return re.search(rf"(?<!\w){re.escape(q)}(?!\w)", body) is not None


def visible_all(text: str) -> str:
    return "\n".join(visible(x) for x in (text or "").splitlines())


# ---- numbers and proper names -------------------------------------------------------------------

_NUMBER = re.compile(r"\d+(?:[.,]\d{3})*(?:[.,]\d+)?")
_WORD = re.compile(r"[^\W\d_][\w'’&.-]*[^\W_]|[^\W\d_]", re.UNICODE)


def _num_key(s: str) -> str:
    return re.sub(r"[^\d]", "", s)


def numbers_in(text: str) -> set[str]:
    return {_num_key(m.group(0)) for m in _NUMBER.finditer(text or "") if _num_key(m.group(0))}


def _words(text: str) -> list[str]:
    return [m.group(0).strip(".'’-&") for m in _WORD.finditer(text or "")]


def unsourced_facts(texts: list[str], quotes: list[str], *, context: list[str] = (),
                    known_names: set[str] = frozenset()) -> list[str]:
    """The numbers and proper names in `texts` that none of `quotes` contains — [] when every one is
    sourced. A proper name is a word with a capital letter whose lower-case form is never written in
    lower case in `texts`, `quotes` or `context` (so an ordinary word at the start of a sentence, or a
    Title-Case title word used plainly elsewhere, is not one); `known_names` (the project's own names:
    its repositories, the project) are allowed."""
    quoted = " ".join(quotes)
    quoted_nums = numbers_in(quoted)
    quoted_words = {w.casefold() for w in _words(quoted)}
    lower_seen = {w for t in [*texts, *quotes, *context] for w in _words(t) if w == w.lower()}
    known = {k.casefold() for name in known_names for k in [name, *_words(name)] if k}
    missing: list[str] = []
    for t in texts:
        for n in sorted(numbers_in(t)):
            if n not in quoted_nums and n not in missing:
                missing.append(n)
        for w in _words(t):
            if len(w) < 2 or w == w.lower():
                continue
            low = w.casefold()
            if low in lower_seen or low in known or low in quoted_words:
                continue
            if w not in missing:
                missing.append(w)
    return missing
