"""Does a shell command drive apps on the screen? (Computer use; acceptance run 1.)

In the person's first acceptance run the agent went around computer use's whole guard through the
shell: `open -a Calculator`, then `osascript … tell application "System Events" to keystroke`,
then System Events again to read the window. No card, no app scope, and focus stolen. A command
like that acts AS the person on their screen, with their identity and every app they have open.
So it is recognised the way privilege is (memory privilege-is-identity-not-a-keyword): by what the
command RUNS, never by a word somewhere in its text. `echo osascript` and
`grep "tell application" notes.md` run nothing; `sh -c 'open -a X'` does.

`drives_gui(command)` parses the command into its simple commands — through `;`, `&&`, `||`,
pipes, newlines, `$(…)` and backticks, heredocs, and the wrappers that run another command (`sh -c`,
`bash -lc`, `env`, `sudo`, `nohup`, `exec`, `command`, `xargs`, `find -exec`, `eval`, …) — and
names the first one that drives the GUI:

- `osascript` / `osacompile` (AppleScript and JXA), and running a `.scpt`/`.applescript` file;
- `open` of an app: `-a`, `-b`, a path ending in `.app`, or a file that runs when opened
  (`.command`, `.sh`, `.workflow`, `.scpt`, …). `open README.md` and `open http://…` do not;
- `automator`, `shortcuts run`, `cliclick`;
- inline interpreter code (`python -c`, `node -e`, a heredoc fed to one) that calls any of these or
  speaks AppleScript (`tell application`, System Events, NSAppleScript).

It returns a short name of what it found, or None.

It refuses what it FINDS, never what it cannot read. A script it cannot read — missing because the
same command creates it, too large, nested too deep — is let through: that rule caught no attempt
to go around the guard in a month of sessions and refused about 62 ordinary commands (`swift
build`, compile-then-run, winetricks), while every real GUI command it stopped was found by
reading (2026-09-26). What stays is the boundary: a command that certainly operates an app.
"""
from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, replace
from typing import Optional

_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish", "tcsh", "csh"})
_INTERPRETERS = re.compile(r"^(python[\d.]*|pypy[\d.]*|node|nodejs|deno|bun|perl[\d.]*|ruby|swift|php|"
                           r"osascript|jxa)$")
_SCRIPT_FILE = (".scpt", ".scptd", ".applescript", ".jxa")
#: Files `open` RUNS rather than shows: an app, a script Terminal executes, a workflow, a shortcut.
_OPEN_RUNS = (".app", ".command", ".sh", ".tool", ".terminal", ".workflow", ".shortcut",
              *_SCRIPT_FILE)
#: What inline interpreter code (or a heredoc fed to an interpreter) must not do.
_CODE_GUI = re.compile(
    r"\bosascript\b|\bosacompile\b|tell\s+(?:application|app)\b|System\s+Events|NSAppleScript|"
    r"OSAScript|\bcliclick\b|\bautomator\b|shortcuts['\",\s]+run\b|"
    r"['\"]open['\"]\s*,\s*['\"]-[a-z]*[ab]['\"]|\bopen\s+-[a-z]*[ab]\b|CGEventPost|\bpyautogui\b|"
    r"\bpynput\b|\bappscript\b", re.IGNORECASE)
_SHELL_EXT = (".sh", ".bash", ".zsh", ".command")
#: A quoted script path inside interpreter code (`subprocess.run(['bash', 'x.sh'])`).
_CODE_SCRIPT = re.compile(r"['\"]([^'\"\n]+\.(?:sh|bash|zsh|command|py|js|mjs|cjs|pl|rb))['\"]")
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_.-]*)\2")
_REDIRECT = frozenset({"<", ">", ">>", "<<", "<<<", ">&", "<&", "&>", "&>>", ">|", "<>"})
_MAX_DEPTH = 8


@dataclass(frozen=True)
class _Ctx:
    """Where a command runs (`cwd`, for its relative script paths), how deep the parse is, how many
    script FILES deep (a script that runs a script…), and the files the same command writes from a
    heredoc before it runs them (`cat > x.sh <<EOF … EOF; bash x.sh`)."""
    cwd: str = ""
    depth: int = 0
    #: The session's project folder: an app bundle built inside it is the work, not an app on the
    #: person's screen, and `open` may start it (Waine, 26/9 — refused, a run stuck on relaunching
    #: the app it had just built).
    project: str = ""
    scripts: int = 0
    written: tuple[tuple[str, str], ...] = ()

    def deeper(self) -> "_Ctx":
        return replace(self, depth=self.depth + 1)


def drives_gui(command: str, cwd: Optional[str] = None, _ctx: Optional[_Ctx] = None,
               project: Optional[str] = None) -> Optional[str]:
    """What in `command` drives apps on the screen, or None. `cwd` is where it runs: a script file it
    runs (`bash x.sh`, `./x.sh`, `source x.sh`, `python x.py`, a shebang file) is READ and checked
    the same way, to a depth of three scripts; one that cannot be read is not held against it."""
    ctx = _ctx or _Ctx(cwd=cwd or os.getcwd(), project=project or "")
    if not command or ctx.depth > _MAX_DEPTH:
        return None
    text, heredocs = _take_heredocs(command)
    written = list(ctx.written)
    for owner, body in heredocs:
        target = _redirect_target(owner)
        if target:
            written.append((_abspath(target, ctx.cwd), body))
    ctx = replace(ctx, written=tuple(written))
    for owner, body in heredocs:
        found = _heredoc(owner, body, ctx)
        if found:
            return found
    text, subs = _take_substitutions(text)
    for sub in subs:
        found = drives_gui(sub, _ctx=ctx.deeper())
        if found:
            return found
    for argv in _simple_commands(text):
        if argv and argv[0] in ("cd", "pushd"):
            ctx = replace(ctx, cwd=_cd(argv[1:], ctx.cwd))
            continue
        found = _simple(argv, ctx)
        if found:
            return found
    return None


def _cd(args: list[str], cwd: str) -> str:
    """Where a `cd` in the command leaves the rest of it — "" when that cannot be known (`cd -`,
    `cd $DIR`), so a relative path after it is never taken to be inside the project."""
    words = [a for a in args if not a.startswith("-") or a == "-"]
    target = words[0] if words else "~"
    if target == "-" or "$" in target or "`" in target or not cwd and not target.startswith(("/", "~")):
        return ""
    return os.path.normpath(os.path.join(cwd, os.path.expanduser(target)))


def _own_app(path: str, ctx: _Ctx) -> bool:
    """An `.app` bundle inside the session's project folder — the thing being built. Resolved through
    symlinks, so a link in the project to /Applications/Calculator.app is not one. A project folder
    that is the home folder or `/` holds every app, so it holds none of them."""
    if not ctx.project or not path.casefold().rstrip("/").endswith(".app"):
        return False
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        if not ctx.cwd:
            return False
        path = os.path.join(ctx.cwd, path)
    root = os.path.realpath(ctx.project)
    if root in ("/", os.path.realpath(os.path.expanduser("~"))):
        return False
    return os.path.realpath(path).startswith(root + os.sep)


# ---- script files ------------------------------------------------------------------------------

#: winetricks, a shell script Wine setups depend on, is 830 KB: at 512 KB it could not be run at all
#: (26/9). Reading a few MB of text for GUI calls costs milliseconds.
MAX_SCRIPT_BYTES = 4_000_000
MAX_SCRIPT_DEPTH = 3
_BINARY_MAGIC = (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce",
                 b"\xca\xfe\xba\xbe", b"\x7fELF")


def _abspath(path: str, cwd: str) -> str:
    p = os.path.expanduser(path)
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(cwd or os.getcwd(), p))


def _redirect_target(owner_line: str) -> Optional[str]:
    toks = _tokens(owner_line)
    for i, t in enumerate(toks[:-1]):
        if t in (">", ">>", ">|"):
            return toks[i + 1]
    return None


def _read_script(path: str, ctx: _Ctx) -> tuple[Optional[str], Optional[str]]:
    """(the script's text, None); ("", None) when there is nothing to read in it. A compiled program is not a
    script: ("", None)."""
    full = _abspath(path, ctx.cwd)
    for wpath, body in reversed(ctx.written):
        if wpath == full:
            return body, None
    try:
        size = os.path.getsize(full)
        if size > MAX_SCRIPT_BYTES:
            return "", None                # too large to read: nothing found in it
        with open(full, "rb") as f:
            raw = f.read(MAX_SCRIPT_BYTES + 1)
    except OSError:
        return "", None                    # missing (the command may create it) or unreadable
    if raw.startswith(_BINARY_MAGIC):
        return "", None
    return raw.decode("utf-8", "replace"), None


def _script(path: str, kind: str, ctx: _Ctx) -> Optional[str]:
    """Check a script file a command runs. `kind`: "shell" (bash/sh/source), "code" (python/node/…),
    or "auto" (run as a program: its shebang decides; none means the shell runs it)."""
    if ctx.scripts >= MAX_SCRIPT_DEPTH:
        return None                        # deeper than this is not followed
    text, why = _read_script(path, ctx)
    if why:
        return why
    if not text:
        return None
    inner = replace(ctx, scripts=ctx.scripts + 1, depth=0)
    if kind == "auto":
        kind = "shell"
        first = text.split("\n", 1)[0]
        if first.startswith("#!"):
            words = first[2:].split()
            prog = _base(words[0]) if words else ""
            if prog == "env":
                prog = _base(next((w for w in words[1:] if not w.startswith("-") and not _ASSIGN.match(w)), ""))
            if prog in ("osascript", "osacompile"):
                return prog
            kind = "shell" if prog in _SHELLS else "code"
    return drives_gui(text, _ctx=inner) if kind == "shell" else _code(text, inner)


def _code(code: str, ctx: _Ctx) -> Optional[str]:
    """Interpreter code: a GUI call in it, or a script file it names and runs (a quoted `x.sh`)."""
    if _CODE_GUI.search(code):
        return "GUI automation inside interpreter code"
    for m in _CODE_SCRIPT.finditer(code):
        path = m.group(1)
        if not os.path.exists(_abspath(path, ctx.cwd)) and not any(
                w == _abspath(path, ctx.cwd) for w, _b in ctx.written):
            continue                   # a name the code writes, or text — not a script it runs
        low = path.casefold()
        kind = "shell" if low.endswith(_SHELL_EXT) else "code"
        found = _script(path, kind, ctx)
        if found:
            return found
    return None


# ---- splitting ---------------------------------------------------------------------------------

def _take_heredocs(command: str) -> tuple[str, list[tuple[str, str]]]:
    """(the command without heredoc bodies, [(the line that opened it, its body)])."""
    lines = command.split("\n")
    out: list[str] = []
    docs: list[tuple[str, str]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        for m in _HEREDOC.finditer(line):
            if line[max(0, m.start() - 1):m.start()] == "<":      # `<<<` is a here-string
                continue
            strip, word = m.group(1) == "-", m.group(3)
            body: list[str] = []
            while i < len(lines):
                end = lines[i].lstrip("\t") if strip else lines[i]
                i += 1
                if end.strip() == word:
                    break
                body.append(lines[i - 1])
            docs.append((line[:m.start()], "\n".join(body)))
    return "\n".join(out), docs


def _take_substitutions(text: str) -> tuple[str, list[str]]:
    """Pull `$(…)` and backtick bodies out (outside single quotes), leaving a placeholder word."""
    subs: list[str] = []
    out: list[str] = []
    i, n, quote = 0, len(text), ""
    while i < n:
        ch = text[i]
        if quote == "'":
            out.append(ch)
            if ch == "'":
                quote = ""
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            out.append(text[i:i + 2])
            i += 2
            continue
        if ch == "'" and quote != '"':
            quote = "'"
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            quote = "" if quote == '"' else '"'
            out.append(ch)
            i += 1
            continue
        if ch == "$" and text[i + 1:i + 2] == "(" and text[i + 2:i + 3] != "(":
            depth, j = 1, i + 2
            while j < n and depth:
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                j += 1
            subs.append(text[i + 2:j - 1])
            out.append("SUBST")
            i = j
            continue
        if ch == "`":
            j = text.find("`", i + 1)
            j = n if j < 0 else j
            subs.append(text[i + 1:j])
            out.append("SUBST")
            i = j + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out), subs


def _unquoted_newlines_to_semicolons(text: str) -> str:
    out: list[str] = []
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text) and quote != "'":
            if text[i + 1] == "\n":           # a line continuation
                i += 2
                continue
            out.append(text[i:i + 2])
            i += 2
            continue
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "\n":
            out.append(" ; ")
            i += 1
            continue
        elif ch == "#" and (not out or out[-1][-1:] in " \t;&|()"):
            # A comment: `#` starting a word runs to the end of the line, as in the shell. Read as
            # words, winetricks' `# … (https://github.com/…)` became a program to run (26/9).
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _tokens(text: str) -> list[str]:
    text = _unquoted_newlines_to_semicolons(text)
    try:
        lex = shlex.shlex(text, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        return list(lex)
    except ValueError:                        # unbalanced quotes: read it as plain words
        return text.split()


def _is_operator(tok: str) -> bool:
    return bool(tok) and all(c in "();<>|&" for c in tok)


def _simple_commands(text: str) -> list[list[str]]:
    cmds: list[list[str]] = []
    cur: list[str] = []
    skip_next = False
    for tok in _tokens(text):
        if skip_next:
            skip_next = False
            continue
        if _is_operator(tok):
            if tok in _REDIRECT or (tok.startswith((">", "<")) and tok not in ("<(", ">(")):
                skip_next = True              # the redirect's target is a file name, not a command
                # `2>&1` tokenises as `2`, `>&`, `1`: the `2` is a file descriptor, not an argument.
                # Kept, `swift --version 2>&1` read `2` as a script it could not find (26/9).
                if cur and cur[-1].isdigit():
                    cur.pop()
                continue
            if cur:
                cmds.append(cur)
            cur = []
            continue
        cur.append(tok)
    if cur:
        cmds.append(cur)
    return cmds


# ---- one simple command ------------------------------------------------------------------------

def _base(word: str) -> str:
    return os.path.basename(word.rstrip("/")).casefold()


def _skip_opts(argv: list[str], with_arg: frozenset[str]) -> list[str]:
    i = 0
    while i < len(argv) and argv[i].startswith("-") and argv[i] != "-":
        if argv[i] == "--":
            return argv[i + 1:]
        i += 2 if argv[i] in with_arg else 1
    return argv[i:]


def _unwrap(argv: list[str], ctx: _Ctx) -> tuple[list[str], Optional[str]]:
    """Strip what only RUNS another command (assignments, env, sudo, nohup, …) — the command left,
    or a finding made on the way (`env -S '…'`, `eval …`)."""
    for _ in range(12):
        while argv and _ASSIGN.match(argv[0]):
            argv = argv[1:]
        if not argv:
            return argv, None
        name, rest = _base(argv[0]), argv[1:]
        if name == "env":
            i = 0
            while i < len(rest):
                t = rest[i]
                if t in ("-S", "--split-string") and i + 1 < len(rest):
                    return [], drives_gui(rest[i + 1], _ctx=ctx.deeper())
                if t in ("-u", "-P", "-C", "--unset", "--chdir"):
                    i += 2
                elif t.startswith("-") or _ASSIGN.match(t):
                    i += 1
                else:
                    break
            argv = rest[i:]
        elif name in ("sudo", "doas"):
            argv = _skip_opts(rest, frozenset({"-u", "-g", "-h", "-p", "-C", "-r", "-t", "-U", "-D",
                                               "--user", "--group", "--host", "--prompt"}))
        elif name in ("nohup", "time", "exec", "builtin", "caffeinate", "stdbuf", "unbuffer"):
            argv = _skip_opts(rest, frozenset({"-w", "-t", "-a", "-i", "-o", "-e"} if name in
                                              ("caffeinate", "stdbuf", "exec") else frozenset()))
        elif name == "nice":
            argv = _skip_opts(rest, frozenset({"-n"}))
        elif name in ("timeout", "gtimeout"):
            rest = _skip_opts(rest, frozenset({"-s", "-k", "--signal", "--kill-after"}))
            argv = rest[1:]
        elif name == "arch":
            argv = _skip_opts(rest, frozenset({"-arch"}))
        elif name == "xcrun":
            argv = _skip_opts(rest, frozenset({"--sdk", "--toolchain", "-sdk", "-toolchain"}))
        elif name == "command":
            if rest and rest[0] in ("-v", "-V"):
                return [], None               # a lookup, not a run
            argv = _skip_opts(rest, frozenset())
        elif name == "xargs":
            argv = _skip_opts(rest, frozenset({"-I", "-J", "-n", "-P", "-L", "-s", "-E", "-d", "-R",
                                               "-S"}))
        elif name == "eval":
            return [], drives_gui(" ".join(rest), _ctx=ctx.deeper())
        else:
            return argv, None
    return argv, None


def _simple(argv: list[str], ctx: _Ctx) -> Optional[str]:
    argv, found = _unwrap(argv, ctx)
    if found or not argv:
        return found
    name, rest = _base(argv[0]), argv[1:]
    if name in ("osascript", "osacompile"):
        return name
    if name in ("automator", "cliclick"):
        return name
    if name == "shortcuts":
        args = _skip_opts(rest, frozenset())
        return "shortcuts run" if args[:1] == ["run"] else None
    if argv[0].casefold().rstrip("/").endswith(_SCRIPT_FILE):
        return "an AppleScript file"
    if name == "open":
        return _open(rest, ctx)
    if name in _SHELLS:
        return _shell(rest, ctx)
    if name == "find":
        for i, t in enumerate(rest):
            if t in ("-exec", "-execdir", "-ok", "-okdir"):
                sub: list[str] = []
                for u in rest[i + 1:]:
                    if u in (";", "+", "\\;"):
                        break
                    sub.append(u)
                # `{}` is what find found: an app or a runnable file when its pattern says so
                runs = any(u.casefold().rstrip("*/").endswith(_OPEN_RUNS) for u in rest[:i])
                sub = [("found.app" if (u == "{}" and runs) else u) for u in sub]
                found = _simple(sub, ctx.deeper())
                if found:
                    return found
        return None
    if name in ("source", "."):
        return _script(rest[0], "shell", ctx) if rest else None
    if _INTERPRETERS.match(name):
        return _interpreter(name, rest, ctx)
    if "/" in argv[0]:
        # A program run by its path: a script is read (its shebang decides how), a compiled
        # program is not a script.
        return _script(argv[0], "auto", ctx)
    return None


#: Interpreter options that take the next word as their value (not a script path).
_INTERP_OPT_ARG = frozenset({"-W", "-X", "-Q", "-r", "--require", "-I", "-M", "--loader", "--import",
                             "-C", "--input-type", "--env-file"})


#: Interpreters that are also build tools: their first word is a subcommand, not a script. `swift
#: build` read `build` as a script it could not read and refused every Swift build (Waine, 26/9 —
#: 17 refusals, then a `build` symlink planted in the project to get past the check).
_SUBCOMMANDS = {
    "swift": frozenset({"build", "test", "run", "package", "sdk", "format", "repl", "help"}),
    "bun": frozenset({"install", "i", "add", "a", "remove", "rm", "update", "upgrade", "run", "x",
                      "test", "build", "create", "init", "pm", "link", "unlink", "outdated",
                      "publish", "patch", "audit", "info", "exec", "why", "help"}),
    "deno": frozenset({"run", "task", "test", "fmt", "lint", "check", "compile", "install",
                       "uninstall", "cache", "eval", "repl", "info", "doc", "bench", "serve", "add",
                       "remove", "upgrade", "init", "jupyter", "publish", "coverage", "types",
                       "outdated", "clean", "help"}),
}


def _subcommand(name: str, rest: list[str], ctx: _Ctx) -> tuple[bool, Optional[str]]:
    """(handled, found) for an interpreter's subcommand. `run` names a script only when the word
    after it looks like a file (`bun run ./x.ts`, `deno run main.ts`); `bun run dev` is a
    package.json script and `swift run App` a product. `deno eval` takes code."""
    words = [t for t in rest if not t.startswith("-")]
    sub = words[0] if words else None
    if name not in _SUBCOMMANDS or sub not in _SUBCOMMANDS[name]:
        return False, None
    after = words[1] if len(words) > 1 else None
    if name == "deno" and sub == "eval" and after:
        return True, _code(after, ctx)
    if name in ("bun", "deno") and sub == "run" and after and ("/" in after or "." in after):
        return True, _script(after, "code", ctx)
    return True, None


def _interpreter(name: str, rest: list[str], ctx: _Ctx) -> Optional[str]:
    """Inline code (`-c`/`-e`) is read for GUI calls; otherwise the script file it runs is read."""
    handled, found = _subcommand(name, rest, ctx)
    if handled:
        return found
    i = 0
    while i < len(rest):
        t = rest[i]
        if t in ("-c", "-e", "-E", "--eval", "-p", "--print"):
            if i + 1 < len(rest):
                found = _code(rest[i + 1], ctx)
                return f"{found} ({name})" if found else None
            return None
        if t in ("-m",):
            return None                    # a module by name: not a file this parser can read
        if t == "-" or t == "--":
            return None                    # stdin (a heredoc is read by _heredoc)
        if t.startswith("-"):
            i += 2 if t in _INTERP_OPT_ARG else 1
            continue
        return _script(t, "code", ctx)     # the script file: the first word that is not an option
    return None


def _open(rest: list[str], ctx: _Ctx) -> Optional[str]:
    """`open` runs an app when told which (-a/-b), or when what it opens runs. Starting an app
    bundle built inside the project (`open waine-app/Waine.app`, `open -a ./build/X.app`) is
    running the work, the way a dev server is; an installed app, a bundle id, or a script is not."""
    i = 0
    while i < len(rest):
        t = rest[i]
        if t == "--args":
            break
        if t.startswith("--"):
            if t in ("--env", "--stdin", "--stdout", "--stderr", "--url"):
                i += 1
            i += 1
            continue
        if t.startswith("-") and len(t) > 1:
            flags = t[1:]
            if "b" in flags:
                return "open -a/-b (an app)"
            if "a" in flags:
                app = rest[i + 1] if i + 1 < len(rest) else ""
                if not _own_app(app, ctx):
                    return "open -a/-b (an app)"
                i += 2
                continue
            if flags in ("u",):
                i += 1
            i += 1
            continue
        low = t.casefold().rstrip("/")
        if "://" not in low and low.endswith(_OPEN_RUNS) and not _own_app(t, ctx):
            return "open of an app or a script"
        i += 1
    return None


def _shell(rest: list[str], ctx: _Ctx) -> Optional[str]:
    i = 0
    while i < len(rest):
        t = rest[i]
        if t.startswith("-") and not t.startswith("--") and "c" in t[1:]:
            script = next((u for u in rest[i + 1:] if not u.startswith("-")), None)
            return drives_gui(script, _ctx=ctx.deeper()) if script else None
        if t in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
            i += 2
            continue
        if t.startswith(("-", "+")):
            i += 1
            continue
        if t.casefold().endswith(_SCRIPT_FILE):
            return "an AppleScript file"
        return _script(t, "shell", ctx)    # `bash x.sh`: the file is read and checked as shell
    return None


def _heredoc(owner_line: str, body: str, ctx: _Ctx) -> Optional[str]:
    """A heredoc's body is code only when what reads it runs code: a shell (read as shell), an
    interpreter (read for GUI calls). `cat > notes.txt <<EOF` writes text, and runs nothing."""
    cmds = _simple_commands(owner_line)
    if not cmds:
        return None
    argv, found = _unwrap(cmds[-1], ctx)
    if found:
        return found
    if not argv:
        return None
    name = _base(argv[0])
    if name in ("osascript", "osacompile"):
        return name
    if name in _SHELLS:
        return drives_gui(body, _ctx=ctx.deeper())
    if _INTERPRETERS.match(name):
        return _code(body, ctx)
    return None


def code_drives_gui(code: str, cwd: Optional[str] = None) -> Optional[str]:
    """The `python` tool's snippet: does it drive apps on the screen (subprocess osascript, `open -a`,
    AppleScript, System Events, pyautogui…), or run a script file that does? The same door as the
    shell's, one tool over."""
    return _code(code, _Ctx(cwd=cwd or os.getcwd())) if code else None


#: What the shell and python tools answer while computer use is available (acceptance run 1).
GUI_REFUSAL = ("This drives apps on the screen outside the approved-app guard — use the "
               "`computer` tool.")


async def gate(what: Optional[str], command: str, *, computer_installed, approver) -> Optional[str]:
    """None when nothing drives the GUI (or the person allowed it); else the refusal text.

    Cua Driver installed → refused outright: the `computer` tool asks per app and stays in it.
    Not installed → run only on `approver`'s yes: the person's, per command — the engine's approver
    never answers from auto-approve and refuses in a run nobody is watching. No approver (a tool
    built outside a run) → refused. `computer_installed` that raises reads as installed."""
    if not what:
        return None
    try:
        installed = bool(computer_installed()) if computer_installed else False
    except Exception:                                   # noqa: BLE001
        installed = True
    if installed:
        return GUI_REFUSAL
    if approver is None or not await approver(command):
        return f"Not run: it drives apps on the screen ({what}), and the person did not approve it."
    return None
