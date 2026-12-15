"""Is this text English? For what Glyph writes where everyone reads it — GitHub and git history.

Glyph answers the person in their own language, and a model that does so readily carries that
language into an issue comment or a commit message. What lands on GitHub is read by everyone, so it
is written in English — and that is enforced here, in code, not left to a prompt.

The signal is language-general rather than a list per language: English prose is dense with a small
set of English function words (the, and, to, of, is, this, that, with, …) plus the verbs a developer
writes (add, fix, update, remove, …), and other languages share almost none of them. Words that ARE
shared with a major language were left out (`in`, `for`, `on`, `a`, `at`, `so`, `was`, `will`,
`also`, `all`, `an`: German, Danish, Swedish, Spanish, Dutch, Finnish). Before counting, what is not
prose is removed — code blocks, inline code, URLs, paths, `#numbers`, identifiers, quoted lines and
trailers — so an English issue full of code is judged on its English, and a Danish log line quoted
as evidence does not count against it.

Calibrated on English issue text and terse commit subjects against Danish, German, Swedish,
Norwegian, Spanish, Dutch, French, Italian and Portuguese: English scored at least 0.06 (terse
comma-lists of verbs) and usually 0.15–0.5; the others 0.0–0.05. A text is refused below 0.06 once
it has at least 12 prose words — shorter text is too little to judge, and passes.
"""
from __future__ import annotations

import os
import re

ENGLISH_REFUSAL = "Write this in English — GitHub is read by everyone."

MIN_WORDS = 12
MIN_RATIO = 0.06

_FUNCTION = frozenset("""
the and to of is this that it its with be are not as by from have has had been being were which who
whom whose when where what why how if but or than then these those there their they them we our us
you your he she his would should could can does did don't doesn't isn't can't won't didn't aren't
wasn't haven't hasn't shouldn't it's that's there's into about after before because while only just
some any each other more most now out up one same such since until without through across between
against every both many much few less own too very like even yet again back
""".split())

#: Verbs and words a developer writes in English, in forms other languages do not share.
_DEV = frozenset("""
add adds added adding fix fixes fixed fixing update updates updated remove removes removed handle
handles handled use uses used using make makes made rename renamed renames move moved moves refactor
refactored allow allows allowed avoid avoids check checks checked keep keeps kept show shows shown
read reads write writes written return returns returned instead missing wrong empty new old first
last already still never always implement implemented support supports bump bumped drop dropped
skip skipped cover covers replace replaced prevent prevents ensure ensures improve improved reduce
reduced clean cleanup split guard guards report reports refuse refuses refused should
""".split())

_ENGLISH = _FUNCTION | _DEV

_FENCE = re.compile(r"```.*?(?:```|$)|~~~.*?(?:~~~|$)", re.DOTALL)
_INLINE = re.compile(r"`[^`\n]*`")
_URL = re.compile(r"(?:https?|ftp|file)://\S+|www\.\S+")
_QUOTE_OR_TRAILER = re.compile(r"^\s*>.*$|^[A-Za-z][A-Za-z-]*:\s.*<[^>\s]+@[^>\s]+>\s*$|"
                               r"^(?:Co-Authored-By|Signed-off-by|Glyph-[A-Za-z-]+|Refs|Fixes|"
                               r"Closes):.*$", re.MULTILINE | re.IGNORECASE)
_NOT_PROSE = re.compile(r"[/\\._#@=<>$%{}\[\]|~^*+:]|\d|[a-z][A-Z]|^[A-Z0-9]{2,}$")
_LETTERS = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?")


def prose_words(text: str | None) -> list[str]:
    """The prose words of `text`, lowercased — with code, URLs, paths, `#numbers`, identifiers,
    quoted lines and trailers taken out first."""
    t = _FENCE.sub(" ", text or "")
    t = _INLINE.sub(" ", t)
    t = _URL.sub(" ", t)
    t = _QUOTE_OR_TRAILER.sub(" ", t)
    out: list[str] = []
    for raw in t.split():
        w = raw.strip(".,;:!?()\"'“”‘’«»—–-*_")
        if not w or _NOT_PROSE.search(w):
            continue
        out.extend(p.lower().replace("’", "'") for p in _LETTERS.findall(w))
    return out


def english_score(text: str | None) -> tuple[int, float]:
    """`(prose words, share of them that are English markers)`."""
    words = prose_words(text)
    if not words:
        return 0, 0.0
    return len(words), sum(1 for w in words if w in _ENGLISH) / len(words)


def english_refusal(text: str | None, *, what: str = "") -> str | None:
    """The refusal when `text` is not English, else None. Short text passes: under MIN_WORDS prose
    words there is too little to tell."""
    n, ratio = english_score(text)
    if n >= MIN_WORDS and ratio < MIN_RATIO:
        return ENGLISH_REFUSAL + (f" (the {what} is not in English)" if what else "")
    return None


def english_subject(text: str | None, fallback: str) -> str:
    """For a commit message GLYPH forms from free text (a task's title, a proposal's title): that text
    when it reads as English, else `fallback`.

    Short text has too few words for the function-word share to mean anything — an English title
    is usually a noun phrase ("Unbounded query in orders controller") with no function word at all.
    So below MIN_WORDS it gives way only on a positive sign of another language: three or more
    prose words, none of them an English marker, and a letter outside ASCII (æ ø å ä ö ü ß é ñ …),
    which almost every language but English writes. What cannot be told is kept."""
    words = prose_words(text)
    if (len(words) >= 3 and not any(w in _ENGLISH for w in words)
            and any(not ch.isascii() for w in words for ch in w)):
        return fallback
    if len(words) >= MIN_WORDS and english_refusal(text):
        return fallback
    return text or fallback


def english_body(text: str | None) -> str:
    """For text GLYPH publishes on GitHub (an autopilot issue, a delivery PR, a comment): every
    paragraph that does not read as English is replaced with a plain English note. Code blocks are
    kept as they are — they are evidence — and so is every English paragraph, so a template with
    one model-written paragraph in the person's language keeps everything but that paragraph."""
    if not text:
        return text or ""
    out: list[str] = []
    for chunk in re.split(r"(```.*?(?:```|$)|~~~.*?(?:~~~|$))", text, flags=re.DOTALL):
        if chunk.startswith(("```", "~~~")):
            out.append(chunk)
            continue
        paras = re.split(r"(\n\s*\n)", chunk)
        for i, para in enumerate(paras):
            if i % 2 == 0 and para.strip() and english_subject(para, "") == "":
                lead = para[: len(para) - len(para.lstrip())]
                paras[i] = lead + _LEFT_OUT
        out.append("".join(paras))
    return "".join(out)


_LEFT_OUT = "_(Left out: Glyph wrote this part in another language.)_"


# --- commit messages in a shell command ----------------------------------------------------------

#: What `commit_messages` returns for a message file it could not read — a `str` so every caller's
#: loop keeps working, marked so none can mistake it for a message that was read and passed.
class Unreadable(str):
    pass


def is_unreadable(message) -> bool:
    return isinstance(message, Unreadable)


#: The git subcommands that take a message: commit, merge (`-m`/`-F`), and an annotated tag.
_MESSAGE_SUBS = frozenset({"commit", "merge", "tag"})


def commit_messages(command: str, cwd: str | None = None) -> list[str]:
    """The message of every `git commit` / `git merge` / `git tag` in `command`: `-m`/`--message` (joined as git joins them),
    `-F`/`--file` (read from the file, or from the heredoc that feeds `-F -`), and
    `-m "$(cat <<EOF … EOF)"`. Parsed the way the GUI gate parses commands (glyph.tools.gui_commands):
    through `;`/`&&`/pipes, `sh -c '…'`, `env`/`sudo`/…, and `git -C <dir>`. `echo "git commit -m x"`
    runs no commit and yields nothing. A `-F` file that cannot be read (or `-F -` fed by something
    other than a heredoc) yields an `Unreadable` naming it: never passed unread."""
    return _messages(command or "", cwd or os.getcwd(), 0)


def _messages(command: str, cwd: str, depth: int) -> list[str]:
    from glyph.tools import gui_commands as g
    if depth > 6 or not any(w in command for w in _MESSAGE_SUBS):
        return []
    text, heredocs = g._take_heredocs(command)
    written: dict[str, str] = {}
    fed: list[str] = []                      # heredoc bodies that feed a `git commit` line
    out: list[str] = []
    for owner, body in heredocs:
        target = g._redirect_target(owner)
        if target:
            written[_abs(target, cwd)] = body
        cmds = g._simple_commands(g._take_substitutions(owner)[0])
        last = cmds[-1] if cmds else []
        argv, _ = g._unwrap(list(last), g._Ctx(cwd=cwd))
        if _is_git_commit(argv) or ("commit" in owner and "cat" in owner):
            fed.append(body)
        elif argv and g._base(argv[0]) in g._SHELLS:
            out += _messages(body, cwd, depth + 1)
    text, subs = g._take_substitutions(text)
    for argv in g._simple_commands(text):
        argv, _ = g._unwrap(argv, g._Ctx(cwd=cwd))
        if not argv:
            continue
        name = g._base(argv[0])
        if name in g._SHELLS:
            script = _shell_c(argv[1:])
            if script:
                out += _messages(script, cwd, depth + 1)
            continue
        msg = _commit_message(argv, cwd, written, fed, subs)
        if msg is not None:
            out.append(msg)
    return out


def _abs(path: str, cwd: str) -> str:
    p = os.path.expanduser(path)
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(cwd, p))


def _shell_c(rest: list[str]) -> str | None:
    for i, t in enumerate(rest):
        if t.startswith("-") and not t.startswith("--") and "c" in t[1:]:
            return next((u for u in rest[i + 1:] if not u.startswith("-")), None)
    return None


#: git's global options that take the next word as their value.
_GIT_GLOBAL_ARG = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path",
                             "--config-env", "--super-prefix"})


def _git_sub(argv: list[str]) -> tuple[str, list[str], str | None]:
    """`(subcommand, its args, -C dir)` of a git argv."""
    i, cdir = 1, None
    while i < len(argv) and argv[i].startswith("-"):
        if argv[i] in _GIT_GLOBAL_ARG:
            if argv[i] == "-C" and i + 1 < len(argv):
                cdir = argv[i + 1]
            i += 2
        else:
            i += 1
    if i >= len(argv):
        return "", [], cdir
    return argv[i], argv[i + 1:], cdir


def _is_git_commit(argv: list[str]) -> bool:
    return bool(argv) and os.path.basename(argv[0]) == "git" and _git_sub(argv)[0] in _MESSAGE_SUBS


def _commit_message(argv, cwd, written, fed, subs) -> str | None:
    if not _is_git_commit(argv):
        return None
    _sub, rest, cdir = _git_sub(argv)
    here = _abs(cdir, cwd) if cdir else cwd
    parts: list[str] = []
    i = 0

    def value_of(v: str) -> str:
        if "SUBST" in v:
            # `-m "$(cat <<EOF … EOF)"`: the substitution's text is the heredoc the line feeds
            return fed.pop(0) if fed else " ".join(subs)
        return v

    def read_file(path: str) -> str:
        if path == "-":
            return fed.pop(0) if fed else Unreadable("the message on standard input")
        full = _abs(path, here)
        if full in written:
            return written[full]
        try:
            with open(full, encoding="utf-8", errors="replace") as f:
                return f.read(200_000)
        except OSError:
            return Unreadable(path)

    while i < len(rest):
        t = rest[i]
        if t == "--":
            break
        nxt = rest[i + 1] if i + 1 < len(rest) else None
        if t in ("-m", "--message") and nxt is not None:
            parts.append(value_of(nxt))
            i += 2
            continue
        if t.startswith("--message="):
            parts.append(value_of(t.split("=", 1)[1]))
        elif t in ("-F", "--file") and nxt is not None:
            got = read_file(nxt)
            if got is not None:
                parts.append(got)
            i += 2
            continue
        elif t.startswith("--file="):
            got = read_file(t.split("=", 1)[1])
            if got is not None:
                parts.append(got)
        elif t.startswith("-") and not t.startswith("--") and len(t) > 1:
            # a cluster of short flags: `-am msg`, `-mmsg`, `-aF file`
            flags = t[1:]
            for k, ch in enumerate(flags):
                if ch in "mF":
                    tail = flags[k + 1:]
                    val = tail if tail else nxt
                    if val is not None:
                        if ch == "m":
                            parts.append(value_of(val))
                        else:
                            got = read_file(val)
                            if got is not None:
                                parts.append(got)
                    if not tail:
                        i += 1
                    break
        i += 1
    if not parts:
        return None
    unread = next((p for p in parts if is_unreadable(p)), None)
    if unread is not None:
        return unread
    return "\n\n".join(parts)


def message_refusal(message: str) -> str | None:
    """The refusal for one git message found by `commit_messages`: not English, or unreadable."""
    if is_unreadable(message):
        return (f"Glyph could not read {message} to check that the message is in English — give "
                f"it with -m, or in a file that exists.")
    return english_refusal(message, what="commit message")


def code_message_refusal(code: str, cwd: str | None = None) -> str | None:
    """The same check for a python snippet: every git commit/merge/tag command it spells out."""
    from glyph.tools.github_commands import code_commands
    for cmd in code_commands(code):
        for message in commit_messages(cmd, cwd):
            said = message_refusal(message)
            if said:
                return said
    return None
