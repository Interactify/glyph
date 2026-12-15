"""Integration seams between the PARTS of a multi-repo solution — the cross-repo analogue of
knowledge/components.py. There are no imports between repositories, so the edges are call sites,
shared database columns, shared event names and shared literals instead.

Layer-pure by design: no glyph.agent.* import, and no model anywhere. Confidence is a property of
the evidence — a matched edge with both ends parsed is 'high' and nothing else can be."""
from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from pathlib import Path, PurePath

#: Seam families. Only the first four have extractors today; the rest exist so that adding one is an
#: extractor, not a schema change.
KINDS = ("http", "table", "event", "queue", "literal", "cli", "external")

_SCHEME_HOST_RE = re.compile(r"^[a-z][a-z0-9+.-]*://[^/]+", re.I)
_HOST_RE = re.compile(r"^[a-z][a-z0-9+.-]*://([^/]+)", re.I)
#: Every parameter dialect collapses to the same marker: {id} :id ${jobId} <int:id> %s
_PARAM_RE = re.compile(r"\{[^}/]*\}|\$\{[^}/]*\}|<[^>/]*>|:[A-Za-z_]\w*|%[sd]")
#: What a hostname can actually hold: letters, digits, dot, hyphen, underscore (a docker-compose
#: service name is a real own host), and an optional port. Nothing else — no {}, no quote, no "+",
#: no space, no "$".
_PLAUSIBLE_HOST_RE = re.compile(r"^[A-Za-z0-9._-]+(?::\d+)?$")


def is_plausible_host(host: str) -> bool:
    """Whether `host` could be a hostname at all — the guard between "we read the host" and "the
    host is not in this file".

    `host_of` reads whatever sits between the scheme and the first slash, and for a URL the code
    BUILDS at runtime that is not a hostname: `${API_HOST}` collapses to `{}`, and a concatenation
    leaves the source text's own quotes and `+` behind. Calling either of those a third party names
    a company that does not exist and drops a real seam out of HTTP matching. A host that fails this
    is unknown, not foreign — the caller must fall back to its un-oriented reading rather than
    assert anything about who serves it."""
    return bool(host) and bool(_PLAUSIBLE_HOST_RE.match(host))


def host_of(raw: str) -> str:
    """The host a written URL points at, lowercased, or "" when it is relative. `canon_path` strips
    this; the point of reading it first is that a call to somebody else's host is a third party, not
    a seam of this solution. Backtick-quoted template literals are the most common way JS builds a
    fetch URL, so the backtick is stripped alongside the ordinary quote chars. Lowercased because a
    hostname is case-insensitive: `API.example.com` and `api.example.com` must compare equal and
    collapse to the same canonical, or the same own host reads as two different third parties.

    Reads whatever sits between the scheme and the first slash, so it is only as trustworthy as what
    it is handed: give it a collapsed expression, never raw source text, and put the result through
    `is_plausible_host` before believing it names anybody."""
    m = _HOST_RE.match((raw or "").strip().strip("`\"'"))
    return m.group(1).lower() if m else ""


def canon_path(raw: str) -> str:
    """Normalise an HTTP path template so a producer and a consumer written in different languages
    land on the same key. Extractors hand in a template; this only normalises dialects."""
    s = (raw or "").strip().strip("\"'")
    s = _SCHEME_HOST_RE.sub("", s)
    s = s.split("?", 1)[0].split("#", 1)[0]
    s = _PARAM_RE.sub("{}", s)
    if not s.startswith("/"):
        s = "/" + s
    s = re.sub(r"/{2,}", "/", s)
    if len(s) > 1:
        s = s.rstrip("/")
    return s.lower()


@dataclass
class Site:
    """One end of a seam, with the evidence that put it there."""
    part: str
    role: str                 # "produces" | "consumes"
    kind: str                 # one of KINDS
    canonical: str            # "/api/jobs/{}" | "jobs.status" | "render:progress" | the literal
    method: str = ""          # http only; empty for every other kind
    file: str = ""            # part-relative
    line: int = 0
    fields: list[str] = field(default_factory=list)
    #: False when a regex rather than a parser produced it — the difference between high and medium.
    parsed: bool = True

    def to_dict(self) -> dict:
        return asdict(self)


#: Why an extractor could not read something. "size" = past the byte limit; "syntax" = the parser
#: refused the file; "no-extractor-for-construct" = the file was read but a call shape in it has no
#: extractor; "extractor-error" = the extractor itself raised, so its whole part is unrepresented.
#: Anything else is a bug, not a new reason.
SKIP_REASONS = ("size", "syntax", "no-extractor-for-construct", "extractor-error")


@dataclass
class Skip:
    """A file or construct the scan could NOT read, and why.

    Without this the scanner goes blind in silence: a source file skipped for size yields no
    evidence AND no gap, so every call into it becomes an "orphan-consumer" whose proposal says
    "no producer was recovered in any part" — a claim about a file that was never opened. UNCHECKED
    only covers extensions with no extractor at all, which is the other half of the same promise."""
    part: str
    file: str                 # part-relative
    reason: str               # one of SKIP_REASONS
    detail: str = ""          # human-readable specifics; never a guess about what was missed
    line: int = 0             # construct-level skips only; 0 for a whole file

    def to_dict(self) -> dict:
        return asdict(self)


def note_skip(skipped: list[Skip] | None, part: str, rel, reason: str,
              detail: str = "", line: int = 0) -> None:
    """Record a blind spot, if the caller asked for them. Extractors call this instead of a bare
    `continue` so nothing is dropped without a trace."""
    if skipped is None:
        return
    skipped.append(Skip(part=part, file=str(rel).replace("\\", "/"), reason=reason,
                        detail=detail, line=line))


#: The one skip set. Five extractors used to carry five different ones, which is why `out/` was
#: scanned while `.next/` was skipped in the same repository — 69 false event sites came from a
#: minified Next.js export bundle. An orientation adds to this; nothing removes from it.
#:
#: `target` is the weakest member and is here on purpose: it is Cargo's and Maven's build output,
#: but unlike `.next` it is not an impossible name for a source directory. Since the set is add-only,
#: a repository with a genuine `target/` source tree has no escape hatch and those files go unread.
#: Kept because the cost is under-reporting one directory in a rare layout, while removing it means
#: scanning a compiled tree in a common one — and a build tree does not merely add noise, it invents
#: seams. Revisit by making the set subtractable per part (an orientation field), not by deleting
#: the entry: the fix for the rare layout is an escape hatch, not a worse default.
SKIP_DIRS = frozenset({"node_modules", ".git", "dist", "build", ".venv", "venv", "__pycache__",
                       ".next", "out", "vendor", "coverage", "docs", ".turbo", ".svelte-kit",
                       "target", ".cache", ".idea", ".vscode"})

#: Beyond this a file is a bundle, not source. Shared so a file cannot be read by one extractor and
#: reported as unreadable by another.
MAX_FILE_BYTES = 200_000


def skip_dirs(extra: list[str] | None = None) -> frozenset[str]:
    """The shared set plus an orientation's build directories. Never mutates the shared set.

    A non-string entry is ignored rather than raising. orientation.json is hand-edited, so
    `"build_dirs": [1]` is the expected malformed case — and the cost of letting it through was not
    one lost rule but the whole solution's map: `_unchecked` calls `is_skipped` OUTSIDE the
    `_guarded` wrapper, so the AttributeError left `scan()` entirely and the endpoint answered
    {"ok": false, "error": "the scan failed…"}. Same reasoning the branch already applied to a
    malformed path_prefixes rule; build_dirs never got it."""
    return SKIP_DIRS | frozenset(e.strip("/") for e in (extra or [])
                                 if isinstance(e, str) and e.strip("/"))


def is_skipped(rel: Path, extra: list[str] | None = None) -> bool:
    """True if a part-relative path sits under any skipped directory. Multi-segment entries such as
    'public/js' are matched as a path prefix, single names as any segment."""
    names = skip_dirs(extra)
    parts = rel.parts
    if any(p in names for p in parts):
        return True
    joined = "/".join(parts)
    return any("/" in n and (joined == n or joined.startswith(n + "/")) for n in names)


#: Directories and filename shapes that hold tests. A test double is not production evidence: an
#: Express mock in a test file otherwise registers as a real HTTP producer, and a source/test pair
#: that share a string become a "cross-repo" literal seam. Excluded everywhere, by every extractor.
_TEST_DIRS = {"tests", "test", "__tests__", "spec", "__mocks__"}


def is_test_path(rel) -> bool:
    p = PurePath(str(rel))
    if any(part.lower() in _TEST_DIRS for part in p.parts[:-1]):
        return True
    name = p.name.lower()
    stem = name.split(".", 1)[0]
    return (".test." in name or ".spec." in name
            or stem.startswith("test_") or stem.endswith("_test") or stem.endswith("_spec"))


def edge_key(site: Site) -> tuple[str, str, str]:
    return (site.kind, site.method.upper(), site.canonical)


@dataclass
class Edge:
    kind: str
    method: str
    canonical: str
    producers: list[Site] = field(default_factory=list)
    consumers: list[Site] = field(default_factory=list)

    @property
    def state(self) -> str:
        if self.producers and self.consumers:
            return "matched"
        return "orphan-consumer" if self.consumers else "unused-producer"

    @property
    def confidence(self) -> str:
        if self.kind == "literal" or self.state != "matched":
            return "low"
        every = [*self.producers, *self.consumers]
        return "high" if all(s.parsed for s in every) else "medium"

    def to_dict(self) -> dict:
        return {"kind": self.kind, "method": self.method, "canonical": self.canonical,
                "state": self.state, "confidence": self.confidence,
                "producers": [s.to_dict() for s in self.producers],
                "consumers": [s.to_dict() for s in self.consumers]}
