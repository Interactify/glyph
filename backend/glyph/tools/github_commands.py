"""The shell and the python tool are no side door around the `github` tool.

An agent that cannot close an issue or merge a PR through the tool reaches for `gh` — logged in as
whoever set up the machine, not Glyph's bot, and outside the repository's autonomy dial. Or it merges
the PR branch locally and `git push`es the base. Both were seen (session bcce9515, Acme).

Recognised by what a command RUNS, parsed as the GUI gate parses (glyph.tools.gui_commands):
through `;`/`&&`/pipes, `$(…)`, `sh -c '…'`, heredocs fed to a shell, and `env`/`sudo`/assignments.
`echo "gh pr merge 7"` runs nothing and is not refused.
"""
from __future__ import annotations

import ast
import os
import re
import shlex

GH_REFUSAL = ("use the github tool (merge_pr/close_issue) — it acts as Glyph's bot, "
              "under this repo's rules")

_MAX_DEPTH = 6


def simple_commands(command: str, cwd: str) -> list[tuple[list[str], str]]:
    """Every simple command `command` runs, unwrapped, each with the directory it runs in (a `cd`
    earlier in the same command moves it)."""
    return _walk(command or "", cwd or os.getcwd(), 0)


def _walk(command: str, cwd: str, depth: int) -> list[tuple[list[str], str]]:
    from glyph.tools import gui_commands as g
    if depth > _MAX_DEPTH or not command.strip():
        return []
    out: list[tuple[list[str], str]] = []
    text, heredocs = g._take_heredocs(command)
    for owner, body in heredocs:
        cmds = g._simple_commands(g._take_substitutions(owner)[0])
        argv, _ = g._unwrap(list(cmds[-1]) if cmds else [], g._Ctx(cwd=cwd))
        if argv and g._base(argv[0]) in g._SHELLS:
            out += _walk(body, cwd, depth + 1)
    text, subs = g._take_substitutions(text)
    for sub in subs:
        out += _walk(sub, cwd, depth + 1)
    here = cwd
    for argv in g._simple_commands(text):
        argv, _ = g._unwrap(argv, g._Ctx(cwd=here))
        if not argv:
            continue
        name = g._base(argv[0])
        if name == "cd":
            if len(argv) > 1 and not argv[1].startswith("-"):
                here = _abs(argv[1], here)
            continue
        if name in g._SHELLS:
            script = _shell_c(argv[1:])
            if script:
                out += _walk(script, here, depth + 1)
            continue
        out.append((argv, here))
    return out


def _abs(path: str, cwd: str) -> str:
    p = os.path.expanduser(path)
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(cwd, p))


def _shell_c(rest: list[str]) -> str | None:
    for i, t in enumerate(rest):
        if t.startswith("-") and not t.startswith("--") and "c" in t[1:]:
            return next((u for u in rest[i + 1:] if not u.startswith("-")), None)
    return None


# --- gh ------------------------------------------------------------------------------------------

#: `gh` global flags that take a value (`gh -R owner/repo pr merge 7`).
_GH_GLOBAL_ARG = frozenset({"-R", "--repo", "--hostname"})
_CLOSING_SUB = {("pr", "merge"), ("pr", "close"), ("issue", "close"), ("issue", "reopen")}
_API_MERGE = re.compile(r"(?:^|/)(?:merges|pulls/[^/]+/merge)/?$")
_API_STATE = re.compile(r"(?:^|/)(?:issues|pulls)/[^/]+/?$")


def _gh_argv_closing(argv: list[str]) -> str | None:
    if not argv or os.path.basename(argv[0]) != "gh":
        return None
    words: list[str] = []
    i = 1
    while i < len(argv):
        t = argv[i]
        if t in _GH_GLOBAL_ARG:
            i += 2
            continue
        words.append(t)
        i += 1
    positional = [w for w in words if not w.startswith("-")]
    if tuple(positional[:2]) in _CLOSING_SUB:
        return f"gh {positional[0]} {positional[1]}"
    if positional[:1] != ["api"]:
        return None
    method = ""
    for k, w in enumerate(words):
        if w in ("-X", "--method") and k + 1 < len(words):
            method = words[k + 1].upper()
        elif w.startswith("-X") and len(w) > 2:
            method = w[2:].upper()
        elif w.startswith("--method="):
            method = w.split("=", 1)[1].upper()
    # the endpoint: the first positional after `api` that is not a flag's value
    endpoint = ""
    k = 0
    while k < len(words):
        w = words[k]
        if w in ("-X", "--method", "-f", "-F", "--field", "--raw-field", "-H", "--header",
                 "--input", "-q", "--jq", "-t", "--template", "--cache", "--hostname", "-p",
                 "--preview"):
            k += 2
            continue
        if not w.startswith("-") and w != "api":
            endpoint = w.split("?", 1)[0]
            break
        k += 1
    if _API_MERGE.search(endpoint):
        return "gh api merge"
    if _API_STATE.search(endpoint) and method == "PATCH":
        return "gh api state change"
    return None


def gh_closing(command: str, cwd: str | None = None) -> str | None:
    """What in `command` merges or closes/reopens on GitHub through `gh`, or None."""
    if "gh" not in (command or ""):
        return None
    for argv, _here in simple_commands(command, cwd or os.getcwd()):
        found = _gh_argv_closing(argv)
        if found:
            return found
    return None


def code_commands(code: str) -> list[str]:
    """The shell commands a python snippet spells out: each string literal that names `gh`/`git`,
    and each list/tuple of string literals (an argv) joined as a command line. Read, not run — an
    argv assembled at runtime from variables is not seen (the python tool can do anything; this
    closes the obvious door, the one a model walks through)."""
    out: list[str] = []
    try:
        tree = ast.parse(code or "")
    except SyntaxError:
        return [m.group(2) for m in re.finditer(r"(['\"])((?:gh|git)\s[^'\"\n]*)\1", code or "")]
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts and all(
                isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts):
            words = [e.value for e in node.elts]
            if os.path.basename(words[0]) in ("gh", "git"):
                out.append(shlex.join(words))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if re.search(r"(?:^|[\s;&|(])(?:gh|git)\s", node.value):
                out.append(node.value)
    return out


def code_gh_closing(code: str) -> str | None:
    for cmd in code_commands(code):
        found = gh_closing(cmd)
        if found:
            return found
    return None


# --- git push ------------------------------------------------------------------------------------

_PUSH_OPT_ARG = frozenset({"--repo", "-o", "--push-option", "--receive-pack", "--exec"})
_GIT_GLOBAL_ARG = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path",
                             "--config-env"})


def git_pushes(command: str, cwd: str | None = None) -> list[tuple[str, str | None]]:
    """`(directory, refspec)` for every branch a `git push` in `command` sends: None for "the current
    branch" (no refspec given), `--all`/`--mirror` for every branch. Deletions and tag-only pushes
    are left out — they land no one's work on a branch."""
    if "push" not in (command or ""):
        return []
    out: list[tuple[str, str | None]] = []
    for argv, here in simple_commands(command, cwd or os.getcwd()):
        if not argv or os.path.basename(argv[0]) != "git":
            continue
        i, where = 1, here
        while i < len(argv) and argv[i].startswith("-"):
            if argv[i] in _GIT_GLOBAL_ARG:
                if argv[i] == "-C" and i + 1 < len(argv):
                    where = _abs(argv[i + 1], where)
                i += 2
            else:
                i += 1
        if i >= len(argv) or argv[i] != "push":
            continue
        rest = argv[i + 1:]
        positional: list[str] = []
        flags: set[str] = set()
        k = 0
        while k < len(rest):
            t = rest[k]
            if t in _PUSH_OPT_ARG:
                k += 2
                continue
            if t.startswith("-") and not t.startswith("+"):
                flags.add(t.split("=", 1)[0])
                k += 1
                continue
            positional.append(t)
            k += 1
        if flags & {"--delete", "-d"}:
            continue
        if flags & {"--all", "--mirror", "--branches"}:
            out.append((where, "--all"))
            continue
        specs = [s for s in positional[1:] if not s.startswith(":")]
        if flags & {"--tags"} and not specs:
            continue
        if not specs:
            out.append((where, None))
        else:
            out.extend((where, s) for s in specs)
    return out
