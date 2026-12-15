"""What in the OTHER repositories still reads the name this fix just removed?

A project here is several repositories, and they talk to each other over HTTP and JSON at runtime.
Nothing in the gate can see that: the suite runs inside one repository, `siblings.py` checks only
that the others were not *written to*, and every sibling is at the same commit it started at. So a
change that is entirely correct within its own repository can still break the system.

It already happened. Merged PR #118 on `acme-api` renamed the `renderqueuevalues.value` column
to `payload` — a new migration, models and the API's own JavaScript all updated, tests green, a clean
review. `acme-render-v2` fetches those rows from the API over axios and reads `.value` in two
places. Nothing in the merge could have known.

Precision is the whole problem. `value` matches thousands of lines in any JavaScript repository, and
a check that cries wolf gets switched off. So the search is ANCHORED: find the lines in a sibling
that mention the ENTITY this change is about — `renderqueuevalue`, a distinctive name that a grep
finds a handful of times — and only then ask whether the removed field name appears on one of them.
Two coincidences on one line, not one common word anywhere.

The result is ADVISORY, never a veto. Renaming a field is legitimate work — often exactly the
improvement asked for — and the decision that belongs to a human is *how it is rolled out*, not
whether it is allowed. The gate's job here is to make sure nobody merges it without knowing."""
from __future__ import annotations

import re
from typing import Awaitable, Callable

_RC = Callable[[list[str], str], Awaitable[str]]

#: Words that say what a migration DOES, not what it is about — never useful as an anchor.
_BOILERPLATE = {"create", "table", "tables", "column", "columns", "rename", "remove", "delete",
                "update", "change", "alter", "index", "foreign", "unique", "nullable", "default",
                "migration", "migrations", "schema", "controller", "service", "provider", "factory",
                "seeder", "request", "resource", "helper", "helpers", "config", "test", "tests"}

#: An anchor has to be distinctive enough that grepping it in another repository returns a handful of
#: lines rather than a screenful. Six characters is where project nouns start and `user`/`api`/`id`
#: stop.
_MIN_ANCHOR = 6

#: A removed name worth chasing. Two characters would match everything; the cap keeps a minified
#: bundle's mangled tokens out.
_MIN_NAME, _MAX_NAME = 3, 60

#: Only files that a program actually reads at runtime. The first measurement of this check on the
#: real PR returned 3 true readers and 37 lines of an After Effects project template that happens to
#: contain the words "SUBTITLES" and ".value" — the fix is to stop searching files that are not code.
_SOURCE_EXT = {"js", "jsx", "mjs", "cjs", "ts", "tsx", "vue", "svelte", "php", "py", "rb", "go",
               "java", "kt", "cs", "swift", "rs", "sql", "json", "yml", "yaml", "html", "twig",
               "blade", "css", "scss", "env", "sh"}
_NOT_SOURCE_PATH = ("/node_modules/", "/vendor/", "/dist/", "/build/", "/coverage/", "/.git/",
                    ".min.js", ".min.css", "-lock.json", ".lock")

#: How many lines an anchor may match in one repository before it is judged a common word rather
#: than the name of a thing. Self-calibrating: it needs no list of words to ignore, and an anchor
#: that is distinctive HERE but common in a sibling is dropped only for that sibling, where the
#: co-occurrence it was supposed to make meaningful would have been noise anyway.
_ANCHOR_HIT_CAP = 60

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]+")
_QUOTED = re.compile(r"""['"`]([A-Za-z_][A-Za-z0-9_]{2,59})['"`]""")
_PROPERTY = re.compile(r"(?:->|\.|\[['\"])([A-Za-z_][A-Za-z0-9_]{2,59})")


def anchors_for(path: str) -> set[str]:
    """The entity names a changed file is about, from its own path. `app/Renderqueuevalue.php` →
    {renderqueuevalue}; a rename migration → {renderqueuevalues, payload}."""
    stem = (path or "").replace("\\", "/").rsplit("/", 1)[-1].split(".")[0]
    # migration filenames start with a timestamp — the digits carry nothing
    words = [w.lower() for w in _WORD.findall(stem)]
    return {w for w in words if len(w) >= _MIN_ANCHOR and w not in _BOILERPLATE}


def is_source(path: str) -> bool:
    """Is this a file some program reads, rather than an asset that merely contains words?"""
    p = (path or "").replace("\\", "/").lower()
    # git grep reports repo-relative paths, so a top-level `node_modules/…` has no leading slash to
    # match on — normalise one in rather than carrying two spellings of every excluded directory.
    if not p or any(bad in "/" + p for bad in _NOT_SOURCE_PATH):
        return False
    tail = p.rsplit("/", 1)[-1]
    return "." in tail and tail.rsplit(".", 1)[-1] in _SOURCE_EXT


def removed_names(diff_text: str) -> dict[str, set[str]]:
    """`{changed file: names this diff took out of it}`, from `git diff` output.

    A name that also appears on an ADDED line in the same file was moved or re-indented, not removed,
    so it never reaches the result — that is what keeps a reformat from reading as a rename."""
    per_file: dict[str, dict[str, set[str]]] = {}
    current = ""
    for line in (diff_text or "").splitlines():
        if line.startswith("+++ b/"):
            current = line[6:].strip()
            per_file.setdefault(current, {"removed": set(), "added": set()})
            continue
        if not current or line.startswith(("---", "+++", "@@", "diff ", "index ")):
            continue
        if line.startswith("-"):
            bucket = "removed"
        elif line.startswith("+"):
            bucket = "added"
        else:
            continue
        body = line[1:]
        for name in set(_QUOTED.findall(body)) | set(_PROPERTY.findall(body)):
            if _MIN_NAME <= len(name) <= _MAX_NAME:
                per_file[current][bucket].add(name)
    return {f: (v["removed"] - v["added"]) for f, v in per_file.items() if v["removed"] - v["added"]}


def anchored_names(by_file: dict[str, set[str]]) -> dict[str, set[str]]:
    """`{anchor: names removed from the files that anchor names}`.

    Pairing matters as much as the anchor itself. Unioning every anchor with every removed name is
    what let `subtitles` (from one changed page) license a search for `value` (removed from a
    different model) — two unrelated halves of the same commit, recombined into a match that means
    nothing."""
    out: dict[str, set[str]] = {}
    for path, names in (by_file or {}).items():
        for anchor in anchors_for(path):
            out.setdefault(anchor, set())
            out[anchor] |= {n for n in names if n.lower() != anchor}
    return {a: n for a, n in out.items() if n}


def readers_on_line(line: str, anchors: set[str], names: set[str]) -> set[str]:
    """The removed names that appear on a line which ALSO mentions one of the anchors. Both, on one
    line — that co-occurrence is what makes this specific rather than a word search."""
    low = line.lower()
    if not any(a in low for a in anchors):
        return set()
    return {n for n in names if re.search(r"(?<![A-Za-z0-9_])" + re.escape(n) + r"(?![A-Za-z0-9_])", line)}


async def find_drift(changed: list[str], diff_text: str, sibling_roots: dict[str, str], *,
                     run_command: _RC, own_part: str = "", cap: int = 40) -> list[dict]:
    """`[{part, file, line, name, text}]` — the places in OTHER repositories that still read a name
    this change removed. Best-effort: a repository that cannot be searched contributes nothing."""
    pairs = anchored_names(removed_names(diff_text))
    if not pairs:
        return []

    out: list[dict] = []
    for part, root in (sibling_roots or {}).items():
        if not root or part == own_part:
            continue
        for anchor in sorted(pairs):
            names = pairs[anchor]
            try:
                hits = await run_command(["git", "grep", "-n", "-i", "-F", "--", anchor], root)
            except Exception:
                continue
            lines = [h for h in (hits or "").splitlines() if h]
            if len(lines) > _ANCHOR_HIT_CAP:
                continue          # not the name of a thing in this repository — just a common word
            for hit in lines:
                bits = hit.split(":", 2)
                if len(bits) < 3 or not is_source(bits[0]):
                    continue
                path, lineno, text = bits[0], bits[1], bits[2]
                for name in sorted(readers_on_line(text, {anchor}, names)):
                    row = {"part": part, "file": path, "line": lineno, "name": name,
                           "text": text.strip()[:200]}
                    if row not in out:
                        out.append(row)
                    if len(out) >= cap:
                        return out
    return out


def drift_message(rows: list[dict]) -> str:
    """What a human reviewing the delivery is told. Names the readers; does not tell them what to do
    about it, because the answer depends on how they deploy."""
    by_part: dict[str, list[dict]] = {}
    for r in rows:
        by_part.setdefault(r["part"], []).append(r)
    lines = []
    for part, rs in by_part.items():
        lines.append(f"  {part}:")
        for r in rs[:6]:
            lines.append(f"    {r['file']}:{r['line']} still reads `{r['name']}` — {r['text']}")
        if len(rs) > 6:
            lines.append(f"    … and {len(rs) - 6} more")
    return (
        "This change removes names that other repositories in this project still read:\n"
        + "\n".join(lines) + "\n\n"
        "Those repositories talk to this one at runtime, and they are not deployed by this merge. "
        "Whatever reads the old name breaks the moment this ships, unless the rollout is staged — "
        "accept both names for a release, or deploy the readers first. Check the lines above before "
        "merging; this is a warning, not a rejection."
    )
