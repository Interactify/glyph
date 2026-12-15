"""Which repository a plan task works in — read off the task's own checks, never asked of anyone.

A project made of several repositories ("parts") records each task's address (`TaskNode.part`); it
is written into the task file. The planner may write it (`task_write`'s `part`); when
it does not, the checks it wrote already say where the work is — `cd /…/api && npm test`, a
`file_exists` on `/…/api/src/x.ts`, or the same relative to the session's working folder
(`cd api && …`), which is where explicit checks run. A task whose checks name no place — many have
none at all — gets no address this way; the planner is asked to write it (plan-task/SKILL.md).
Nothing the person maintains.

Pure functions; they never raise."""
from __future__ import annotations

import os
import re
import shlex

#: A redirect glued to its target (`>/x`, `2>>/x`, `</x`): the target is still a path.
_REDIRECT = re.compile(r"^\d*(?:>>|>|<)")


def _real(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path))


def path_inside(path: str, root: str) -> bool:
    """`path` is `root` or below it — by path boundary, never by prefix: `/x/api-v2` is not in
    `/x/api`. Both are compared as given; resolve them first."""
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


#: What ends one command of a chain; a `cd` after it is a new command's.
_SEPARATORS = {"&&", "||", ";", "|", "&", "(", ")"}


def _absolute(piece: str) -> bool:
    return piece.startswith("/") or piece.startswith("~/")


def _command_paths(cmd: str, base: str = "") -> list[str]:
    """Every absolute path a command names: `cd` targets, arguments, redirect targets and the
    value of an `--opt=/path`. With a `base` — the folder the check runs in — a RELATIVE `cd`
    target is resolved from where the chain stands (`cd api && cd src` is `<base>/api/src`); any
    other relative word (`test` in `npm test`) is not read as a place. Without one, a relative `cd`
    is read only after an absolute one in the same chain; otherwise it is left out: it means nothing
    without the cwd the check will run in."""
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        tokens = cmd.split()               # an unbalanced quote: read it the plain way
    out: list[str] = []
    here = base
    for i, raw in enumerate(tokens):
        t = _REDIRECT.sub("", raw)
        is_cd_target = (i > 0 and tokens[i - 1] == "cd"
                        and (i == 1 or tokens[i - 2] in _SEPARATORS)
                        and t not in _SEPARATORS and t != "-")
        if is_cd_target and here and not _absolute(t):
            here = os.path.normpath(os.path.join(here, t))
            out.append(here)
            continue
        for piece in (t, t.partition("=")[2]):
            if _absolute(piece):
                out.append(piece)
                if is_cd_target:
                    here = piece
                break
    return out


def check_paths(checks, base: str = "") -> list[str]:
    """The paths a task's checks name, in order — absolute ones, and with a `base` the relative
    `cd` targets and file paths resolved from it. `http_ok` names a URL, not a place."""
    out: list[str] = []
    for c in checks or []:
        if not isinstance(c, dict):
            continue
        kind = str(c.get("type") or "").lower()
        if kind == "command":
            out += _command_paths(str(c.get("cmd") or c.get("command") or ""), base)
        elif kind in ("file_exists", "file_contains"):
            p = str(c.get("path") or "")
            if _absolute(p):
                out.append(p)
            elif p and base:
                out.append(os.path.normpath(os.path.join(base, p)))
    return out


def derive_part(node, parts: dict[str, str], base: str = "") -> str:
    """The name of the ONE registered part every part-held path in `node.checks` falls inside, or "".

    A path inside no part at all (`/usr/bin/env`, `/tmp/out.json`) says nothing about where the work
    is and is left out. Paths in two parts — a check spanning repositories — give "", and so does a
    task whose checks name no part: it is then addressed to no repository.
    Roots are compared by real path, so a part reached through a symlink is still that part; when
    parts nest, the deepest root that holds the path is the one it belongs to. A task whose title,
    body or acceptance names ANOTHER part gets "" too (`_names_another_part`). `base`: the folder
    the checks run in (the session's working folder), which gives a relative path its meaning."""
    try:
        roots = [(n, _real(r)) for n, r in (parts or {}).items() if n and r]
        if not roots:
            return ""
        found: set[str] = set()
        for p in check_paths(getattr(node, "checks", None), base):
            rp = _real(p)
            owners = [(len(r), n) for n, r in roots if path_inside(rp, r)]
            if owners:
                found.add(max(owners)[1])
        if len(found) != 1:
            return ""
        part = found.pop()
        return "" if _names_another_part(node, roots, part) else part
    except Exception:
        return ""


#: A word that is an absolute path: its folders are places, not words. Only at a word's start —
#: the `/src` of `api/src` is a relative path's segment, read as words below.
_PATH_TOKEN = re.compile(r"(?<![^\s`'\"(])(?:~/|/)[^\s`'\"(),;]*")


def _names_another_part(node, roots: list[tuple[str, str]], part: str) -> bool:
    """The task's own words — title, body, acceptance — name a registered part other than `part`.

    Its checks may test one side of a change the task says spans two ("Render-fejl (render +
    API-side)" with a check in render only); addressed to render, it would run confined there and
    could not do the other side (final review, 2026-09-26). A part is named by its name as a whole
    word or path segment, in any case; where names overlap (`api`, `api-v2`) the longer one is the
    one named. An absolute path names the part that holds it, never a word among its folders — a
    home folder called `web` is not the part `web`. A part that holds `part` (the project's own
    folder) is not another part: a task naming its project spans nothing."""
    own = dict(roots).get(part, "")
    others = {n for n, r in roots if n != part and r != own and not path_inside(own, r)}
    if not others:
        return False
    text = " ".join(str(getattr(node, f, "") or "") for f in ("title", "body", "acceptance"))
    named: set[str] = set()

    def _by_place(m) -> str:
        rp = _real(m.group(0).rstrip(".:"))
        owners = [(len(r), n) for n, r in roots if path_inside(rp, r)]
        if owners:
            named.add(max(owners)[1])
        return " "
    words = _PATH_TOKEN.sub(_by_place, text).lower()
    taken: list[tuple[int, int]] = []
    for n in sorted({n for n, _r in roots}, key=len, reverse=True):
        for m in re.finditer(rf"(?<![a-z0-9_]){re.escape(n.lower())}(?![a-z0-9_])", words):
            if any(m.start() < e and b < m.end() for b, e in taken):
                continue
            taken.append((m.start(), m.end()))
            named.add(n)
    return bool(named & others)


def backfill_parts(store, slug: str, parts: dict[str, str], base: str = "") -> int:
    """Give every task that has no part the one its checks name (`derive_part`), and write it — for
    trees written before `task_write` took a part. Only an empty part is filled; an address is never
    changed. Each node is read again right before its write, with nothing awaited in between (the
    store has no lock). Returns how many tasks it addressed. Never raises."""
    n = 0
    try:
        for node in store.list_nodes(slug):
            if node.part:
                continue
            found = derive_part(node, parts, base)
            if not found:
                continue
            fresh = store.get_node(slug, node.id)
            if fresh is None or fresh.part:
                continue
            fresh.part = found
            store.write_node(slug, fresh)
            n += 1
    except Exception:
        return n
    return n
