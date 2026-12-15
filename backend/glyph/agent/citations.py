"""Find the `file:line` citations in free text and check each one against the code.

A claim needs evidence (docs/harness.md, law 5), and a citation is a claim about the code that a
read can settle: the file is there or it is not, the line exists or it is past the end. A benchmark
answer cited `services/queue/worker.js:86-89` and `client.js:190-234` — relative to a part's
root, or only a file name — and nothing read them, so a plausible false claim looked exactly like a
true one. This module does the read. No model is asked; nothing here blocks a run. The caller adds a
note when something did not check out.

It generalises the evidence check `propose_improvements` does for one finding: the same
`resolve_in_root` resolves a path against one repository, here tried across every part of the
project, then by path suffix — because a model quoting a file it read usually quotes the tail of
its path, not the path from the root.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Citation:
    raw: str            # as written (without backticks), e.g. "functions/engine/engine.js:86-89"
    path: str           # "functions/engine/engine.js"
    start: int | None   # 86
    end: int | None     # 89 (== start for a single line)


@dataclass(frozen=True)
class Checked:
    citation: Citation
    status: Literal["ok", "no_such_file", "ambiguous", "line_out_of_range"]
    resolved: str = ""          # absolute path when found
    lines: int | None = None    # the file's line count when found
    #: False when "no_such_file" comes from a suffix search that hit MAX_WALK_FILES: the file may be
    #: in the part the walk did not reach, so the absence is not claimed.
    complete: bool = True


#: A suffix search walks at most this many files per part root. A cited file in a checkout larger
#: than this may go unfound; `Checked.complete` says so rather than calling it missing.
MAX_WALK_FILES = 20_000
#: Directories that hold what nobody writes by hand — dependencies, build output, environments —
#: and hidden directories (`.git` among them). A citation names the project's own code.
SKIP_DIRS = frozenset({".git", "node_modules", "vendor", "dist", "build", ".venv"})
#: Counting the lines of one cited file must not stall on a stray 200 MB artifact. Above this the
#: file's existence is still checked; its line numbers are not.
MAX_FILE_BYTES = 4_000_000
#: The notes list at most this many unconfirmed citations, then "and N more".
MAX_LISTED = 8
#: Fewer citations than this is not an answer that argues from the code; no note.
MIN_CITATIONS = 3

#: Name suffixes that make `name.suffix:N` a host and port, not a file and line. Only consulted
#: for a name without a `/`: `redis.local:6379`, `example.com:8443`.
_HOST_SUFFIXES = frozenset({"com", "net", "org", "io", "co", "dev", "local", "localhost",
                            "localdomain", "internal", "lan", "test", "example", "invalid"})

_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://\S+")
_PATH_CHARS = r"[\w@+~.-]"
_CITE = re.compile(
    r"(?<![\w/.@~+:-])"                                           # not the middle of a token
    rf"(?P<path>/?{_PATH_CHARS}+(?:/{_PATH_CHARS}+)*)"
    r":(?P<start>\d+)(?:[-–](?P<end>\d+))?"                  # :N or :N-M (hyphen or en dash)
    r"(?::\d+)?"                                                  # a column, ignored
    r"(?![\w/])")
_EXT = re.compile(r"\.([A-Za-z][\w+-]*)$")


def squash(text: str) -> str:
    """Collapse runs of whitespace so a quote matches the file it came from.

    A model re-typing a line rarely reproduces its indentation or its internal spacing. Rejecting
    on that would teach it to stop quoting, and a finding with no quote is exactly what this check
    exists to catch."""
    return re.sub(r"\s+", " ", text).strip()


def resolve_in_root(root: str, rel: str, part: str) -> tuple[str, str] | None:
    """(absolute path, repo-relative path) for `rel` inside `root`, or None if it isn't there.

    Three spellings are accepted, because all three are things the model legitimately has in hand:

    * repo-relative (`composer.json`) — the plain case;
    * `<part>/<path>` — the addressing convention the rest of the project layer uses, so a model
      writing `acme-api/composer.json` is following the house style;
    * ABSOLUTE — and this one is not a nicety. On a multi-repo project a session is rooted in ONE
      part, and `FilesTool` widens containment to the sibling roots, so an absolute path is the only
      way to read another part's file and is exactly the string the read result echoes back. Mangling
      it into a relative path and answering "not in that repository" is false, and the correction it
      invites is to drop the evidence — which the tool documents as always accepted. A verified
      finding would become an unevidenced one.

    The repo-relative form comes back too: storing whatever the model typed leaves a path that does
    not exist in the checkout for every consumer downstream."""
    rel = (rel or "").strip()
    if not rel:
        return None
    base = os.path.realpath(root)
    candidates: list[str] = []
    if os.path.isabs(rel):
        candidates.append(rel)
    else:
        stripped = rel.lstrip("/")
        candidates.append(stripped)
        if part and (stripped == part or stripped.startswith(part + "/")):
            candidates.append(stripped[len(part):].lstrip("/"))
    for cand in candidates:
        if not cand:
            continue
        full = os.path.realpath(cand if os.path.isabs(cand) else os.path.join(base, cand))
        if full == base or full.startswith(base + os.sep):
            if os.path.isfile(full):
                return full, os.path.relpath(full, base)
    return None


def _is_path(path: str) -> bool:
    if "/" in path:
        return bool(re.search(r"[A-Za-z]", path))
    ext = _EXT.search(path)
    return bool(ext) and ext.group(1).lower() not in _HOST_SUFFIXES and len(path) > len(ext.group(0))


def find_citations(text: str) -> list[Citation]:
    """Every `path:N` / `path:N-M` in `text`, de-duplicated, in order of appearance.

    Recognised by shape only: a path with a `/` or a dot-extension, then a colon and a line number.
    URLs are removed first (a port is not a line); a time (`12:30`) or `host:port` has no path shape."""
    text = _URL.sub(lambda m: " " * len(m.group(0)), text or "")
    out: list[Citation] = []
    seen: set[tuple] = set()
    for m in _CITE.finditer(text):
        path = m.group("path")
        if path.startswith("~") and not path.startswith("~/"):
            path = path.lstrip("~")      # "~file.js:12" means ABOUT that place, not a file named "~file.js"
        if not _is_path(path):
            continue
        start = int(m.group("start"))
        end = int(m.group("end")) if m.group("end") else start
        key = (path, start, end)
        if key in seen:
            continue
        seen.add(key)
        raw = f"{path}:{start}" + (f"-{end}" if m.group("end") else "")
        out.append(Citation(raw=raw, path=path, start=start, end=end))
    return out


def _walk(base: str) -> tuple[list[str], bool]:
    """Root-relative paths ('/'-separated) of at most MAX_WALK_FILES files; and whether that was all."""
    files: list[str] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        rel_dir = os.path.relpath(dirpath, base)
        for name in sorted(filenames):
            if len(files) >= MAX_WALK_FILES:
                return files, False
            files.append(name if rel_dir == "." else f"{rel_dir}/{name}".replace(os.sep, "/"))
    return files, True


def _count_lines(full: str) -> int | None:
    try:
        if os.path.getsize(full) > MAX_FILE_BYTES:
            return None
        n, last = 0, b""
        with open(full, "rb") as fh:
            while chunk := fh.read(1 << 16):
                n += chunk.count(b"\n")
                last = chunk[-1:]
    except OSError:
        return None
    return n + (1 if last and last != b"\n" else 0)


class _Resolver:
    """Resolution across the project's parts, with one walk per root per `check_citations` call."""

    def __init__(self, roots: list[tuple[str, str]]):
        self.roots = [(name, os.path.realpath(root)) for name, root in roots
                      if root and os.path.isdir(root)]
        self._index: dict[str, tuple[list[str], bool]] = {}

    def _suffix(self, bases: list[str], rel: str) -> tuple[list[str], bool]:
        found: list[str] = []
        complete = True
        for base in bases:
            if base not in self._index:
                self._index[base] = _walk(base)
            files, done = self._index[base]
            complete = complete and done
            for f in files:
                if f == rel or f.endswith("/" + rel):
                    full = os.path.realpath(os.path.join(base, f))
                    if full not in found:
                        found.append(full)
        return found, complete

    def resolve(self, path: str) -> tuple[str, list[str], bool]:
        """(status, [matches], complete) — status is 'ok', 'ambiguous' or 'no_such_file'."""
        def verdict(hits: list[str], complete: bool = True):
            if len(hits) == 1:
                return "ok", hits, True
            if hits:
                return "ambiguous", hits, True
            return "no_such_file", [], complete

        if os.path.isabs(path):
            hits = []
            for _name, base in self.roots:
                got = resolve_in_root(base, path, "")
                if got and got[0] not in hits:
                    hits.append(got[0])
            return verdict(hits)
        rel = os.path.normpath(path).replace(os.sep, "/")
        if rel.startswith("../") or rel in (".", ".."):
            return verdict([])
        # 1. `<part>/<path>`: the part it names, exactly, then by suffix inside that part only.
        for name, base in self.roots:
            if name and (rel == name or rel.startswith(name + "/")):
                rest = rel[len(name):].lstrip("/")
                got = resolve_in_root(base, rest, "") if rest else None
                if got:
                    return verdict([got[0]])
                if rest:
                    hits, complete = self._suffix([base], rest)
                    if hits:
                        return verdict(hits)
                # else: a directory in another part may share the part's name — keep looking
        # 2. relative to a part's root.
        hits = []
        for _name, base in self.roots:
            got = resolve_in_root(base, rel, "")
            if got and got[0] not in hits:
                hits.append(got[0])
        if hits:
            return verdict(hits)
        # 3. the tail of a path, in any part.
        hits, complete = self._suffix([base for _n, base in self.roots], rel)
        return verdict(hits, complete)


def check_citations(cites: list[Citation], roots: list[tuple[str, str]]) -> list[Checked]:
    """Check each citation against `roots` = [(part name, absolute root dir)].

    Resolution order: an absolute path inside a part; `<part>/<path>`; relative to any part's root;
    a unique path suffix inside the parts (a bounded walk skipping SKIP_DIRS and hidden directories).
    Two candidates at the step that finds any → "ambiguous": checking the line against one of them
    would be a guess — unless exactly one of them is a file another citation in the same answer
    resolved to unambiguously (the answer named it in full elsewhere). Then the line (or the range's far end) must exist in the file."""
    resolver = _Resolver(roots)
    resolved = [resolver.resolve(c.path) for c in cites]
    # A bare `engine.js:11` right after `functions/engine/engine.js:80-87` means THAT engine.js,
    # even when another part has one too: the answer itself already said which. Only a file some
    # other citation in the same answer resolved to on its own settles it, and only when it is
    # exactly one of the candidates; otherwise it stays ambiguous.
    named = {hits[0] for status, hits, _c in resolved if status == "ok"}
    counted: dict[str, int | None] = {}
    out: list[Checked] = []
    for c, (status, hits, complete) in zip(cites, resolved):
        if status == "ambiguous":
            mine = [h for h in hits if h in named]
            if len(mine) == 1:
                status, hits = "ok", mine
        if status != "ok":
            out.append(Checked(citation=c, status=status, complete=complete))
            continue
        full = hits[0]
        if full not in counted:
            counted[full] = _count_lines(full)
        lines = counted[full]
        if lines is not None and c.start is not None:
            hi = max(c.start, c.end if c.end is not None else c.start)
            if c.start < 1 or hi > lines:
                out.append(Checked(citation=c, status="line_out_of_range", resolved=full, lines=lines))
                continue
        out.append(Checked(citation=c, status="ok", resolved=full, lines=lines))
    return out


def why_unconfirmed(k: Checked) -> str:
    """Why one citation could not be confirmed, in a few words (for a status other than "ok")."""
    if k.status == "line_out_of_range":
        if k.citation.start is not None and k.citation.start < 1:
            return f"there is no line {k.citation.start}"
        return f"the file has {k.lines} line{'' if k.lines == 1 else 's'}"
    if k.status == "ambiguous":
        return "more than one file in this project matches"
    if not k.complete:
        return f"not found in the files searched (at most {MAX_WALK_FILES:,} per part)"
    return "no such file in this project"


def citation_note(checked: list[Checked], min_citations: int = MIN_CITATIONS,
                  what: str = "answer") -> str | None:
    """One short, neutral note about the citations that did not check out — or None when there are
    fewer than `min_citations` or every one of them did. `what` names the text they came from
    ("answer", "review")."""
    if len(checked) < min_citations:
        return None
    bad = [k for k in checked if k.status != "ok"]
    if not bad:
        return None
    listed = ", ".join(f"`{k.citation.raw}` ({why_unconfirmed(k)})" for k in bad[:MAX_LISTED])
    more = f", and {len(bad) - MAX_LISTED} more" if len(bad) > MAX_LISTED else ""
    n = len(checked)
    return (f"Checked {n} file reference{'' if n == 1 else 's'} in this {what}: {len(bad)} could "
            f"not be confirmed — {listed}{more}.")
