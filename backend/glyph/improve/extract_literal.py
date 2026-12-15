"""The protocol-agnostic backstop: string literals that appear in EXACTLY two parts and nowhere else.
A job type, a status value or a queue topic shared by a producer and a consumer is real evidence of
an agreement even when nothing here understands the transport — and it is the only signal that works
before a transport has an extractor. Always low confidence; never a resolved contract."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

from glyph.knowledge.integrations import MAX_FILE_BYTES, Site, Skip, is_skipped, is_test_path, note_skip

_EXT = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".php", ".go", ".rs", ".rb", ".java",
        ".cs", ".kt", ".swift"}
#: Short or generic strings pair everything with everything. A shared vocabulary token is long and
#: specific, so require both: at least this many characters, and a word-ish shape.
_MIN_LEN = 8
_LITERAL_RE = re.compile(r"""['"]([A-Za-z][\w.:\-]{%d,})['"]""" % (_MIN_LEN - 1))
#: Exactly two parts: one is not evidence, three or more means the token is common, not an agreement.
_PART_COUNT = 2
#: Common platform vocabulary that naturally co-occurs in exactly two parts by chance: HTTP headers,
#: infrastructure literals, license identifiers. This backstop extractor has no domain grammar to lean
#: on, so these would dominate its output if not filtered. Normalized to lowercase at definition time
#: so case-insensitive comparison always works, protecting against future contributors introducing
#: mixed-case entries (e.g., 'X-Correlation-Id') that would silently fail the check.
_DENYLIST = frozenset(s.lower() for s in {
    # HTTP headers
    "content-type",
    "authorization",
    "accept-encoding",
    "user-agent",
    "x-requested-with",
    "cache-control",
    # Infrastructure and environment
    "localhost",
    "node_modules",
    "NODE_ENV",
    "development",
    "production",
    "undefined",
    # License identifiers
    "Apache-2.0",
    "BSD-3-Clause",
})


#: Every dependency-manifest key whose NAMES are package names rather than versions or scripts.
_DEP_SECTIONS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")


def _declared_dependencies(parts: dict[str, str | Path]) -> frozenset[str]:
    """Package names the repositories themselves declare, lowercased.

    Two repos depending on the same package both contain its name, so this backstop read it as a
    cross-repo seam: `framer-motion` and `socket.io-client` were reported as integrations on a real
    solution, since the only filter here is a length floor of 8 characters.

    Read out of the repositories rather than guessed. A hand-maintained stoplist would need someone
    to think of every package in advance and would go stale; a name a part DECLARES as a dependency
    is a package by the repository's own account. Deliberately narrow — a literal that merely looks
    like a package name is untouched, and `renderQueueChannel` is in nobody's manifest.

    A manifest that will not parse costs its own names and nothing else; the extractor still runs."""
    names: set[str] = set()
    for root in parts.values():
        manifest = Path(root) / "package.json"
        try:
            data = json.loads(manifest.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for section in _DEP_SECTIONS:
            block = data.get(section)
            if isinstance(block, dict):
                names.update(str(k).lower() for k in block)
    return frozenset(names)


def extract_all(parts: dict[str, str | Path], *, skipped: list[Skip] | None = None,
                 build_dirs: dict[str, list[str]] | None = None) -> list[Site]:
    hits: dict[str, dict[str, tuple[str, int]]] = defaultdict(dict)
    declared = _declared_dependencies(parts)
    for part, root in parts.items():
        root = Path(root)
        part_build_dirs = (build_dirs or {}).get(part)
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix not in _EXT:
                continue
            relp = path.relative_to(root)
            if is_skipped(relp, part_build_dirs) or is_test_path(relp):
                continue
            try:
                size = path.stat().st_size
                if size > MAX_FILE_BYTES:
                    note_skip(skipped, part, relp, "size",
                              f"{size} bytes is over the {MAX_FILE_BYTES}-byte read limit")
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            rel = str(relp).replace("\\", "/")
            for n, line in enumerate(text.splitlines(), start=1):
                for m in _LITERAL_RE.finditer(line):
                    hits[m.group(1)].setdefault(part, (rel, n))

    out: list[Site] = []
    for literal, where in sorted(hits.items()):
        if len(where) != _PART_COUNT:
            continue
        if literal.lower() in _DENYLIST or literal.lower() in declared:
            continue
        # Neither end is the producer in any meaningful sense. Assign roles alphabetically by part
        # name so the result is deterministic and independent of registration order. This is a display
        # tie-break and not a claim about direction.
        sorted_parts = sorted(where.keys())
        for role, part in zip(("produces", "consumes"), sorted_parts):
            rel, line = where[part]
            out.append(Site(part=part, role=role, kind="literal", canonical=literal,
                            file=rel, line=line, parsed=False))
    return out
