"""Does a shell command only OBSERVE? Asked of commands Glyph reads out of prose a model wrote and
runs with nobody watching.

Judged by what the command RUNS, not by words in its text: a word list let `mkdir`, `sed -i` and
`git stash` through and refused `pytest tests/test_adapter.py` for the "apt" in it. A refusal only
leaves the task to its other judges, so anything unreadable is refused. This is not a sandbox: a
script or a test runner can still write, and has to be allowed to run.
"""
from __future__ import annotations

import os
import re
import shlex

#: Programs that write, delete, install, fetch or control something, whatever their arguments.
_WRITERS = frozenset("""
    rm rmdir unlink mv cp dd ln install mkdir mkfifo mktemp touch truncate tee shred rsync patch
    chmod chown chgrp tar zip unzip gzip gunzip sudo su doas kill pkill killall shutdown reboot
    systemctl service launchctl crontab apt apt-get brew yum dnf apk curl wget ssh scp sftp docker
    podman kubectl gh eval trap
""".split())
#: Programs whose first argument decides: these ones change something.
_WRITING_SUBCOMMANDS = {
    "npm": "install i ci add uninstall remove rm un update up upgrade publish link unlink dedupe prune init create version pkg set",
    "pip": "install uninstall download wheel",
    "uv": "sync add remove lock venv pip init publish",
    "poetry": "install add remove update lock init publish",
    "cargo": "install uninstall add remove update publish fix clean init new",
    "go": "get install mod generate fmt clean",
    "composer": "install require remove update",
    "bundle": "install update add remove",
    "gem": "install uninstall update push",
    "make": "install uninstall clean distclean",
}
for _pm in ("pnpm", "yarn", "bun"):
    _WRITING_SUBCOMMANDS[_pm] = _WRITING_SUBCOMMANDS["npm"]
_WRITING_SUBCOMMANDS = {k: frozenset(v.split()) for k, v in _WRITING_SUBCOMMANDS.items()}
_GIT_READS = frozenset("""
    status diff log show ls-files ls-tree rev-parse rev-list cat-file grep blame describe merge-base
    shortlog diff-index diff-files diff-tree show-ref name-rev check-ignore for-each-ref fsck version
""".split())
#: Git subcommands that read only in these forms.
_GIT_READ_FORMS = {"branch": {"--show-current", "--list"}, "tag": {"--list", "-l"}, "stash": {"list", "show"},
                   "config": {"--get", "--list", "-l"}, "remote": {"-v", "get-url"}, "worktree": {"list"}}
#: Run the rest of the line as a command of its own.
_WRAPPERS = frozenset("env time nice nohup command exec builtin timeout xargs npx bunx uvx then do else if while until ! {".split())
_RUNNERS = {"uv": {"run"}, "poetry": {"run"}, "bundle": {"exec"}, "npm": {"exec", "x"},
            "pnpm": {"exec", "dlx"}, "yarn": {"exec", "dlx"}, "bun": {"x"}}
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
#: Interpreters, and the flags that hand them code on the command line.
_INLINE_CODE = {"python": {"-c"}, "node": {"-e", "-p", "--eval", "--print"}, "ruby": {"-e"},
                "perl": {"-e", "-E"}, "php": {"-r"}, "bun": {"-e"}}
_CODE_WRITES = re.compile(
    r"write|unlink|remove|rmtree|rmdir|mkdir|rename|replace\(|touch|truncate|chmod|copy|subprocess|"
    r"system\(|popen|spawn|exec|open\([^)]*,\s*(?:mode\s*=\s*)?['\"][^'\"]*[wax+]", re.I)
_WRITE_FLAGS = frozenset({"--write", "--fix", "--in-place", "--delete", "--output"})
_FORMATTERS = frozenset({"black", "isort"})
_LOOK_FLAGS = frozenset({"--check", "--check-only", "--diff"})
#: Options that take the next word as their value, so it is not mistaken for the subcommand.
_VALUE_FLAGS = frozenset({"-C", "-c", "--prefix", "--cwd", "--dir", "--directory", "--filter", "-w",
                          "--workspace", "--git-dir", "--work-tree", "-f", "--project", "-n"})
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")


def only_observes(command: str) -> bool:
    if "$(" in command or "`" in command:
        return False
    lexer = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:                       # an unclosed quote: nobody can say what it runs
        return False
    parts: list[list[str]] = [[]]
    for word in words:
        if set(word) <= set("();<>|&"):
            parts.append([])
        else:
            parts[-1].append(word)
    return all(_part_observes(p) for p in parts)


def _operands(args: list[str]) -> list[str]:
    """`args` from the first one that is neither an option nor an option's value."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in _VALUE_FLAGS else 1
    return args[i:]


def _part_observes(words: list[str]) -> bool:
    while words and _ASSIGNMENT.match(words[0]):
        words = words[1:]
    if not words:
        return True
    name = os.path.basename(words[0]).lower()
    args = words[1:]
    program = re.sub(r"[\d.]+$", "", name) or name                     # python3.11, pip3
    if name in _WRITERS or name.startswith("mkfs"):
        return False
    if name in _WRAPPERS:
        rest = _operands(args)
        if name == "timeout":
            rest = rest[1:]                                            # its duration
        return _part_observes(rest)
    flags = {a.split("=", 1)[0] for a in args if a.startswith("-")}
    if flags & _WRITE_FLAGS:
        return False
    rest = _operands(args)
    sub = rest[0] if rest else ""
    if program in _SHELLS:
        code = next((args[i + 1] for i, a in enumerate(args[:-1]) if re.fullmatch(r"-[a-z]*c", a)), None)
        return code is None or only_observes(code)
    if program == "git":
        return sub in _GIT_READS or bool(set(rest[1:]) & _GIT_READ_FORMS.get(sub, set()))
    if program == "find":
        return not flags & {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf", "-fls"}
    if program in ("sed", "perl", "ruby") and any(re.match(r"-[a-zA-Z]*i", f) for f in flags):
        return False
    if program in _INLINE_CODE:
        if any(a in _INLINE_CODE[program] and _CODE_WRITES.search(code) for a, code in zip(args, args[1:])):
            return False
        if program == "python" and "-m" in args:
            module = args[args.index("-m") + 1:]
            return module[:1] not in (["venv"], ["ensurepip"]) and _part_observes(module)
    if sub in _RUNNERS.get(program, ()):
        return _part_observes(_operands(rest[1:]))
    if program in _WRITING_SUBCOMMANDS:
        if program == "yarn" and not sub and not flags & {"--version", "-v"}:
            return False                                               # bare `yarn` installs
        return sub not in _WRITING_SUBCOMMANDS[program] and rest[:2] != ["audit", "fix"]
    if program in _FORMATTERS or (program == "ruff" and sub == "format"):
        return bool(flags & _LOOK_FLAGS)
    return not (program in ("prettier", "gofmt") and "-w" in flags)
