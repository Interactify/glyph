"""Shell tool — full local access, exactly like a real employee at a terminal.

No sandbox by design. The safety net is visibility (every command is logged to
the activity rail and persisted) plus the human-as-boss, not isolation.
"""
from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
import tempfile
import time

from pydantic import BaseModel, Field

from glyph.agent.humanwait import HumanWait
from glyph.procgroup import command_shell, group_members, group_pgid, reap_group
from glyph.tools.base import Tool
from glyph.tools.captured import read_capture, shape_ends
from glyph.tools import gui_commands, keep_copies
from glyph.tools.gui_commands import GUI_REFUSAL, drives_gui   # noqa: F401 — GUI_REFUSAL re-exported


#: Filters that read ALL of their input, so a pipe into them never ends the command before it with
#: SIGPIPE. `head`/`grep -q`/`sed q` stop early and stay out: under pipefail they would turn a
#: healthy `yes | head` into a failure.
_DRAINS = frozenset({"tail", "tee", "sort", "wc", "uniq", "cat"})
_PIPEFAIL = "(set -o pipefail) 2>/dev/null && set -o pipefail\n"
_PIPEFAIL_NOTE = ("The pipeline failed with exit {code}. Glyph runs a pipe into tail/tee/sort/wc/uniq/cat "
                  "with pipefail, so a command that fails before the pipe is not reported as success.")


def _pipes_into_drain(command: str) -> bool:
    """True when the command pipes into a filter that reads everything. Without pipefail
    `swift build 2>&1 | tail -5` exits 0 whatever the build did — `tail` succeeded — and on
    26/9 an agent read that 0 as a green build and restarted yesterday's binary."""
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return False
    return any(t == "|" and nxt.rsplit("/", 1)[-1] in _DRAINS
               for t, nxt in zip(toks, toks[1:]))

# Heuristic patterns for commands worth a human's approval in "boss" mode.
_RISKY_PATTERNS = [
    r"\brm\s+-[a-z]*[rf]", r"\bsudo\b", r"\bdd\s[^|;&]*\b(?:if|of)=", r"\bmkfs", r":\(\)\s*\{",
    r"\bchmod\s+-R\s+777", r">\s*/dev/(?!null|stdout|stderr)", r"\bshutdown\b", r"\breboot\b",
    r"\bgit\s+push\b.*--force", r"\|\s*(sudo\s+)?(ba)?sh\b", r">\s*/etc/",
    # History that cannot be got back: a force push (`-f` as well as `--force`), and rewriting or
    # purging local history. On 2026-10-14 a run told only to untrack rotated keys ran
    # filter-branch, deleted refs/original, expired the reflog and gc'd — none of it asked.
    r"\bgit\s+push\b.*\s-[a-zA-Z]*f\b", r"\bgit\s+filter-(?:branch|repo)\b",
    r"\bgit\s+reflog\s+expire\b", r"\bgit\s+gc\b.*--prune", r"\bgit\s+update-ref\s+-d\b",
    r"\bkillall\b", r"\bmkfs\b",
    # Root WITHOUT the word `sudo`. `ssh root@host '<anything>'` is root for everything that
    # follows — the same act as `ssh host 'sudo <anything>'`, which this list has always caught.
    # Recognising privilege by the keyword alone meant one was put to the person and the other was
    # not: on 2026-09-20, 52 commands ran as root on a live server and the switch of a public
    # hostname, an `apt-get install` and a `fuser -k` were all classified harmless.
    # The character class keeps the match inside one command word — `root@` in a quoted remote
    # command belongs to that command, not to this ssh.
    r"\bssh\b[^'\"|;&]*\broot@",
    r"\bssh\b[^'\"|;&]*\s-l\s+root\b",
    r"\bdoas\b",
    r"\bsu\s+(?:-|root\b)",              # `su - root`, `su root`, and bare `su -c` (also root)
    r"--user[ =]root\b", r"\s-u\s+root\b",   # docker/podman exec as root
]


def is_risky(command: str) -> bool:
    return any(re.search(p, command) for p in _RISKY_PATTERNS)


# A `sudo` command-word: at the start, after a shell operator, OR just inside a quote — the last
# case catches `ssh host "sudo …"`, where sudo runs on the REMOTE host. ssh forwards our stdin to
# the remote command, so feeding the password to the local process reaches the remote sudo too.
_SUDO_WORD = r"""(^|[\s|&;("'])sudo(\s|$)"""


def _uses_sudo(command: str) -> bool:
    return re.search(_SUDO_WORD, command) is not None


def _inject_sudo_stdin(command: str) -> str:
    """Make each `sudo` read its password from stdin (-S) so it works in a tty-less subprocess —
    local OR remote via `ssh host "sudo …"`. The password is fed via the process stdin (ssh relays
    it to the remote sudo) — NEVER the command text. We deliberately do NOT add `-p ''`: the empty
    prompt's quotes break the quoting when sudo sits inside an `ssh '…'`/`ssh "…"` argument. `-S`
    alone is enough; sudo's prompt just goes to stderr. For several sudos in one command, the first
    reads the password and the rest use sudo's short-lived credential cache."""
    if "sudo -S" in command or "sudo --stdin" in command:
        return command
    return re.sub(r"""(^|[\s|&;("'])sudo(\s)""", r"\1sudo -S\2", command)


# A command that reaches another machine's shell or files: ssh/scp/sftp/mosh starting a segment,
# rsync to a `host:` path or over `-e ssh`, and docker/compose pointed at a remote engine.
_REMOTE = re.compile(
    r"(?:^|[|&;(\n`]|\$\()\s*(?:(?:\w+=\S*|do|then|else|command|exec|env|nohup|time|sudo|xargs)\s+)*"
    r"(?:ssh|scp|sftp|mosh)\b"
    r"|\brsync\b[^|;&\n]*(?:\s-e\s*['\"]?ssh|\s[\w.@-]+:[^/\s]?)"
    r"|\bssh://"
    r"|\bdocker\b[^|;&\n]*\s(?:-H|--host|--context|-c)\s", re.IGNORECASE)

_NO_REMOTE_MSG = ("This run may not open a shell or copy files on another machine (ssh, scp, rsync to a "
                  "host, a remote docker). It works in its own copy and sees beta through the browser "
                  "only. If something can only be checked on the server, say so in your report.")


def opens_remote_shell(command: str) -> bool:
    return bool(_REMOTE.search(command or ""))


# Local container exec: a desk run confined to its own copy must not run tests inside local Docker
# containers, because compose containers mount the person's checkout — not the desk copy.
_LOCAL_DOCKER_EXEC = re.compile(
    r"(?:^|[|&;(\n`]|\$\()\s*(?:(?:\w+=\S*|do|then|else|command|exec|env|nohup|time|sudo|xargs)\s+)*"
    r"(?:docker\s+(?:compose\s+)?exec|docker-compose\s+exec)\b",
    re.IGNORECASE,
)


def runs_in_local_container(command: str) -> bool:
    return bool(_LOCAL_DOCKER_EXEC.search(command or ""))


# Match an `ssh` that STARTS a command segment (line start, or after a shell operator |&;( or
# newline) — so `rsync -e ssh …` (ssh is an argument) and `echo "ssh x"` (ssh inside a quote)
# are left alone. Plain whitespace is deliberately NOT a boundary here.
_SSH_WORD = re.compile(r"(^|[|&;(\n])(\s*)ssh(\s)")


# --- Fix 2 (defense in depth): detect '&' backgrounding / 'nohup' in command TEXT -------------
#
# Fix 1 (below, in _exec) closes the leak at the source: the process group is now reaped on every
# exit, not only on timeout, so even an untracked `&` background job gets cleaned up when the shell
# tool call returns. This is a second, independent layer: refuse the command up front and point the
# caller at `background: true`, which is TRACKED (shows in the Processes tab, stoppable) rather than
# invisible. Because Fix 1 is the real safety net, this detector is deliberately conservative — a
# missed '&' is still caught downstream, but a FALSE rejection blocks legitimate work outright. When
# in doubt, allow.

_HEREDOC_START_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_DOUBLE_QUOTED_RE = re.compile(r'"(?:[^"\\]|\\.)*"')
_SINGLE_QUOTED_RE = re.compile(r"'[^']*'")
_AND_OPERATOR_RE = re.compile(r"&&")
_DUP_FD_RE = re.compile(r"\d*>&\d*")       # `2>&1`, `>&2`, `>&` — duplicate a file descriptor
_BOTH_STREAMS_RE = re.compile(r"&>>?")     # `&>`, `&>>` — redirect stdout+stderr to a file


def _strip_heredocs(command: str) -> str:
    """Blank out heredoc BODIES (keeping newlines, so nothing outside merges together) so code or
    text inside them — which legitimately contains '&', '&&', quotes, anything — is never mistaken
    for a shell operator. Only the body is blanked; the `<<EOF` marker line itself is left intact
    since a real background '&' could legally follow it on the same line."""
    out = []
    pos = 0
    while True:
        m = _HEREDOC_START_RE.search(command, pos)
        if not m:
            out.append(command[pos:])
            break
        delim = m.group(2)
        out.append(command[pos:m.end()])
        line_end = command.find("\n", m.end())
        if line_end == -1:
            out.append(command[m.end():])   # no body follows — nothing to strip
            pos = len(command)
            break
        out.append(command[m.end():line_end + 1])
        body_start = line_end + 1
        # Terminator: a line matching the delimiter, optionally indented (for `<<-`).
        term_re = re.compile(r"^[ \t]*" + re.escape(delim) + r"[ \t]*$", re.MULTILINE)
        tm = term_re.search(command, body_start)
        if tm is None:
            pos = len(command)             # unterminated heredoc — nothing left worth scanning
            break
        body = command[body_start:tm.start()]
        out.append(re.sub(r"[^\n]", " ", body))   # blank the body, keep line structure
        pos = tm.end()
    return "".join(out)


def _strip_quotes(command: str) -> str:
    """Blank out quoted spans (same length, so positions/structure are preserved) — a quoted
    string like `echo "a & b"` or `echo 'a & b'` is data, not a shell operator."""
    command = _DOUBLE_QUOTED_RE.sub(lambda m: " " * len(m.group(0)), command)
    command = _SINGLE_QUOTED_RE.sub(lambda m: " " * len(m.group(0)), command)
    return command


def backgrounding_operator(command: str) -> bool:
    """True if `command` contains a shell `&` JOB-CONTROL operator — i.e. it would background a
    process outside Glyph's process tracking. Pure function, no I/O, safe to unit test directly.

    Deliberately NOT flagged (these are not backgrounding):
      - `&&`             (AND)
      - `N>&M` / `>&N`   (duplicate a file descriptor, e.g. `2>&1`)
      - `&>` / `&>>`     (redirect both stdout+stderr to a file)
      - any '&' inside a heredoc body or a quoted string (code/text, not shell syntax)

    Everything else containing a bare '&' is flagged, whether trailing (`cmd &`) or mid-command
    (`cmd & next`, both start jobs job-control would otherwise track for us but doesn't)."""
    masked = _strip_quotes(_strip_heredocs(command))
    masked = _AND_OPERATOR_RE.sub("", masked)
    masked = _DUP_FD_RE.sub("", masked)
    masked = _BOTH_STREAMS_RE.sub("", masked)
    return "&" in masked


# A `nohup` command-word: at the start, after a shell operator, or inside a quote (mirrors
# _SUDO_WORD's boundary logic). `nohup` detaches a process from the terminal so it survives the
# shell exiting — exactly the kind of untracked survivor Fix 1/2 exist to prevent.
_NOHUP_WORD = re.compile(r"""(^|[\s|&;("'])nohup(\s|$)""")


def _commit_language_refusal(command: str, cwd: str | None) -> str | None:
    """The refusal when a `git commit`/`merge`/`tag` in `command` carries a message that is not
    English — or one in a file Glyph could not read to check (never passed unread)."""
    from glyph.tools.english_check import commit_messages, message_refusal
    if not any(w in (command or "") for w in ("commit", "merge", "tag")):
        return None
    for message in commit_messages(command, cwd):
        said = message_refusal(message)
        if said:
            return f"Not run: {said}"
    return None


def _uses_nohup(command: str) -> bool:
    return _NOHUP_WORD.search(command) is not None


#: What the model is told when its `cmd &` was run as a tracked background process instead.
TRACKED_NOTE = ("Run as a tracked background process (a trailing '&' would have left it running "
                "untracked) — it shows in the Processes tab and can be stopped there.")
#: … and when a job it started inside the command ended with the command.
REAPED_NOTE = ("Anything this command started with '&' or 'nohup' was stopped when the command "
               "ended. For a process that should keep running, use background: true.")


#: … and when processes it left running were SEEN and stopped (whatever the command's text says:
#: a `nohup` inside a script is invisible to the text check behind REAPED_NOTE).
STOPPED_NOTE = ("When this command ended, {n} process(es) it had left running were stopped with it "
                "and are NOT running now: {which}. Anything that printed \"started\" for them is "
                "out of date. To keep a process running, start it with background: true.")


def _trailing_job(command: str) -> str | None:
    """The command without its `&` when that `&` is the only job operator and ends it — `npm run
    dev &`, `cd app && ./serve > log 2>&1 &` — so it can run as a tracked background process
    exactly as meant. None for any other shape (`server & sleep 2; curl …` runs in the foreground,
    and what it started is reaped with its process group when it ends)."""
    masked = _strip_quotes(_strip_heredocs(command))
    masked = _AND_OPERATOR_RE.sub("", masked)
    masked = _DUP_FD_RE.sub("", masked)
    masked = _BOTH_STREAMS_RE.sub("", masked)
    raw = command.rstrip()
    if masked.count("&") != 1 or not masked.rstrip().endswith("&") or not raw.endswith("&"):
        return None
    return raw[:-1].rstrip() or None


def _ssh_control_path() -> str:
    from glyph.config import GLYPH_HOME
    return os.path.join(GLYPH_HOME, "ssh", "cm-%C")


def _inject_ssh_controlmaster(command: str) -> str:
    """Make ssh reuse ONE connection per server (ControlMaster), so a deploy sequence shares a
    single login — fewer prompts, faster. Idempotent (skips if ControlMaster/ControlPath already
    set, e.g. from the user's ~/.ssh/config) and only rewrites an `ssh` that starts a command
    segment. ControlMaster=auto degrades to a fresh connection if no master exists."""
    if "ControlMaster" in command or "ControlPath" in command:
        return command
    if not _SSH_WORD.search(command):
        return command
    flags = (f"ssh -o ControlMaster=auto -o ControlPath={shlex.quote(_ssh_control_path())} "
             "-o ControlPersist=120")
    return _SSH_WORD.sub(lambda m: f"{m.group(1)}{m.group(2)}{flags}{m.group(3)}", command)


_SSH_VALUE_FLAGS = {"-p", "-i", "-o", "-l", "-F", "-J", "-b", "-c", "-D", "-e", "-L", "-R", "-W"}


def _ssh_host(command: str) -> str | None:
    """Extract the ssh target host (alias / user@host / host) for the password prompt + cache key.
    Only when `ssh` starts a command segment (mirrors the frontend sshHost())."""
    m = re.search(r"(?:^|[|&;(\n])\s*ssh\s+(.+)", command)
    if not m:
        return None
    tokens = m.group(1).split()
    i = 0
    while i < len(tokens) and tokens[i].startswith("-"):
        flag = tokens[i]
        i += 1
        if flag in _SSH_VALUE_FLAGS:
            i += 1
    return tokens[i] if i < len(tokens) else None


_SEGMENT_SEP_RE = re.compile(r"&&|\|\||[;|\n]")

#: raw host token -> the identity ssh resolves it to. Per process: `~/.ssh/config` does not change
#: under a run, and a lookup costs a subprocess (~6 ms) that would otherwise repeat per command.
_SSH_IDENTITY_CACHE: dict[str, str] = {}


async def _ssh_config_dump(raw: str) -> str:
    """`ssh -G <raw>`: ssh's own answer for what it will connect as, after ~/.ssh/config, aliases
    and defaults. Config parsing only — it does not touch the network. Empty when ssh cannot say."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ssh", "-G", raw,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
        return out.decode("utf-8", "replace") if proc.returncode == 0 else ""
    except (OSError, ValueError):
        return ""


async def _ssh_identity(raw: str) -> str:
    """Which machine-and-account `raw` means, as `user@hostname` (plus `:port` off 22).

    The password cache used to key on the command's text, so `ssh beta.example.com "sudo …"` and
    `ssh alice@beta.example.com "sudo …"` were two machines and the human was asked twice for one.
    In a real run the main agent wrote `alice@host` throughout and a sub-agent wrote the bare host —
    the same server, a second prompt. ssh is never in doubt about this, so it is asked instead of
    guessed at: an alias, an omitted user and a `User` line in the config all collapse onto the one
    identity they actually share.

    It still separates what is genuinely separate: `root@host` and `alice@host` resolve to different
    users, and a sudo password belongs to the account, not the machine.

    Falls back to the raw token when ssh cannot answer — the behaviour this replaces, which costs
    an extra prompt at worst and never sends a password to an account it was not meant for."""
    if raw in _SSH_IDENTITY_CACHE:
        return _SSH_IDENTITY_CACHE[raw]
    fields: dict[str, str] = {}
    for line in (await _ssh_config_dump(raw)).splitlines():
        key, _, value = line.partition(" ")
        if key in ("user", "hostname", "port") and value and key not in fields:
            fields[key] = value.strip()
    ident = raw
    if fields.get("user") and fields.get("hostname"):
        ident = f"{fields['user']}@{fields['hostname']}"
        if fields.get("port", "22") != "22":
            ident += f":{fields['port']}"
    _SSH_IDENTITY_CACHE[raw] = ident
    return ident


def _sudo_cache_key(command: str) -> tuple[str, str]:
    """(cache key, prompt) for the sudo password this command needs.

    `ssh prod "sudo …"` runs sudo on PROD, and two servers rarely share a sudo password, so each
    host gets its own slot — the way ssh LOGIN passwords already do. Without that, updating two
    servers in one session has them overwrite each other's entry and prompt in turn.

    The sudo counts as remote when it sits after the ssh word with no unquoted separator between
    them: everything up to the next `&&`/`;`/`|` still belongs to that ssh invocation. The rule is
    positional rather than "the command mentions ssh" because `ssh prod uptime && sudo ls` runs
    sudo HERE — filing it under prod would later feed the local password to prod's sudo."""
    sudo_m = re.search(_SUDO_WORD, command)
    # Quoted spans blanked (same length, so indices still line up): the `&&` inside
    # `ssh prod "a && b"` is part of the REMOTE command, not a separator between two local ones.
    masked = _strip_quotes(command)
    ssh_m = _SSH_WORD.search(masked)
    if sudo_m and ssh_m and sudo_m.start() > ssh_m.start():
        if not _SEGMENT_SEP_RE.search(masked[ssh_m.end():sudo_m.start()]):
            host = _ssh_host(command[ssh_m.start():])
            if host:
                return f"sudo:{host}", f"sudo password for {host}"
    return "sudo", "sudo password required"


def _inject_ssh_login_opts(command: str) -> str:
    """Add host-key + password-prompt policy so a password login works tty-less: accept-new avoids
    a hanging new-host prompt (and stops the askpass feeding the password to a yes/no question);
    NumberOfPasswordPrompts=1 fails fast on a wrong password. Idempotent."""
    if "StrictHostKeyChecking" in command or "NumberOfPasswordPrompts" in command:
        return command
    if not _SSH_WORD.search(command):
        return command
    opts = "ssh -o StrictHostKeyChecking=accept-new -o NumberOfPasswordPrompts=1"
    return _SSH_WORD.sub(lambda m: f"{m.group(1)}{m.group(2)}{opts}{m.group(3)}", command)


def _ssh_auth_failed(stderr: str) -> bool:
    low = stderr.lower()
    return "permission denied" in low or "authentication failed" in low


_ASKPASS_HELPER = '''#!/usr/bin/env python3
import os, socket, sys
p = os.environ.get("GLYPH_ASKPASS_SOCK")
if not p:
    sys.exit(1)
try:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(p)
    sys.stdout.write(s.recv(8192).decode())
except Exception:
    sys.exit(1)
'''


#: The shell command's own clock gets the same exemption as the tool call above it, and from the
#: same object — see glyph/agent/humanwait.py for why either clock must not measure a person.
_HumanWait = HumanWait


def _ssh_dir() -> str:
    from glyph.config import GLYPH_HOME
    return os.path.join(GLYPH_HOME, "ssh")


def _ensure_ssh_dir() -> str:
    d = _ssh_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)  # makedirs ignores mode if the dir already existed — re-apply it
    if os.stat(d).st_uid != os.geteuid():
        raise PermissionError(f"{d} is not owned by the current user — refusing to use it")
    return d


def _write_askpass_helper() -> str:
    """Write the askpass helper script (no secret in it) once; return its path (mode 0700)."""
    d = _ensure_ssh_dir()
    path = os.path.join(d, "askpass.py")
    current = None
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            current = fh.read()
    if current != _ASKPASS_HELPER:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_ASKPASS_HELPER)
    os.chmod(path, 0o700)
    return path


# sudo said the password we sent was WRONG. Deliberately narrower than "sudo refused over a
# password": `a password is required` (that's `sudo -n`), `a terminal is required` and `no
# askpass` all mean sudo never GOT one, which asking the human again cannot fix — the retry
# fails identically, and an unanswered prompt used to cost us a password that was never at
# fault. Those failures belong to the command; let it fail with sudo's own message.
#
# The `sudo` guard keeps another program's "try again" from triggering a password prompt. It
# does mean a bare `Sorry, try again.` is not recognised on its own — with `-S` sudo exhausts
# stdin and prints its `sudo: N incorrect password attempt` line too, which is.
_SUDO_WRONG_PASSWORD = ("try again", "incorrect password")

#: sudo saying it never GOT a password. Each of these was already handled on its own — but sudo
#: prints them TOGETHER: having read whatever was on stdin, it reports the failed attempt AND that
#: no password was provided. Nothing decided which won, so "incorrect password attempt" did, and
#: the person was asked again for a password that was never the problem (observed 2026-09-20 on
#: `echo … | sudo tee …`, where sudo's stdin is the pipe: three prompts in two minutes, each
#: answered, each useless). Negative evidence wins, because it is the one that cannot be fixed by
#: asking.
_SUDO_NEVER_GOT_ONE = ("no password was provided", "a password is required",
                       "a terminal is required", "no askpass")


_PIPED_SUDO_RE = re.compile(r"\|\s*sudo\b")


def _piped_sudo_hint(command: str, stderr: str):
    """Why no password could reach a `sudo` that sits behind a pipe — or None.

    `echo … | sudo tee …` gives sudo the PIPE as its stdin, which is exactly where `sudo -S`
    expects the password, so the piped data is read as the password and the real one never
    arrives. Prompting cannot fix it; the command has to be written differently. Without saying
    so, the model reran the same shape three times and the person typed their password each
    time (2026-09-20, seq 1188-1190)."""
    if not _PIPED_SUDO_RE.search(command or ""):
        return None
    low = (stderr or "").lower()
    if not any(s in low for s in _SUDO_NEVER_GOT_ONE):
        return None
    return ("sudo here reads its stdin from the pipe, which is where its password would have to "
            "go — so no password can be supplied to it and asking for one cannot help. Write it "
            "without the pipe into sudo, e.g. `sudo tee f <<'EOF'` … or `sudo sh -c 'cat > f'` "
            "with the content inside, or arrange a NOPASSWD sudoers rule for the command.")


def _sudo_wrong_password(stderr: str) -> bool:
    low = stderr.lower()
    if any(s in low for s in _SUDO_NEVER_GOT_ONE):
        return False
    return "sudo" in low and any(s in low for s in _SUDO_WRONG_PASSWORD)


# Escalation / system-control / shell-injection markers — never auto-approve these, regardless
# of paths. ('$home' covers ~ expansion; '..'/'~' handled per-token below.)
_HARD_NEVER = (
    "~", "$home", "${home}", "$(", "`", "sudo", "shutdown", "reboot", "killall", "mkfs",
    "chmod -r 777", "git push", "| sh", "|sh", "| bash", "|bash",
)
_HARMLESS_TARGETS = {"/dev/null", "/dev/stdout", "/dev/stderr"}


def names_closed_root(command: str, work_dir: str, roots: list[str]) -> str | None:
    """The closed folder a command names or runs in, or None. Best effort, like `crosses_component`: it
    reads the paths written in the command (absolute, `~`/`$HOME`, or relative to its directory) — it
    keeps a run from walking into a folder it was told about, not out of one it is trying to reach."""
    if not roots:
        return None
    home = os.path.expanduser("~")
    text = (command or "").replace("${HOME}", home).replace("$HOME", home)
    text = re.sub(r"(?<![\w/])~(?=/|\b)", home, text)
    wd = os.path.abspath(work_dir) if work_dir else ""
    spots = [wd] if wd else []
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    for raw in tokens:
        for t in re.split(r"[=:;&|()<>\s]+", raw):
            if t and ("/" in t or t == ".."):
                spots.append(os.path.abspath(t if t.startswith("/") else os.path.join(wd or "/", t)))
    for root in roots:
        r = os.path.abspath(root).rstrip(os.sep)
        real = os.path.realpath(r)
        for s in spots:
            for cand in {s, os.path.realpath(s)}:
                if cand in (r, real) or cand.startswith(r + os.sep) or cand.startswith(real + os.sep):
                    return r
        # inside a quoted `bash -c "…"` and the like — a whole folder name, not `…-api-other`
        if any(re.search(re.escape(x) + r"(?![\w.-])", text) for x in {r, real}):
            return r
    return None


def confined_to_workdir(command: str, work_dir: str) -> bool:
    """True if a risky command's effect is plausibly limited to the working dir, so it's safe to
    auto-approve (the change stays in the project and is reversible via the checkpoint/undo).
    Absolute paths are allowed ONLY when they resolve INSIDE work_dir; anything that escalates,
    pipes to a shell, or reaches outside the project (incl. via `..`) → False (still needs the
    user's approval)."""
    if not command or not work_dir:
        return False
    low = command.lower()
    if any(m in low for m in _HARD_NEVER) or re.search(r"\b(dd|fork)\b", low):
        return False
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False  # unparseable → be safe, ask
    wd = os.path.abspath(work_dir)
    for raw in tokens:
        t = re.sub(r"^\d*(?:>>|>|<)", "", raw)  # drop a redirect prefix (2>, >, >>, <)
        if not t or t in _HARMLESS_TARGETS or not ("/" in t or t == ".."):
            continue  # operators, flags, and single-segment relative names stay in the dir
        resolved = os.path.abspath(t if t.startswith("/") else os.path.join(wd, t))
        if resolved != wd and not resolved.startswith(wd + os.sep):
            return False  # path escapes the project folder
    return True


def crosses_component(command: str, work_dir: str, scope: dict | None) -> str | None:
    """The other component a shell command names a path in, or None.

    BEST EFFORT, and deliberately labelled as such: it tokenizes the command the same way
    `confined_to_workdir` does, so it catches the ordinary `cat ../store/db.py` or
    `sed -n '1,80p' src/store/x.py`. It does NOT catch `grep -r foo .`, `python -c`, command
    substitution, or anything encoded — and it is not meant to. The real boundary gate is the
    post-leaf diff verdict in the engine, which sees what a command CHANGED regardless of how it
    was written. This is only here to keep in-scope work the path of least resistance.
    """
    if not command or not work_dir or not scope:
        return None
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None
    from glyph.knowledge.components import is_generated, scope_violations
    comps = scope.get("components") or []
    ids = scope.get("ids") or []
    if not comps or not ids:
        return None
    wd = os.path.abspath(work_dir)
    candidates: list[str] = []
    for raw in tokens:
        t = re.sub(r"^\d*(?:>>|>|<)", "", raw)
        if not t or t.startswith("-") or t in _HARMLESS_TARGETS:
            continue
        resolved = os.path.abspath(t if t.startswith("/") else os.path.join(wd, t))
        if resolved == wd or not resolved.startswith(wd + os.sep):
            continue                       # outside the project is the workdir gate's business
        rel = os.path.relpath(resolved, wd).replace(os.sep, "/")
        if rel.startswith(".glyph/") or is_generated(rel, comps):
            continue
        candidates.append(rel)
    bad = scope_violations(candidates, comps, ids)
    return bad[0][1] if bad else None


# Python is arbitrary code, so the bar for auto-approval is HIGHER: any vector that can shell
# out, reach the network, escalate, or touch the filesystem destructively/outside the project
# means we still ask. What's left (read files, regex, parse, edit files inside the project) is
# reversible via the checkpoint/undo.
_PY_DANGER = (
    "os.system", "subprocess", "os.popen", "popen(", "pty.", "commands.", "os.exec",
    "socket", "requests", "urllib", "httpx", "http.client", "ftplib", "smtplib", "asyncio.create_subprocess",
    "shutil.rmtree", "os.remove", "os.unlink", "os.rmdir", ".unlink(", "rmtree(",
    "sudo", "eval(", "exec(", "compile(", "__import__", "expanduser", "ctypes",
)


def confined_python(code: str, work_dir: str) -> bool:
    """True if a python snippet is safe to auto-approve in 'boss' mode: no shell-out/network/
    escalation/destructive vectors, and every absolute (or ..-relative) path literal resolves
    INSIDE work_dir. Conservative — anything unrecognised → False (still asks)."""
    if not code or not work_dir:
        return False
    # The danger-word scan ignores string CONTENTS: a flagged word inside a string being WRITTEN to a
    # file (e.g. saving game code that contains "socket"/"exec"/"eval") is not a dangerous CALL, and
    # flagging it produced needless approval prompts for scripts that "just write a file". Blank string
    # literals (incl. triple-quoted) before scanning, so only real call sites match.
    stripped = re.sub(r'""".*?"""|\'\'\'.*?\'\'\'|"[^"]*"|\'[^\']*\'', '""', code, flags=re.DOTALL)
    low = stripped.lower()
    if any(d in low for d in _PY_DANGER) or "~" in stripped:
        return False
    wd = os.path.abspath(work_dir)
    for lit in re.findall(r"""["']([^"']*)["']""", code):
        if lit.startswith("/"):
            if lit == "/dev/null":
                continue
            resolved = os.path.abspath(lit)
            if resolved != wd and not resolved.startswith(wd + os.sep):
                return False
        elif ".." in lit.split("/"):
            resolved = os.path.abspath(os.path.join(wd, lit))
            if resolved != wd and not resolved.startswith(wd + os.sep):
                return False
    return True

# This Godot project is driven through Fennara over MCP. `shell` is the last door left open for
# bypassing that: `GodotTool` is narrowed to `export` only (godot.py's `_FENNARA_REPLACEMENT`),
# and a task's machine `checks` already refuse this same invocation shape
# (`plan_guard.godot_shell_check_refusal`). Both share ONE detector —
# `glyph.agent.engine_detect.invokes_godot_binary` — so "does this command invoke Godot" is
# decided in exactly one place; this dict holds the MESSAGE for the caller left, a live shell
# command, which needs different advice than a task check: it names the Fennara tool that does
# the same job, keyed by `engine_detect.godot_shell_intent`'s classification, so the model is
# routed forward instead of just told "no". A bare refusal is what sent a real run into a
# hand-rolled background process and a hand-edit of project.godot instead of `project_settings`.
#
# Deliberately NOT attempted: detecting a shell command that WRITES an editor-tracked file (a
# heredoc into project.godot, `sed -i` on a .gd). That needs a shell parser, not a text
# predicate, and chasing every way to hide a write from one is an arms race this guard is not
# positioned to win — unlike `FilesTool`'s equivalent refusal, which has the luxury of a single
# structured `path` argument rather than free-form shell text. Left alone on purpose.
_GODOT_FENNARA_SHELL_MSG = {
    "editor": (
        "Do not open Godot yourself — `open -a Godot` or a Godot command opens the Project Manager "
        "(or a second editor), not this project, and Fennara cannot bind to it. Call the `godot` "
        "tool with action `open_editor`: Glyph opens the right project folder and waits until "
        "Fennara has connected."),
    "import": (
        "Do not start a second Godot editor to import assets — the editor that is already open on "
        "this project imports new and changed files by itself, and two editors writing the import "
        "cache conflict. To force a rescan now, call `run_scene_edit_script` with a script that "
        "runs `EditorInterface.get_resource_filesystem().scan()`; to inspect or change an asset's "
        "import settings, use `run_asset_import_script`."),
    "diagnostics": (
        "This Godot project is driven through Fennara — do not shell out to the Godot binary for "
        "script diagnostics. Use the `script_diagnostics` Fennara tool instead; it checks inside "
        "the live editor rather than starting a second, competing Godot process."),
    "runtime": (
        "This Godot project is driven through Fennara — do not shell out to run the game or a "
        "scene. Use the `runtime_session` and `runtime_script` Fennara tools instead; they drive "
        "the SAME editor instance Fennara already has open, not a second process."),
    "other": (
        "This Godot project is driven through Fennara — do not shell out to the Godot binary. Use "
        "Fennara's MCP tools instead: `script_diagnostics`, `validate_scene`, `get_scene_tree`, "
        "`screenshot_scene`, and `project_settings` cover inspection, validation and "
        "configuration without a second Godot process. (Only export — `--export-release` / "
        "`--export-debug` — is exempt: Fennara has no export path, so that stays here.)"),
}


# Cap one stream of a command's output, as Claude Code's Bash does (30,000 characters): head and tail
# kept, and the last error. It was 8,192, and the cut happened before anything was stored — so the
# "full output" was saved nowhere. Past this, the loop's per-window cap (loop._cap_result_payload)
# decides what the model sees, and `recall` reaches the rest of what is kept here.
MAX_OUTPUT = 30_000


_KILL_RE = re.compile(r"\b(?:kill|pkill|killall)\b|\bfuser\s+-[a-zA-Z]*k", re.IGNORECASE)
_SERVER_RE = re.compile(
    r"\b(?:http\.server|SimpleHTTPServer|uvicorn|gunicorn|flask|vite|next|nuxt|astro|"
    r"webpack-dev-server|live-server|browser-sync|http-server|serve|caddy|nginx|php\s+-S|"
    r"ruby\s+.*-run|nc\s+-[a-zA-Z]*l|socat|python3?\b|node\b)",
    re.IGNORECASE,
)


def glyph_port_refusal(command: str, port: int | None = None) -> str | None:
    """Refusal message when `command` would bind/serve on Glyph's own server port or kill
    processes on it (which kills Glyph itself), or None when safe. Read-only probes like
    `curl http://localhost:<port>` or `lsof -iTCP:<port>` without kill are allowed."""
    if port is None:
        from glyph import config as _cfg
        port = int(getattr(_cfg, "SERVER_PORT", 8765) or 0)
    cmd = command or ""
    if not cmd.strip():
        return None
    if _KILL_RE.search(cmd) and re.search(r"\bglyph\.server\b", cmd, re.IGNORECASE):
        return (f"Refused: this command targets Glyph's own server process (`glyph.server`). "
                f"Never kill Glyph's server; pick a different port (e.g. 9090 or 8123) for your app.")
    if not port or port <= 0:
        return None
    p = str(port)
    has_port = bool(re.search(rf"(?<!\d){re.escape(p)}(?!\d)", cmd))
    if not has_port:
        return None
    if _KILL_RE.search(cmd):
        return (f"Refused: port {p} is Glyph's own server port — killing processes on port {p} "
                f"shuts down Glyph itself. Leave port {p} untouched and use a different free port "
                f"(e.g. 9090 or 8123) for your app.")
    bind_pat = re.compile(
        rf"(?:--port(?:=|\s+)|-p\s+|-l\s+|\bPORT\s*=\s*|http\.server\s+|"
        rf"(?<!://)(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::\]):){re.escape(p)}(?!\d)",
        re.IGNORECASE,
    )
    if _SERVER_RE.search(cmd) and bind_pat.search(cmd):
        return (f"Refused: port {p} is reserved for Glyph's own server. Start your app on a "
                f"different free port (e.g. 9090 or 8123) instead of {p}.")
    return None


class ShellArgs(BaseModel):
    command: str = Field(
        ...,
        description="The shell command to run. Runs on the user's real machine with their permissions.",
    )
    workdir: str | None = Field(
        default=None, description="Working directory to run the command in."
    )
    timeout_sec: int = Field(
        default=60, description="Kill the command if it runs longer than this."
    )
    background: bool = Field(
        default=False,
        description=("Run as a long-lived background process (servers, watchers). Returns "
                     "immediately with a process_id + log_path instead of waiting; the process "
                     "is tracked and stoppable in the Processer tab. Use this for dev servers."),
    )


def _truncate(text: str) -> tuple[str, bool]:
    """At most ~MAX_OUTPUT characters for the model: long lines capped, the head and the tail kept,
    and the last error (with the lines that say where) kept when it falls in between. The head alone
    was kept before — for an error at the end of a long line, that was none of the error."""
    return shape_ends(text, limit=MAX_OUTPUT, head=2048, line_cap=2000)


class ShellTool(Tool):
    name = "shell"
    # The guidance that used to sit in the persona's tool list lives here, so it reaches every run
    # that has a shell and none that does not: sudo (a model kept answering "I can't sudo"), the
    # background rule (`&`/`nohup` leaked untracked processes) and the ssh note (a remote shell
    # was treated as the local working directory).
    description = (
        "Run a command on the person's machine (full access, their permissions); returns stdout, "
        "stderr and exit code. You DO have sudo: run `sudo …` (or `ssh host \"sudo …\"`) directly — "
        "Glyph prompts the person for the password; you never see it. Never say you can't sudo or "
        "ask them to run it. Anything long-running (a server): background=true (or end the "
        "command with `&`), then tail the returned log_path. ssh lands on a DIFFERENT "
        "machine where the local working directory and `files` do not apply: use absolute remote "
        "paths, chain `cd /path && …` in ONE ssh call, and say which server you are on."
    )
    args_model = ShellArgs

    def __init__(self, env: dict | None = None):
        # Extra env vars (e.g. project secrets) merged into the subprocess
        # environment, so the agent can use $TOKEN without the value being
        # printed into the model context.
        self.env = env or {}
        # Session working directory: commands run here by default (when no explicit
        # workdir is given). Set by the engine per run from the session's chosen folder.
        self.cwd = None
        # Set by the engine in "boss approves" mode.
        self.require_approval = False
        self.approver = None  # async (command) -> bool
        #: A judge's shell (engine `_wire_judge`): a command naming a secret file is refused.
        self.secrets_closed = False
        # True = this run may not reach another machine's shell (the issue desk's unattended runs).
        self.no_remote = False
        #: Folders a command may not name — the person's own checkouts, for an issue desk run that works
        #: in its own copy (agent/desk_kinds.own_copy_only).
        self.closed_roots: list[str] = []
        #: (command, folder) -> why it may not run, or "" (the desk's setup run: agent/desk_kinds.wire_setup).
        self.refuse = None
        # Set by the engine: async (force, key, prompt) -> str | None. Asked for the password when
        # a command needs it, keyed per machine so two servers don't share one slot; the password is
        # fed to sudo via stdin and never logged/persisted.
        self.password_provider = None
        # Set by the engine per run so background processes can be tracked + attributed.
        self.process_manager = None
        self._project_id = None
        self._session_id = None
        # Component boundary, or None for no scope. Used ONLY for the best-effort path detector
        # below — a shell cannot be confined by pattern-matching its text, and the real gate is the
        # post-leaf diff verdict in the engine.
        self.component_scope = None
        self.component_approver = None   # async (path_or_command, action) -> bool
        # True = this is a Godot project on the Fennara backend: refuse a shell invocation of the
        # Godot binary itself (see `_GODOT_FENNARA_SHELL_MSG` above for the full reasoning — this
        # is the same rule as GodotTool's export-only narrowing and plan_guard's task-check
        # refusal, applied to the one door `shell` left open). Set per run by the engine from
        # is_godot_fennara(engine, backend); False everywhere else (no guard).
        self.godot_fennara = False
        # True = a Godot project on a backend other than CLI-only: refuse only launching Godot as a
        # macOS app (`open -a Godot`), which opens the Project Manager, not the project.
        self.godot_project = False
        # Computer use (glyph/tools/gui_commands.py): `() -> bool`, is Cua Driver installed? Set by
        # build_registry. While it is, a GUI-driving command is refused outright (the `computer`
        # tool is the way); while it is not, it runs only with `gui_approver`'s yes — the person's,
        # per command, never auto-approve's and never an unattended run's (the engine wires it).
        # Neither set (a shell built outside a run) = refused.
        self.computer_installed = None
        self.gui_approver = None  # async (command) -> bool
        # async (cwd, refspec) -> refusal | None: the github tool's around-the-PR check, applied to a
        # shell `git push` (glyph.agent.github_gate.make_push_guard). Set by the engine per run.
        self.push_guard = None
        # The run's mark (glyph.leftovers.MARK), set by the engine per run. Every process a command
        # starts inherits it, however far it detaches — how the run finds, at its end, what it
        # left running.
        self.run_mark: str | None = None
        # glyph.agent.checkout_watch.Watch, set by the engine per run for the main run and each
        # delegate: every command goes into the run's ledger of who works where, and a review's is
        # checked against git. None (a shell built outside a run, a plan leaf) = run as is.
        self.watch = None

    def _touches_glyph_root(self, command: str, workdir: str | None = None) -> bool:
        # True if the command runs in, or references, Glyph's own repo — unless the SESSION is
        # deliberately working inside it. Closes two holes: an explicit workdir=/…/glyph (the model
        # set this to explore Glyph), and `cat /…/glyph/…` in the command text.
        from glyph.config import GLYPH_ROOT
        root = os.path.realpath(GLYPH_ROOT)

        def _under(p) -> bool:
            rp = os.path.realpath(str(p))
            return rp == root or rp.startswith(root + os.sep)

        if self.cwd and _under(self.cwd):
            return False  # the session itself is inside Glyph (developing Glyph) → allow
        eff = workdir or self.cwd
        if eff and _under(eff):
            return True   # the command would RUN inside Glyph's repo
        return re.search(re.escape(GLYPH_ROOT) + r"($|[/\s'\"])", command) is not None

    def _env_with_mark(self) -> dict:
        """The env the agent's commands run with on top of Glyph's own: project secrets, the run's
        mark, and the hook that names the bot account on every `git commit` the agent makes."""
        from glyph.leftovers import MARK
        from glyph.github.coauthor import hook_env
        env = {**self.env, MARK: self.run_mark} if self.run_mark else dict(self.env)
        return {**env, **hook_env({**os.environ, **env})}

    async def _gui_gate(self, command: str, cwd: str | None = None) -> dict | None:
        """None when the command drives no app on the screen (or the person allowed it); else the
        refusal to return. Checked on the command as written, before anything runs."""
        said = await gui_commands.gate(drives_gui(command, cwd=cwd or self.cwd or None,
                                                  project=self.cwd or None), command,
                                       computer_installed=self.computer_installed,
                                       approver=self.gui_approver)
        if said is None:
            return None
        return {"ok": False, "exit_code": None, "stdout": "", "stderr": said, "truncated": False,
                "timed_out": False, "denied": True}

    async def run(self, args: ShellArgs) -> dict:
        if self.watch is None:
            return await self._run(args)
        return await self.watch.around(args.workdir or self.cwd, args.command,
                                       lambda: self._run(args))

    async def _run(self, args: ShellArgs) -> dict:
        _closed = names_closed_root(args.command, args.workdir or self.cwd, self.closed_roots)
        if _closed:
            return {"ok": False, "exit_code": None, "stdout": "", "stderr": (
                f"{_closed} is the person's own checkout, not the copy this run works in ({self.cwd}). "
                "The code this run is about is in its copy; work there."),
                "truncated": False, "timed_out": False, "denied": True}
        if self.closed_roots and runs_in_local_container(args.command):
            return {"ok": False, "exit_code": None, "stdout": "", "stderr": (
                f"Running commands inside a local Docker container (`docker exec`) executes against the "
                f"person's own checkout, not the copy this run works in ({self.cwd}). Run checks directly "
                "in your copy instead."),
                "truncated": False, "timed_out": False, "denied": True}
        if self.no_remote and opens_remote_shell(args.command):
            return {"ok": False, "exit_code": None, "stdout": "", "stderr": _NO_REMOTE_MSG,
                    "truncated": False, "timed_out": False, "denied": True}
        _why = self.refuse(args.command, args.workdir or self.cwd or "") if self.refuse else ""
        if _why:
            return {"ok": False, "exit_code": None, "stdout": "", "stderr": f"Refused: {_why}.",
                    "truncated": False, "timed_out": False, "denied": True}
        if self.secrets_closed:
            from glyph.tools.secret_files import SECRET_REFUSAL, names_secret_file
            _secret = names_secret_file(args.command)
            if _secret:
                return {"ok": False, "exit_code": None, "stdout": "",
                        "stderr": SECRET_REFUSAL.format(name=_secret),
                        "truncated": False, "timed_out": False, "denied": True}
        if self._touches_glyph_root(args.command, args.workdir):
            return {"ok": False, "exit_code": None, "stdout": "",
                    "stderr": ("The command touches Glyph's own source code (the tool itself), not "
                               "the user's project. Work only in the session's project folder."),
                    "truncated": False, "timed_out": False, "denied": True}
        _port_err = glyph_port_refusal(args.command)
        if _port_err:
            return {"ok": False, "exit_code": None, "stdout": "", "stderr": _port_err,
                    "truncated": False, "timed_out": False, "denied": True}
        if (self.godot_fennara or self.godot_project) and not self.godot_fennara:
            from glyph.agent.engine_detect import opens_godot_app
            if opens_godot_app(args.command):
                # The default backend too: `open -a Godot` was the incident's own command, and on a
                # Godot project it opens the Project Manager whatever the backend is.
                return {"ok": False, "exit_code": None, "stdout": "",
                        "stderr": _GODOT_FENNARA_SHELL_MSG["editor"],
                        "truncated": False, "timed_out": False, "denied": True}
        if self.godot_fennara:
            from glyph.agent.engine_detect import godot_shell_intent
            _intent = godot_shell_intent(args.command)
            if _intent and _intent != "export":
                return {"ok": False, "exit_code": None, "stdout": "",
                        "stderr": _GODOT_FENNARA_SHELL_MSG.get(_intent, _GODOT_FENNARA_SHELL_MSG["other"]),
                        "truncated": False, "timed_out": False, "denied": True}
        # Godot has a dedicated tool (binary auto-detected); it is NOT on PATH. Redirect a shell
        # `godot …` to the tool instead of failing with "command not found" (which loops the agent).
        _first = (args.command or "").strip().split()[:1]
        if _first and _first[0] in ("godot", "godot4") and shutil.which(_first[0]) is None:
            return {"ok": False, "exit_code": None, "stdout": "",
                    "stderr": ("Godot is not on PATH — do NOT run it via shell. Use the `godot` tool "
                               "instead (actions: check / run / script / export / info / render / "
                               "open_editor — open_editor to open the editor on the project)."),
                    "truncated": False, "timed_out": False, "denied": True}
        # Fix 2: '&'/'nohup' no longer refused — code does what the refusal asked the model to do.
        # The refusal was the largest single one in a month (78, each a wasted round trip to say
        # "background: true" again). A command ending in a lone `&` IS a request for a background
        # process: it runs as a tracked one. Any other `&`/`nohup` runs in the foreground, and what
        # it started is reaped with its process group when it ends (Fix 1, _exec) — nothing leaks
        # either way, which was the only thing the refusal protected.
        _jobs_note = None
        if not args.background and (backgrounding_operator(args.command) or _uses_nohup(args.command)):
            tracked = _trailing_job(args.command)
            if tracked is not None and self.process_manager is not None:
                args = args.model_copy(update={"command": tracked, "background": True})
                _jobs_note = TRACKED_NOTE
            else:
                _jobs_note = REAPED_NOTE
        # A commit message lands in history everyone reads: English, whatever language the person
        # speaks (glyph/tools/english_check.py). A refusal that asks nobody, so before the GUI gate.
        # No side door around the github tool: `gh` merging/closing as whoever is logged in, or a
        # push that lands an open PR's head on its base (glyph/tools/github_commands.py).
        from glyph.tools.github_commands import GH_REFUSAL, gh_closing, git_pushes
        _here = args.workdir or self.cwd or None
        _gh = gh_closing(args.command, _here)
        if _gh:
            return {"ok": False, "exit_code": None, "stdout": "",
                    "stderr": f"Not run ({_gh}): {GH_REFUSAL}.",
                    "truncated": False, "timed_out": False, "denied": True}
        if self.push_guard is not None:
            for _pcwd, _spec in git_pushes(args.command, _here):
                _around = await self.push_guard(_pcwd, _spec)
                if _around:
                    return {"ok": False, "exit_code": None, "stdout": "", "stderr": _around,
                            "truncated": False, "timed_out": False, "denied": True}
        _lang = _commit_language_refusal(args.command, args.workdir or self.cwd or None)
        if _lang is not None:
            return {"ok": False, "exit_code": None, "stdout": "", "stderr": _lang,
                    "truncated": False, "timed_out": False, "denied": True}
        _gui = await self._gui_gate(args.command, args.workdir)
        if _gui is not None:
            return _gui
        # Best-effort component check: catches the ordinary `cat ../store/db.py`, not `grep -r .`
        # or `python -c`. Asks rather than refuses, because a false positive here (a path-looking
        # token that is not a path) must not be able to block legitimate work.
        _crossed = crosses_component(args.command, args.workdir or self.cwd or "",
                                     self.component_scope)
        if _crossed and self.component_approver is not None:
            if not await self.component_approver(args.command, "shell"):
                return {"ok": False, "exit_code": None, "stdout": "",
                        "stderr": (f"This command reaches into component '{_crossed}', which this "
                                   f"task does not own, and that was not approved. Use its public "
                                   f"interface — or report that the interface is missing what you "
                                   f"need."),
                        "truncated": False, "timed_out": False, "denied": True}
        if self.require_approval and self.approver and is_risky(args.command):
            if not await self.approver(args.command):
                return {"ok": False, "exit_code": None, "stdout": "",
                        "stderr": "Command not approved by the user.",
                        "truncated": False, "timed_out": False, "denied": True}
        if args.background:
            if self.process_manager is None:
                return {"ok": False, "error": "Background execution is not available here."}
            rec = await self.process_manager.start(
                args.command, args.workdir or self.cwd, self._project_id, self._session_id,
                env=self._env_with_mark())
            out = {"ok": True, "background": True, "process_id": rec["id"], "pid": rec["pid"],
                   "log_path": rec["log_path"],
                   "hint": ("Running in the background — see the Processes tab. Read output with shell: "
                            f"tail -n 50 {rec['log_path']}")}
            if _jobs_note:
                out["note"] = _jobs_note
            return out

        # sudo needs a password but a subprocess has no tty to type it in. Ask the user (once per
        # machine, held for the session by the engine) and feed it to `sudo -S` via stdin — never
        # the command text.
        command = args.command
        pw_input = None
        sudo_key, sudo_prompt = _sudo_cache_key(command)
        if sudo_key.startswith("sudo:"):
            # Ask ssh which machine-and-account this is, rather than keying on how the command
            # happened to spell it — see `_ssh_identity`. A bare host and a `user@host` for the
            # same server used to cost two prompts.
            _ident = await _ssh_identity(sudo_key[len("sudo:"):])
            sudo_key, sudo_prompt = f"sudo:{_ident}", f"sudo password for {_ident}"
        if self.password_provider is not None and _uses_sudo(command):
            pw = await self.password_provider(False, key=sudo_key, prompt=sudo_prompt)
            if pw:
                command = _inject_sudo_stdin(command)
                pw_input = (pw + "\n").encode()

        # Reuse one ssh connection per server (fewer prompts, faster). Only touches a real ssh
        # command; the socket lives under GLYPH_HOME/ssh.
        if _SSH_WORD.search(command):
            _ensure_ssh_dir()
            command = _inject_ssh_controlmaster(command)

        # A copy of each file the command names that git could not give back (keep_copies.py):
        # the command runs as written, and a file it empties is said, with where the copy is.
        # Before the askpass socket below: nothing may be awaited between opening it and the try.
        kept = await keep_copies.before(args.command, args.workdir or self.cwd, self._session_id)

        # Password-auth ssh: serve the login password over a one-shot unix socket via SSH_ASKPASS.
        ssh_env = None
        ssh_cleanup = None
        waiting = _HumanWait()      # the person's time at a prompt is not the command's runtime
        if self.password_provider is not None and _SSH_WORD.search(command):
            host = _ssh_host(command) or "server"
            command = _inject_ssh_login_opts(command)
            ssh_env, ssh_cleanup = await self._start_ssh_askpass(host, force=False, waiting=waiting)
        try:
            result = await self._exec(command, pw_input, args, extra_env=ssh_env, waiting=waiting)
            if pw_input is not None and not result["ok"] and _sudo_wrong_password(result.get("stderr", "")):
                # Wrong sudo password → re-prompt once and retry. Under the SAME key it failed
                # under: correcting the wrong slot leaves this machine asking on every command.
                pw2 = await self.password_provider(True, key=sudo_key, prompt=sudo_prompt)
                if pw2:
                    result = await self._exec(command, (pw2 + "\n").encode(), args,
                                              extra_env=ssh_env, waiting=waiting)
            elif ssh_env is not None and not result["ok"] and _ssh_auth_failed(result.get("stderr", "")):
                # Wrong ssh login password → fresh prompt, one retry.
                await ssh_cleanup()
                ssh_cleanup = None
                host = _ssh_host(command) or "server"
                ssh_env, ssh_cleanup = await self._start_ssh_askpass(host, force=True,
                                                                     waiting=waiting)
                result = await self._exec(command, pw_input, args, extra_env=ssh_env,
                                          waiting=waiting)
        finally:
            if ssh_cleanup is not None:
                await ssh_cleanup()
        if isinstance(result, dict) and not result.get("ok"):
            # Said on the failure the model READS, not only in a comment here: without it the same
            # shape was rerun three times and the person typed their password at each one.
            hint = _piped_sudo_hint(args.command, result.get("stderr", ""))
            if hint:
                result["hint"] = hint
        if _jobs_note and isinstance(result, dict) and not result.get("stopped"):
            result["note"] = _jobs_note     # the observed account (`stopped`) says it better
        return keep_copies.say(kept, result)

    async def _start_ssh_askpass(self, host: str, force: bool,
                                 waiting: _HumanWait | None = None):
        """Serve the ssh login password over a one-shot 0600 unix socket. Returns (env, cleanup).
        The password is fetched lazily on connect — a key/alias login never connects, so never
        prompts. The password never enters env/disk/log; only the socket PATH is in env."""
        import uuid as _uuid
        _ensure_ssh_dir()
        sock_path = os.path.join(_ssh_dir(), f"ap-{_uuid.uuid4().hex[:8]}.sock")

        state = {"served": False, "server": None, "task": None}

        async def _serve(reader, writer):
            state["task"] = asyncio.current_task()
            try:
                if state["served"]:
                    return                      # already served once — refuse extra connections
                state["served"] = True
                ident = await _ssh_identity(host)   # one slot per machine, not per spelling
                if waiting is not None:
                    waiting.start()     # from here on the clock is measuring a person, not ssh
                try:
                    pw = await self.password_provider(force, key=f"ssh:{ident}",
                                                      prompt=f"ssh password for {ident}")
                finally:
                    if waiting is not None:
                        waiting.stop()
                writer.write(((pw or "") + "\n").encode())
                await writer.drain()
            except Exception:
                pass
            finally:
                writer.close()
                if state["server"] is not None:
                    state["server"].close()     # stop accepting further connections
        old_umask = os.umask(0o077)
        try:
            server = await asyncio.start_unix_server(_serve, path=sock_path)
        finally:
            os.umask(old_umask)
        state["server"] = server
        os.chmod(sock_path, 0o600)  # belt-and-suspenders; umask above already makes it 0600
        helper = _write_askpass_helper()
        env = {"SSH_ASKPASS": helper, "SSH_ASKPASS_REQUIRE": "force",
               "GLYPH_ASKPASS_SOCK": sock_path}

        async def cleanup():
            server.close()
            # A handler still at the prompt is asking on behalf of a command that is now over.
            # Cancel it, or its question stays on screen with nobody listening for the answer —
            # a ghost card beside the real one (observed 2026-09-20, session be8e7f46).
            task = state.get("task")
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
            try:
                await server.wait_closed()
            except Exception:
                pass
            try:
                os.unlink(sock_path)
            except OSError:
                pass

        return env, cleanup

    #: How often to look again while someone is still standing at a prompt.
    _PROMPT_RECHECK = 0.25

    async def _await_command(self, proc, pw_input, timeout_sec: float,
                             waiting: _HumanWait | None) -> None:
        """Wait for the command, NOT counting time a person spent at a prompt it raised.

        The timeout is there to bound the command's work. The ssh login password is served while
        the command runs, so that clock was measuring the person instead: away from the keyboard,
        ssh was killed at 60 s, the run moved on, and the next command asked again — three prompts
        for one password (observed 2026-09-20, session be8e7f46).

        `asyncio.wait_for` cannot express this: it cancels the wait when it fires, and how long the
        person took is only known once they answer. So the deadline is extended by whatever has
        accrued, and the wait is `asyncio.wait`, which leaves the task running when it expires."""
        comm = asyncio.ensure_future(proc.communicate(input=pw_input))
        deadline = time.monotonic() + timeout_sec
        credited = 0.0
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    gained = (waiting.elapsed() if waiting is not None else 0.0) - credited
                    if gained <= 0:
                        raise asyncio.TimeoutError
                    credited += gained
                    deadline += gained
                    # They may still be at the prompt: look again shortly rather than spin.
                    remaining = max(deadline - time.monotonic(), self._PROMPT_RECHECK)
                done, _ = await asyncio.wait({comm}, timeout=remaining)
                if done:
                    await comm          # surface anything communicate() raised
                    return
        finally:
            if not comm.done():
                comm.cancel()           # same as wait_for: the wait is over, so is the read

    async def _exec(self, command: str, pw_input: bytes | None, args: ShellArgs,
                    extra_env: dict | None = None,
                    waiting: _HumanWait | None = None) -> dict:
        own = self._env_with_mark()
        if own or extra_env:
            proc_env = {**os.environ, **own, **(extra_env or {})}
        else:
            proc_env = None
        # Output goes to files, not pipes: a runtime that prints an error and exits loses everything
        # past a pipe's buffer — 8 KB under uvloop. A `node -e "require('./big.geojson')"` showed the
        # model 8,192 characters of coordinates and never the SyntaxError that explained them.
        pipefail = _pipes_into_drain(command)
        out_f = tempfile.TemporaryFile()
        err_f = tempfile.TemporaryFile()
        try:
            proc = await asyncio.create_subprocess_shell(
                _PIPEFAIL + command if pipefail else command,
                # DEVNULL when no password is piped in: inheriting the server's open stdin lets
                # interactive CLIs (create-vite, npm init, …) block until timeout instead of
                # seeing immediate EOF.
                stdin=asyncio.subprocess.PIPE if pw_input is not None else asyncio.subprocess.DEVNULL,
                stdout=out_f,
                stderr=err_f,
                cwd=args.workdir or self.cwd,
                env=proc_env,
                start_new_session=True,  # own process group so we can kill children
                executable=command_shell(),  # bash, not /bin/sh: see procgroup.command_shell
            )
        except BaseException:
            out_f.close()
            err_f.close()
            raise
        # Capture the pgid RIGHT AFTER SPAWN, never in `finally`: by the time cleanup runs,
        # communicate() has already reaped the group leader and a fresh lookup would fail. The
        # reasoning lives in glyph.procgroup.group_pgid, which every runner in the repo now shares.
        pgid = group_pgid(proc)

        timed_out = False
        try:
            try:
                await self._await_command(proc, pw_input, args.timeout_sec, waiting)
            except asyncio.TimeoutError:
                timed_out = True
                reap_group(pgid)
                await proc.wait()
        finally:
            # Reap the WHOLE process group on every exit path — success, failure, or timeout —
            # not only on timeout. This is the fix for the 2026-08-18 incident: a command that
            # backgrounds a child with '&' and then returns quickly (well inside its timeout)
            # used to leave that child running. It gets re-parented to init and becomes invisible
            # to everything, including Glyph's own Processes tab (which only tracks
            # `background: true` runs) — four orphaned `node` processes pinned ~95% CPU each for
            # four hours before a human spotted them in Activity Monitor. Runs AFTER communicate()
            # so stdout/stderr are already fully captured; a clean exit means the group is already
            # empty, which is the normal case and why reap_group returns False rather than raising.
            # Who is still there is read first, so the result can say what was stopped.
            stopped = [] if timed_out else group_members(pgid)
            reap_group(pgid)

        try:
            stdout_b, stderr_b = read_capture(out_f), read_capture(err_f)
        finally:
            out_f.close()
            err_f.close()
        stdout, t1 = _truncate(stdout_b.decode(errors="replace"))
        stderr, t2 = _truncate(stderr_b.decode(errors="replace"))
        exit_code = proc.returncode
        ok = (not timed_out) and exit_code == 0
        out = {
            "ok": ok,
            "exit_code": exit_code,
            "stdout": stdout,
            "stderr": stderr,
            "truncated": t1 or t2,
            "timed_out": timed_out,
        }
        if pipefail and not ok and not timed_out:
            out["note"] = _PIPEFAIL_NOTE.format(code=exit_code)
        if stopped:
            out["stopped"] = stopped
            said = STOPPED_NOTE.format(n=len(stopped), which="; ".join(stopped))
            out["note"] = f"{out['note']} {said}" if out.get("note") else said
        return out
