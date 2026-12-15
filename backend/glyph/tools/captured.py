"""Run a shell command and keep what it printed — all of it, and the part that matters.

Two ways output went missing, both measured on one blocked task (m2-01, a correct 174-country
GeoJSON whose check could never pass):

1. **The pipe dropped it.** Node makes stderr non-blocking when it is a pipe or socket, prints an
   uncaught error, and exits — anything past the pipe's buffer is gone. The buffer is 65,536 bytes on
   the default asyncio loop and 8,192 under uvloop, which the server really runs on (its subprocess
   stdio is an AF_UNIX socketpair). Node prints the SOURCE LINE it failed on before the error, and
   for a one-line data file that line is the whole file: 464,436 bytes. The `SyntaxError` under it
   never reached Glyph at all. A regular file is never non-blocking, so capture goes to one.
2. **The cut kept the wrong end.** The check stored the last 2,000 characters (all coordinates); the
   shell tool kept the first 8,192 (all coordinates). Lines are capped, and the error — with the
   lines above it that say where — survives the cut.
"""
from __future__ import annotations

import asyncio
import os
import re
import tempfile

from glyph.procgroup import command_shell, group_pgid, reap_group

#: Read at most this much of a capture: the head, and a larger tail (errors come last).
READ_HEAD = 256_000
READ_TAIL = 1_000_000

#: A line that names an error. The LAST one is kept when a cut would drop it: a runtime prints one
#: uncaught error right before it exits, and an earlier `npm warn … error:` is not that.
ERROR_LINE = re.compile(
    r"^\s*(?:[A-Za-z_.]*(?:Error|Exception)\b|Traceback \(most recent call last\)|FAIL(?:ED)?\b|"
    r"panic:|fatal:|error(?:\[\w+\])?:|Error:|✗)")

#: How many lines above an error line still belong to it. Node prints `where:line`, the source
#: line, a caret, an optional hint and a blank line before the error itself.
_CONTEXT_ABOVE = 5


def read_capture(f) -> bytes:
    """Everything in a capture file, or its head and tail when it is very large."""
    size = f.seek(0, os.SEEK_END)
    f.seek(0)
    if size <= READ_HEAD + READ_TAIL:
        return f.read()
    head = f.read(READ_HEAD)
    f.seek(size - READ_TAIL)
    skipped = size - READ_HEAD - READ_TAIL
    # no newline in the marker: the cut is usually inside one enormous line, and splitting it would
    # move the `where:line` header away from the caret that locates it
    return head + f" … [{skipped:,} bytes not read] … ".encode() + f.read()


async def run_shell_captured(cmd: str, *, cwd: str | None = None,
                             env: dict[str, str] | None = None) -> tuple[int, str]:
    """Run `cmd` through bash (procgroup.command_shell) with stdout and stderr into one temp file. (exit code, output).

    `proc.wait()` returns when the shell exits, even if a child it started in the background still
    holds the file open — where `communicate()` would have waited for that child. Not waiting for
    that child is the point; LEAVING IT RUNNING was not, and for a long time this function did.

    Measured 2026-09-19: 69 orphaned `node …/vite` plus 69 `esbuild`, 2.3 GB resident, oldest
    4 d 8 h, almost all PPID 1 — one per Glyph server restart. Two halves of one defect, both here.
    Without `start_new_session` the shell and everything under it joined GLYPH'S OWN process group,
    and `portguard.reclaim_port` SIGTERMs a previous `glyph.server` by PID, never by group: each
    restart cut the children loose to init. And nothing reaped them on the way out.

    So: own group at spawn, whole group killed on EVERY exit path. The reap runs after `wait()` and
    before the file is read, so everything the shell itself printed is already on disk; what it
    drops is only what a background child would have written after the call had returned — which no
    caller ever saw anyway.

    `env` is merged over this process's environment for the command; None runs it with the
    environment exactly as inherited (the call every caller made before it existed)."""
    with tempfile.TemporaryFile() as f:
        proc = await asyncio.create_subprocess_shell(
            cmd, cwd=cwd or None, stdin=asyncio.subprocess.DEVNULL,
            env={**os.environ, **env} if env is not None else None,
            stdout=f, stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,          # own group, so the reap below can reach grandchildren
            executable=command_shell())      # the shell tool's shell: see procgroup.command_shell
        pgid = group_pgid(proc)              # right after spawn: see procgroup.group_pgid
        try:
            await proc.wait()
        finally:
            reap_group(pgid)
        return proc.returncode, read_capture(f).decode(errors="replace")


def cap_lines(text: str, cap: int) -> str:
    """Every line at most `cap` characters, saying how much of it was not shown."""
    return "\n".join(ln if len(ln) <= cap else f"{ln[:cap]}… [+{len(ln) - cap:,} chars]"
                     for ln in (text or "").splitlines())


def _error_block(lines: list[str], *, cap: int = 240, budget: int = 1200) -> str:
    """The last error line and the lines above it that say where, or "". Each line capped at `cap`
    and the block at `budget`, so keeping it can never crowd out the output around it."""
    idx = next((i for i in range(len(lines) - 1, -1, -1) if ERROR_LINE.search(lines[i])), None)
    if idx is None:
        return ""
    block = [ln if len(ln) <= cap else f"{ln[:cap]}… [+{len(ln) - cap:,} chars]"
             for ln in lines[max(0, idx - _CONTEXT_ABOVE): idx + 1]]
    while len(block) > 1 and len("\n".join(block)) > budget:
        block.pop(0)              # drop context from the top; the error line itself stays
    return "\n".join(block)[-budget:]


def shape_tail(text: str, *, limit: int, line_cap: int) -> str:
    """For a verdict: whole when it fits; otherwise lines capped, the tail kept, and the last error
    (with where) kept even when the tail would have dropped it."""
    text = text or ""
    if len(text) <= limit:
        return text.rstrip("\n")
    capped = cap_lines(text, line_cap)
    if len(capped) <= limit:
        return capped
    tail = capped[-limit:]
    block = _error_block(capped.splitlines(), cap=line_cap)
    if not block or block.splitlines()[-1] in tail:
        return tail
    return f"{block}\n…\n{capped[-max(200, limit - len(block) - 3):]}"


def shape_ends(text: str, *, limit: int, head: int, line_cap: int) -> tuple[str, bool]:
    """For a reader: whole when it fits; otherwise lines capped, the head AND the tail kept, and the
    last error (with where) kept when it sits in the part between. (shaped, whether anything was
    left out). The result stays within `limit` plus a short marker."""
    text = text or ""
    if len(text) <= limit:
        return text, False
    capped = cap_lines(text, line_cap)
    if len(capped) <= limit:
        return capped, True
    first = capped[:head]
    tail_room = limit - head
    block = _error_block(capped.splitlines(), cap=240, budget=min(1200, tail_room // 3))
    middle = ""
    if block:
        err = block.splitlines()[-1]
        if err not in first and err not in capped[-tail_room:]:
            middle = f"{block}\n… [more omitted] …\n"
    last = capped[-(tail_room - len(middle)):]
    omitted = max(0, len(capped) - len(first) - len(last))
    return f"{first}\n… [{omitted:,} chars omitted] …\n{middle}{last}", True
