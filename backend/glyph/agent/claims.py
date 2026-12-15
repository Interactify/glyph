"""A document is verified claim by claim: the ledger, what "every claim" means, and the passes.

The model fills the ledger through the `claims` tool. Everything that decides anything is here, in
code: which items a document holds that must be checked (`Document.anchors`), whether a recorded
entry is acceptable (quote found, the right kind of source for its kind), whether the document is
covered, how it is split across passes so "all" fits any window, what a re-check looks at, and the
verdict. A live run approved an upgrade plan after "a fair sample", called an invented framework
claim well-founded because the call sites existed, and doubted a correct test count from a grep
(session 6bacac55…, 2026-10-16). See docs/superpowers/specs/2026-10-17-document-claim-ledger-design.md.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from glyph.tools.base import Tool

KINDS = ("code", "dependency", "runtime", "document", "judgement")
STATUSES = ("confirmed", "contradicted", "could_not_check", "judgement")
#: An entry code made for a checklist item the verifier never recorded: listed to the person, never
#: sent to the agent (there is nothing for it to answer), never counted as checked.
UNCHECKED = "unchecked"


# ── normalisation: a quote is found however the markdown around it was written ───────────────────

_MD_NOISE = re.compile(r"[*`|]|^\s*(?:#{1,6}\s+|>\s*|[-+]\s+|\d+[.)]\s+)")
_QUOTES = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "–": "-", "—": "-", " ": " "})


def _norm(text: str) -> str:
    out = []
    for line in (text or "").splitlines() or [""]:
        out.append(_MD_NOISE.sub("", line.translate(_QUOTES)))
    return " ".join(" ".join(out).split()).lower()


# ── what a document holds that must be checked ──────────────────────────────────────────────────

@dataclass(frozen=True)
class Anchor:
    doc: str
    line: int          # 1-based line in the document
    text: str
    kind: str          # "ref" | "version" | "number"


@dataclass(frozen=True)
class Section:
    doc: str
    title: str
    start: int         # 1-based, inclusive
    end: int           # inclusive


_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADING = re.compile(r"^\s*#{1,6}\s+(.*)")
_REF = re.compile(r"(?<![\w/.:-])(?:[\w.-]+/)*[A-Za-z_][\w.-]*:\d+(?:\s*[-–,/]\s*\d+)*")
_VERSION = re.compile(
    r"(?<![\w.])(?:[~^]|>=|<=)?v?\d+(?:\.(?:\d+|x|\*))+(?![\w.])"
    r"|\bL\d{1,2}\b"
    r"|\b(?:Laravel|PHP|PHPUnit|Carbon|Symfony|Node(?:\.js)?|Python|Django|Rails|React|Vue|Next(?:\.js)?)"
    r"\s?\d+(?:\.\d+)*\b", re.IGNORECASE)
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_TIME = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_LIST_MARKER = re.compile(r"^\s*\d+[.)]\s")
#: Two or more digits stand alone ("98"); a single digit counts only with the word it counts ("3 days")
#: — alone it is a table index or a step number.
_NUMBER = re.compile(r"(?<![\w.:/-])(?:\d{2,}(?:[.,]\d+)*(?![\w])|\d\s+[A-Za-zÆØÅæøå][\wæøåÆØÅ-]*)")


class Document:
    def __init__(self, path: str, text: str):
        self.path = path
        self.text = text
        self.lines = text.splitlines()
        # normalised text, joined, with where each line starts in it
        self._starts: list[int] = []
        parts, pos = [], 0
        for line in self.lines:
            n = _norm(line)
            self._starts.append(pos)
            parts.append(n)
            pos += len(n) + 1
        self._joined = " ".join(parts)

    def _line_at(self, offset: int) -> int:
        lo, hi = 0, len(self._starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    def find(self, quote: str) -> list[tuple[int, int]]:
        """Every place `quote` stands in this document, as (first line, last line)."""
        q = _norm(quote)
        if len(q) < 3:
            return []
        spans, start = [], 0
        while True:
            i = self._joined.find(q, start)
            if i < 0:
                return spans
            spans.append((self._line_at(i), self._line_at(i + len(q) - 1)))
            start = i + 1

    def sections(self) -> list[Section]:
        heads = []
        fenced = False
        for i, line in enumerate(self.lines, 1):
            if _FENCE.match(line):
                fenced = not fenced
            elif not fenced and _HEADING.match(line):
                heads.append((i, _HEADING.match(line).group(1).strip()))
        out = []
        if not heads or heads[0][0] > 1:
            first = heads[0][0] - 1 if heads else len(self.lines)
            if any(l.strip() for l in self.lines[:first]):
                out.append(Section(self.path, "(top)", 1, first))
        for k, (line, title) in enumerate(heads):
            end = heads[k + 1][0] - 1 if k + 1 < len(heads) else len(self.lines)
            out.append(Section(self.path, title, line, end))
        return out

    def anchors(self) -> list[Anchor]:
        out: list[Anchor] = []
        seen = set()
        fenced = False
        for i, line in enumerate(self.lines, 1):
            if _FENCE.match(line):
                fenced = not fenced
                continue
            if not fenced and _HEADING.match(line):
                continue
            taken: list[tuple[int, int]] = []

            def add(m, kind):
                a, b = m.span()
                if any(a < y and x < b for x, y in taken):
                    return
                taken.append((a, b))
                text = m.group(0).strip()
                if (i, text) not in seen:
                    seen.add((i, text))
                    out.append(Anchor(self.path, i, text, kind))

            for m in _REF.finditer(line):
                add(m, "ref")
            if fenced:
                continue
            for m in list(_DATE.finditer(line)) + list(_TIME.finditer(line)):
                taken.append(m.span())          # neither a version nor a count
            lm = _LIST_MARKER.match(line)
            if lm:
                taken.append((0, lm.end()))
            for m in _VERSION.finditer(line):
                add(m, "version")
            for m in _NUMBER.finditer(line):
                add(m, "number")
        return out


# ── the ledger ──────────────────────────────────────────────────────────────────────────────────

@dataclass
class Claim:
    id: str
    doc: str
    quote: str
    kind: str
    status: str
    source: str = ""
    evidence: str = ""
    spans: list = field(default_factory=list)
    rebuttal: str = ""
    round: int = 0

    @property
    def open(self) -> bool:
        return self.status in ("contradicted", "could_not_check")

    def line(self) -> int:
        return self.spans[0][0] if self.spans else 0


_REGISTRY_CMDS = ("composer show", "composer info", "npm view", "npm info", "pnpm view", "yarn info",
                  "pip show", "pip index", "gem info", "gem list", "cargo info", "go list -m")
_AUTHORITY = ("vendor/", "node_modules/", "site-packages/", "upgrade", "changelog", "release",
              "migration-guide", "migrating")


def authoritative_source(source: str) -> bool:
    """A source that says what a dependency or version DOES: its guide, its changelog, its own code,
    its registry — or a URL. The app's own code says only where something is used."""
    s = (source or "").lower()
    return "://" in s or any(k in s for k in _AUTHORITY) or any(c in s for c in _REGISTRY_CMDS)


def is_command(source: str) -> bool:
    """A command that was run (`docker exec … phpunit --list-tests`), not a file or a folder."""
    s = (source or "").strip()
    if not s or " " not in s:
        return False
    first = s.split()[0]
    return not re.search(r"\.\w{1,6}(?::\d+)?$", first) or first.endswith((".sh", ".py"))


def is_file_source(source: str) -> bool:
    return bool(re.search(r"[\w-]+\.\w{1,8}\b|/", source or ""))


class Ledger:
    """Every claim recorded about the documents under verification, and what code decides about it."""

    def __init__(self, docs: dict[str, str], *, first_id: int = 1, round_: int = 1):
        self.docs = {p: Document(p, t) for p, t in docs.items()}
        self.entries: dict[str, Claim] = {}
        self._next = first_id
        self.round = round_
        #: ids a re-check must look at again (rebutted) — only these may be re-recorded by id
        self.rechecking: set[str] = set()

    @classmethod
    def from_paths(cls, paths, **kw) -> "Ledger":
        docs = {}
        for p in paths:
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    docs[p] = f.read()
            except OSError:
                continue
        return cls(docs, **kw)

    # -- recording --------------------------------------------------------------------------

    def _locate(self, quote: str):
        for path, doc in self.docs.items():
            spans = doc.find(quote)
            if spans:
                return path, spans
        return "", []

    def record(self, raw: dict) -> tuple[Claim | None, str]:
        """Add (or, for a re-check, update) one entry. `(claim, "")`, or `(None, why it was refused)`."""
        raw = {k: (v.strip() if isinstance(v, str) else v) for k, v in (raw or {}).items()}
        cid = str(raw.get("id") or "").upper()
        if cid:
            old = self.entries.get(cid)
            if old is None:
                return None, f"{cid} is not an entry of this ledger; record a new claim without an id"
            raw = {"quote": old.quote, "kind": old.kind, **{k: v for k, v in raw.items() if v}}
        quote = str(raw.get("quote") or "")
        if not quote:
            return None, ("no quote and no id: give the claim's text as the document writes it, or — "
                          "to update a claim you already recorded — its id (C5) with the new status, "
                          "source and evidence")
        kind = str(raw.get("kind") or "").lower()
        status = str(raw.get("status") or "").lower()
        source = str(raw.get("source") or "")
        evidence = str(raw.get("evidence") or "")
        if kind not in KINDS:
            return None, f"kind must be one of {', '.join(KINDS)}"
        if status not in STATUSES:
            return None, f"status must be one of {', '.join(STATUSES)}"
        if (kind == "judgement") != (status == "judgement"):
            return None, ("a judgement (an estimate, a priority, a recommendation) has kind AND status "
                          "'judgement' — it is never confirmed or contradicted; anything else that can "
                          "be checked is not a judgement")
        path, spans = self._locate(quote)
        if not spans:
            return None, ("that quote is not in the document — copy the claim exactly as the document "
                          "writes it (one sentence or table row, markdown left out)")
        if status in ("confirmed", "contradicted"):
            if not source or not evidence:
                return None, "a confirmed or contradicted claim needs its source and the evidence (the quoted line or output)"
            if kind == "dependency" and not authoritative_source(source):
                return None, ("a claim about what a library, framework or version does must be checked "
                              "against an authoritative source — its upgrade guide, changelog or release "
                              "notes, its own code (vendor/, node_modules/), its registry (composer show, "
                              "npm view) or a URL. The app's own code shows only where it is used")
            if kind == "runtime" and not is_command(source):
                return None, ("a count or other runtime fact is checked by running a read-only command "
                              "in the project's own environment (its container when it has one) — give "
                              "that command as the source, and its output as the evidence")
            if kind == "code" and not is_file_source(source):
                return None, "a claim about the code is checked in the file: give its path (path:line) as the source"
        if status == "could_not_check" and not evidence:
            return None, "say why it could not be checked, in evidence"
        if cid:
            claim = self.entries[cid]
            claim.status, claim.source, claim.evidence, claim.round = status, source, evidence, self.round
            claim.kind = kind
            self.rechecking.discard(cid)
            return claim, ""
        cid = f"C{self._next}"
        self._next += 1
        claim = Claim(cid, path, quote, kind, status, source, evidence, spans, round=self.round)
        self.entries[cid] = claim
        return claim, ""

    def add_unchecked(self, anchor: Anchor, why: str = "") -> Claim:
        cid = f"C{self._next}"
        self._next += 1
        line = self.docs[anchor.doc].lines[anchor.line - 1].strip()
        claim = Claim(cid, anchor.doc, line or anchor.text, UNCHECKED, "could_not_check", "",
                      (why or "the verifier recorded no claim covering it")
                      + f": `{anchor.text}` (line {anchor.line})",
                      [(anchor.line, anchor.line)], round=self.round)
        self.entries[cid] = claim
        return claim

    # -- coverage -----------------------------------------------------------------------------

    def anchors(self) -> list[Anchor]:
        return [a for d in self.docs.values() for a in d.anchors()]

    def sections(self) -> list[Section]:
        return [s for d in self.docs.values() for s in d.sections()]

    def covers(self, anchor: Anchor) -> bool:
        t = _norm(anchor.text)
        return any(c.doc == anchor.doc and t in _norm(c.quote) and any(a <= anchor.line <= b for a, b in c.spans)
                   for c in self.entries.values())

    def section_covered(self, s: Section) -> bool:
        return any(c.doc == s.doc and any(a <= s.end and s.start <= b for a, b in c.spans)
                   for c in self.entries.values())

    def uncovered(self, anchors=None) -> list[Anchor]:
        return [a for a in (self.anchors() if anchors is None else anchors) if not self.covers(a)]

    def _has_content(self, s: Section) -> bool:
        lines = self.docs[s.doc].lines[s.start - 1:s.end]
        body = lines[1:] if lines and _HEADING.match(lines[0]) else lines
        return any(l.strip() for l in body)

    def uncovered_sections(self, sections=None) -> list[Section]:
        """Sections with something in them that no recorded claim quotes. A heading with nothing
        under it holds no claim."""
        return [s for s in (self.sections() if sections is None else sections)
                if self._has_content(s) and not self.section_covered(s)]

    # -- what code concludes ------------------------------------------------------------------

    def checked(self) -> list[Claim]:
        return [c for c in self.entries.values() if c.kind != UNCHECKED]

    def contradicted(self) -> list[Claim]:
        return [c for c in self.entries.values() if c.status == "contradicted"]

    def could_not_check(self) -> list[Claim]:
        return [c for c in self.entries.values() if c.status == "could_not_check"]

    def approved(self) -> bool:
        """Approved iff something was actually checked and no contradiction is left open."""
        return bool(self.checked()) and not self.contradicted()

    def fresh_findings(self) -> list[Claim]:
        """Open entries the agent has not been shown yet: found or re-checked this round. Code-made
        coverage gaps are the verifier's, not the agent's, and are never among them."""
        return [c for c in self.entries.values()
                if c.open and c.kind != UNCHECKED and c.round == self.round]

    # -- the agent's answer, and the re-check ----------------------------------------------------

    _REBUT = re.compile(r"\b(C\d+)\b\s*[:.)\-–—]*\s*rebut\w*\b\s*[:\-–—]*\s*", re.IGNORECASE)

    def attach_rebuttals(self, text: str) -> list[str]:
        """Read `C<n>: rebut — <evidence>` lines out of the agent's reply. A rebuttal runs until the
        next one or a blank line. Returns the ids rebutted."""
        found = []
        for line_block in re.split(r"\n\s*\n", text or ""):
            matches = list(self._REBUT.finditer(line_block))
            for k, m in enumerate(matches):
                cid = m.group(1).upper()
                end = matches[k + 1].start() if k + 1 < len(matches) else len(line_block)
                body = " ".join(line_block[m.end():end].split())
                if cid in self.entries and len(body) >= 12:
                    self.entries[cid].rebuttal = body
                    found.append(cid)
        return found

    def recheck(self) -> "Ledger":
        """The ledger for the next round, against the documents as they are NOW.

        Kept as it was: every entry whose quote still stands and that was not rebutted. Re-checked:
        the rebutted ones (their rebuttal goes to the verifier). Dropped: entries whose text the agent
        edited — the new text is uncovered, so the next pass checks it. Code-made coverage gaps are
        dropped too: the next pass is asked for those items again."""
        new = Ledger.from_paths(list(self.docs), first_id=self._next, round_=self.round + 1)
        for c in self.entries.values():
            if c.kind == UNCHECKED or c.doc not in new.docs:
                continue
            spans = new.docs[c.doc].find(c.quote)
            if not spans:
                continue
            kept = Claim(c.id, c.doc, c.quote, c.kind, c.status, c.source, c.evidence, spans,
                         c.rebuttal, c.round)
            new.entries[c.id] = kept
            if c.rebuttal:
                new.rechecking.add(c.id)
        return new

    # -- words ---------------------------------------------------------------------------------

    @staticmethod
    def _item(c: Claim, with_rebuttal=False) -> str:
        where = f"{os.path.basename(c.doc)}:{c.line()}" if c.line() else os.path.basename(c.doc)
        out = f"- {c.id} ({where}) \"{c.quote[:300]}\" — {c.evidence[:400]}"
        if c.source:
            out += f" (source: {c.source[:200]})"
        if with_rebuttal and c.rebuttal:
            out += f"\n  REBUTTAL from the author: {c.rebuttal[:600]}"
        return out

    def item(self, c: Claim) -> str:
        return self._item(c)

    def disputed_text(self) -> str:
        """What the person is shown when contradictions outlast the rounds: each claim, the
        verifier's evidence, and the author's rebuttal where there was one."""
        return ("The verifier still holds these claims in the document contradicted:\n"
                + "\n".join(self._item(c, True) for c in self.contradicted()))

    def feedback_text(self, entries) -> str:
        con = [c for c in entries if c.status == "contradicted"]
        cnc = [c for c in entries if c.status == "could_not_check"]
        parts = [f"The verifier checked {len(self.checked())} claims in the document and these need your "
                 "answer before the work is surfaced. The verifier can be wrong: do not apply a finding "
                 "you have evidence against. For EACH entry, either fix the document, or rebut it in your "
                 "reply on its own line as\n  C<n>: rebut — <your evidence: the file:line, the command and "
                 "its output, or the guide that shows the claim is right>\n"
                 "Then finish again. Only the entries you changed or rebutted are checked again."]
        if con:
            parts.append("Contradicted:\n" + "\n".join(self._item(c) for c in con))
        if cnc:
            parts.append("Could not check:\n" + "\n".join(self._item(c) for c in cnc))
        return "\n\n".join(parts)

    def report(self) -> str:
        n = len(self.checked())
        count = {s: sum(c.status == s for c in self.checked()) for s in STATUSES}
        unchecked = [c for c in self.entries.values() if c.kind == UNCHECKED]
        head = (f"Claim ledger: {n} claims checked — {count['confirmed']} confirmed, "
                f"{count['contradicted']} contradicted, {count['could_not_check']} could not check, "
                f"{count['judgement']} judgements"
                + (f"; {len(unchecked)} items not covered by the verifier" if unchecked else "") + ".")
        parts = [head]
        if self.contradicted():
            parts.append("Contradicted:\n" + "\n".join(self._item(c, True) for c in self.contradicted()))
        cnc = self.could_not_check()
        if cnc:
            parts.append("Could not verify:\n" + "\n".join(self._item(c) for c in cnc))
        parts.append("APPROVED" if self.approved() else "REJECTED")
        return "\n\n".join(parts)


class LedgerReport(str):
    """A document verification's report: the text (ending in the verdict word, so every reader of a
    verifier's text keeps working) carrying the `ledger` the gate and the next round use."""

    ledger: Ledger

    def __new__(cls, text: str, ledger: Ledger):
        obj = super().__new__(cls, text)
        obj.ledger = ledger
        return obj

    @classmethod
    def of(cls, ledger: Ledger) -> "LedgerReport":
        return cls(ledger.report(), ledger)


# ── the passes ──────────────────────────────────────────────────────────────────────────────────

def _numbered(doc: Document, start: int, end: int) -> str:
    return "\n".join(f"{i:>5}| {doc.lines[i - 1]}" for i in range(start, end + 1))


#: The order a checklist is worked in: what the code, a guide or a registry must settle first, plain
#: numbers last. The first live run spent twenty minutes recounting "5 public_path references" in
#: the plan itself and never reached the framework claims that mattered.
_PRIORITY = {"ref": 0, "version": 1, "number": 2}


def by_priority(anchors) -> list[Anchor]:
    """`anchors` with every line's items together, the lines holding a reference or a version
    first, each group in document order."""
    best: dict[tuple[str, int], int] = {}
    for a in anchors:
        k = (a.doc, a.line)
        best[k] = min(best.get(k, 9), _PRIORITY.get(a.kind, 9))
    return sorted(anchors, key=lambda a: (best[(a.doc, a.line)], a.doc, a.line,
                                          _PRIORITY.get(a.kind, 9)))


def _checklist(anchors, sections) -> str:
    rows = []
    by_line: dict[tuple[str, int], list[str]] = {}
    for a in by_priority(anchors):
        by_line.setdefault((a.doc, a.line), []).append(f"`{a.text}`")
    for (doc, line), items in by_line.items():
        rows.append(f"- line {line}: {', '.join(items)}")
    # A section that holds a checklist item is covered when the item is; the others are named.
    bare = [s for s in sections if not any(d == s.doc and s.start <= l <= s.end for d, l in by_line)]
    if bare:
        rows.append("Sections with no item above — record at least one claim from each (a judgement "
                    "if nothing in it can be checked):")
        rows += [f"- \"{s.title}\" (lines {s.start}-{s.end})" for s in bare]
    return "\n".join(rows)


def chunks(ledger: Ledger, budget_chars: int, sections=None):
    """Sections grouped into passes whose numbered text stays within `budget_chars`. A section
    longer than the budget is split by lines, so no pass is ever larger than the budget allows."""
    budget = max(800, int(budget_chars))
    out, cur, size = [], [], 0
    for s in (ledger.sections() if sections is None else sections):
        doc = ledger.docs[s.doc]
        start = s.start
        while start <= s.end:
            end, length = start, 0
            while end <= s.end and (length + len(doc.lines[end - 1]) + 8 <= budget or end == start):
                length += len(doc.lines[end - 1]) + 8
                end += 1
            piece = Section(s.doc, s.title, start, end - 1)
            if size + length > budget and cur:
                out.append(cur)
                cur, size = [], 0
            cur.append(piece)
            size += length
            start = end
    if cur:
        out.append(cur)
    return out


def _brief(ledger: Ledger, part, total: int, index: int, anchors, sections, recheck) -> str:
    out = []
    if recheck:
        items = "\n".join(Ledger._item(ledger.entries[i], True) for i in sorted(recheck)
                          if i in ledger.entries)
        out.append("RE-CHECK — the author disputed these findings. Check each again against its "
                   "source, with the author's rebuttal in view. Record it again with its id (`id`, "
                   "`status`, `source`, `evidence`): confirmed if the rebuttal holds, contradicted "
                   "with evidence that answers the rebuttal if it does not.\n" + items)
    by_doc: dict[str, list[Section]] = {}
    for s in part:
        by_doc.setdefault(s.doc, []).append(s)
    for path, secs in by_doc.items():
        doc = ledger.docs[path]
        lo, hi = min(s.start for s in secs), max(s.end for s in secs)
        contiguous = sum(s.end - s.start + 1 for s in secs) == hi - lo + 1
        body = (_numbered(doc, lo, hi) if contiguous else
                "\n   …\n".join(_numbered(doc, s.start, s.end) for s in secs))
        out.append(f"DOCUMENT {path} — part {index} of {total}, lines {lo}-{hi}:\n" + body)
    if anchors or sections:
        out.append("CHECKLIST — every item below must appear inside the quote of a claim you record "
                   "(quote the whole sentence or table row it stands in). Work through it in this "
                   "order: references and versions first, plain numbers last:\n"
                   + _checklist(anchors, sections))
    return "\n\n".join(out)


async def run_document_passes(ledger: Ledger, run_pass, *, budget_chars: int, extra_passes: int = 2,
                              keep_going=lambda: True, why_stopped=lambda: ""):
    """Run passes until every checklist item and section is covered, or the extra passes are spent;
    what is still uncovered becomes code-made `could_not_check` entries (`UNCHECKED`).

    `run_pass(brief, checklist, recheck_ids)` runs one judge pass and returns its final text; it
    records through the ledger (the `claims` tool). A re-check (`ledger.rechecking`) looks only at
    the disputed entries and at what the carried-over entries do not cover. `keep_going()` false —
    the time budget is spent, or the person stopped it — ends the passes; what is left is said."""
    recheck = set(ledger.rechecking)
    need_anchors = ledger.uncovered()
    need_sections = ledger.uncovered_sections()
    if ledger.entries:
        # a re-check: only the sections holding something uncovered are shown again
        lines = {(a.doc, a.line) for a in need_anchors}
        wanted = [s for s in ledger.sections()
                  if s in need_sections or any(d == s.doc and s.start <= l <= s.end for d, l in lines)]
    else:
        wanted = ledger.sections()
    parts = chunks(ledger, budget_chars, wanted) if wanted else []
    if not parts and recheck:
        parts = [[]]
    for k, part in enumerate(parts, 1):
        if not keep_going():
            break
        p_anchors = by_priority([a for a in need_anchors
                                 if any(a.doc == s.doc and s.start <= a.line <= s.end for s in part)])
        p_sections = [s for s in need_sections if any(s.doc == q.doc and q.start <= s.start <= q.end
                                                      for q in part)]
        ids = recheck if k == 1 else set()
        await run_pass(_brief(ledger, part, len(parts), k, p_anchors, p_sections, ids),
                       p_anchors, ids)
        for _ in range(extra_passes):
            if not keep_going():
                break
            left_a = ledger.uncovered(p_anchors)
            left_s = ledger.uncovered_sections(p_sections)
            if not left_a and not left_s:
                break
            await run_pass("Some checklist items are still not covered by a recorded claim. Record a "
                           "claim for each — in the same way, against the right source.\n\n"
                           + _brief(ledger, part, len(parts), k, left_a, left_s, set()), left_a, set())
    why = "" if keep_going() else (why_stopped()
                                   or "the verification's time budget was spent before it was checked")
    for a in ledger.uncovered(need_anchors):
        if not ledger.covers(a):
            ledger.add_unchecked(a, why)
    return ledger


class BudgetClock:
    """A verification's time budget, read by polling. `offclock.register`ed, so time a call spends
    queued behind a video on its server is not counted (offclock.py)."""

    def __init__(self, seconds: float):
        import time
        self._now = time.monotonic
        self.seconds = seconds
        self._t0 = self._now()
        self._paused = 0.0
        self._since = None
        self._depth = 0

    def pause(self) -> None:
        if self._depth == 0:
            self._since = self._now()
        self._depth += 1

    def resume(self) -> None:
        self._depth = max(0, self._depth - 1)
        if self._depth == 0 and self._since is not None:
            self._paused += self._now() - self._since
            self._since = None

    def spent(self) -> bool:
        held = self._paused + ((self._now() - self._since) if self._since is not None else 0.0)
        return self._now() - self._t0 - held >= self.seconds


def document_budget_s(items: int) -> int:
    """How long a document verification may investigate: ten minutes, plus ten seconds per checklist
    item, at most an hour. Past it the passes end and what is left is listed as not covered — a
    verification that never ends tells the person nothing (the first live run was stopped by hand
    after an hour with about a quarter of its 216 items recorded)."""
    return int(min(3600, 600 + 10 * max(0, items)))


# ── the tool the verifier records with ──────────────────────────────────────────────────────────

class ClaimEntry(BaseModel):
    quote: str = Field("", description="The claim exactly as the document writes it: one sentence or "
                                        "table row. Omit only when re-recording an entry by its id.")
    kind: str = Field("", description="code | dependency | runtime | document | judgement")
    status: str = Field(..., description="confirmed | contradicted | could_not_check | judgement")
    source: str = Field("", description="Where you checked it: path:line, the command you ran, the "
                                         "guide's path or URL")
    evidence: str = Field("", description="The quoted line or output that decides it; for "
                                           "could_not_check, why")
    id: str = Field("", description="Only when re-checking an existing entry (C3 …)")


class ClaimsArgs(BaseModel):
    entries: list[ClaimEntry]


class ClaimsTool(Tool):
    name = "claims"
    description = ("Record the claims you checked in the document, each with its status, source and "
                   "evidence. Call it as often as you like; it answers with what it refused and why, "
                   "and with the checklist items still uncovered.")
    args_model = ClaimsArgs

    def __init__(self, ledger: Ledger, on_change=None):
        self.ledger = ledger
        self.checklist: list[Anchor] = []
        #: `async () -> None`, after every call that recorded something: the ledger is saved as it
        #: grows, so a verification that is stopped or runs out of time keeps what it checked.
        self.on_change = on_change

    async def run(self, args: ClaimsArgs) -> dict:
        recorded, refused = [], []
        for e in args.entries:
            claim, why = self.ledger.record(e.model_dump())
            if claim is None:
                refused.append({"quote": (e.quote or e.id)[:160], "why": why})
            else:
                recorded.append(claim.id)
        if recorded and self.on_change is not None:
            try:
                await self.on_change()
            except Exception:
                pass                 # saving is a convenience; the ledger in memory is the record
        left = [f"line {a.line}: {a.text}" for a in self.ledger.uncovered(self.checklist)][:40]
        out = {"ok": bool(recorded) or not refused, "recorded": recorded, "refused": refused,
               "still_uncovered": left}
        if refused and not recorded:
            out["error"] = "nothing recorded: " + "; ".join(r["why"] for r in refused[:3])
        return out


# ── what the machine says about where the project runs ──────────────────────────────────────────

def _inside(a: str, b: str) -> bool:
    a, b = os.path.realpath(a), os.path.realpath(b)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def containers_near(roots, ps_output: str, mounts_of) -> str:
    """The running containers whose compose project lies in or around `roots`, with their mounts,
    from `docker ps --format '{{.Names}}\\t{{.Label "com.docker.compose.project.working_dir"}}'`.
    "" when none. `mounts_of(name)` is that container's mounts as text."""
    roots = [r for r in roots if r]
    rows = []
    for line in (ps_output or "").splitlines():
        name, _, wd = line.partition("\t")
        name, wd = name.strip(), wd.strip()
        if not name or not wd:
            continue
        if any(_inside(wd, r) or _inside(r, wd) for r in roots):
            m = (mounts_of(name) or "").strip()
            rows.append(f"- {name} (compose project {wd})" + (f"; mounts: {m}" if m else ""))
    return "\n".join(rows)


def guides_near(roots, *, depth: int = 4, limit: int = 20) -> list[str]:
    """Upgrade guides, changelogs and release notes that exist in `roots`, by path."""
    pat = re.compile(r"upgrad|changelog|release|migrat", re.IGNORECASE)
    skip = {".git", "node_modules", "vendor", ".venv", "__pycache__", "storage", "dist", "build"}
    found: list[str] = []
    for root in dict.fromkeys(r for r in roots if r and os.path.isdir(r)):
        base = root.rstrip(os.sep).count(os.sep)
        for d, dirs, files in os.walk(root):
            if d.count(os.sep) - base >= depth:
                dirs[:] = []
            dirs[:] = [x for x in dirs if x not in skip and not x.startswith(".")]
            for name in dirs + files:
                if pat.search(name) and (name in dirs or name.lower().endswith((".md", ".txt", ".rst", ".html"))):
                    found.append(os.path.join(d, name))
                    if len(found) >= limit:
                        return found
    return found


async def _read_only(args: list[str], timeout: float = 4.0) -> str:
    """stdout of a read-only query, "" when it is missing, fails or takes too long."""
    import asyncio
    import shutil
    if not shutil.which(args[0]):
        return ""
    try:
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        return ""
    try:
        async with asyncio.timeout(timeout):
            out, _ = await proc.communicate()
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return ""
    return out.decode(errors="replace") if proc.returncode == 0 else ""


async def document_env_note(roots, window: int) -> str:
    """What a document verifier is told about its pass size and where the project really runs —
    read off the machine (docker, the folders), never guessed."""
    import asyncio
    roots = [r for r in dict.fromkeys(roots) if r]
    lines = [f"Your context window is {window:,} tokens. Glyph sized each part of the document to "
             "leave room for your checks; read sources in parts and search rather than reading whole "
             "large files."]
    ps = await _read_only(["docker", "ps", "--format",
                           '{{.Names}}\t{{.Label "com.docker.compose.project.working_dir"}}'])
    mounts: dict[str, str] = {}
    if ps:
        for line in ps.splitlines():
            name, _, wd = line.partition("\t")
            if name.strip() and wd.strip() and any(_inside(wd.strip(), r) or _inside(r, wd.strip())
                                                   for r in roots):
                mounts[name.strip()] = (await _read_only(
                    ["docker", "inspect", "-f",
                     "{{range .Mounts}}{{.Source}} -> {{.Destination}}; {{end}}", name.strip()])).strip()
    near = containers_near(roots, ps, lambda n: mounts.get(n, ""))
    if near:
        lines.append("The project runs in these containers — run read-only commands there "
                     "(`docker exec <name> sh -c 'cd <mount> && …'`), where its own PHP/Node/Python "
                     "and its installed packages are:\n" + near)
    guides = await asyncio.to_thread(guides_near, roots)
    if guides:
        lines.append("Upgrade guides, changelogs and release notes found in the project's folders:\n"
                     + "\n".join(f"- {g}" for g in guides))
    return "\n\n".join(lines)
