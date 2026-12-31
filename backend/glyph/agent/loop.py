"""The agent tool-calling loop — the heart of M1.

Drives a local model through a task: stream text, dispatch tool calls, feed
results back, repeat until the model answers with no tool call (done) or we hit
the step cap. Every step is emitted as a structured event for the live rail.
"""
from __future__ import annotations

import asyncio
import base64
import inspect
import itertools
import json
import os
import re
import struct
import time
import uuid
from typing import Callable

from pydantic import BaseModel, ValidationError

from glyph.agent import events as ev
from glyph.agent.behaviours import (
    BROWSER_FAILED_THRICE, CACHED_REPEAT_READ, CLAIMED_WITHOUT_TOOL, CUT_OFF,
    DELIBERATING, HANDED_OFF, RECALL_NOTE, REPEAT_SKIP,
    REPEAT_SOFT, find_miss_cap_text, no_final_answer_text, no_progress_text,
    bundle_for, carried, fold_request, fold_said, same_input_cap_text, speak, spoke,
    verify_rejected_retry_text, verify_findings_text, verify_rejected_text, plan_continue_text,
)
from glyph.agent import humanwait as _humanwait
from glyph.agent.verification import NoVerdict, deliverable_kind
from glyph.agent.hooks import Hooks, HoldRunFinished, TurnState, default_hooks
from glyph.agent import progress as _progress
from glyph.agent.llm import AssistantTurn, ModelStalled, ToolCall
from glyph.agent.manifest import Manifest, cited_tools
from glyph.agent.persona import SYSTEM_PERSONA
from glyph.tools.base import ToolRegistry
from glyph import config as _config
from glyph.model_servers import background_width, client_parallel, concurrent_budget
from glyph.agent.worktrees import LandingChain, set_landing_slot
from glyph.agent.background import (NOT_STARTED_REPEAT, BackgroundDelegations, sub_agents_line,
                                     subagent_report_text, task_title)

_STREAMING_FILE_TOOLS = frozenset({
    "files", "write", "edit", "write_file", "edit_file",
    "create_file", "update_file", "append_file", "patch_file",
})


def _is_streaming_file_tool(name: str) -> bool:
    """Tools whose streamed arguments should be forwarded live so the UI can show files being
    written in real time (built-in `files` and MCP file-write tools like `server__write_file`)."""
    if not name:
        return False
    base = name.rsplit("__", 1)[-1].lower()
    return base in _STREAMING_FILE_TOOLS


def _supports_tool_call_delta(llm) -> bool:
    """True when `llm.complete` accepts `on_tool_call_delta` (or `**kwargs`). Keeps simple test
    doubles with a fixed `(messages, tools, on_token, on_reasoning, should_stop)` signature working."""
    try:
        sig = inspect.signature(llm.complete)
    except (TypeError, ValueError):
        return False
    return ("on_tool_call_delta" in sig.parameters
            or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()))


Emit = Callable[[BaseModel], None]

_re = re  # alias used by coarse_fingerprint


# `ssh <host>`, `sudo` and `docker exec <container>` say WHERE and AS WHOM to run something —
# they are not the thing being run. `-o BatchMode=yes` and friends take a value; a bare `-v` does
# not, so the option class below is explicit rather than "anything after a dash".
_SSH_RE = _re.compile(r"^ssh\s+(?:-[bcDEeFIiJLlmOopQRSWw]\s+\S+\s+|-\S+\s+)*(?P<host>[^-\s]\S*)\s+")
_SUDO_RE = _re.compile(r"^sudo\s+(?:-\S+\s+)*")
_EXEC_RE = _re.compile(r"^(?:docker|podman)\s+(?:compose\s+)?exec\s+(?:-\S+\s+)*\S+\s+")
_CD_RE = _re.compile(r"^cd\s+\S+\s*&&\s*")
_SHELL_C_RE = _re.compile(r"^(?:[a-z]*sh)\s+(?:-\S+\s+)*-c\s+")   # a shell, not `python3 -c`


# A nonzero exit from one of these is the ANSWER to the question asked — "no match", "not equal",
# "not installed" — not an attempt that failed. Only code 1 says that: grep 2, diff 2 and pgrep 2
# mean the probe could not run, which is a real failure.
_PROBE_PROGRAMS = frozenset({
    "grep", "egrep", "fgrep", "rg", "ag", "ack",
    "test", "[", "cmp", "diff", "pgrep", "pidof", "which", "command", "type", "hash",
})


def _split_top_level(cmd: str) -> list[str]:
    """Split a command on `|`, `;`, `&&`, `||` and newlines, leaving quoted regions whole — a pipe
    inside `grep -E "a|b"` is part of the pattern, not a pipeline."""
    out: list[str] = []
    buf: list[str] = []
    quote = ""
    i = 0
    while i < len(cmd):
        ch = cmd[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < len(cmd):
                buf.append(cmd[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
            buf.append(ch)
        elif ch in "|;\n" or cmd[i:i + 2] == "&&":
            if cmd[i:i + 2] in ("&&", "||"):
                i += 1
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    out.append("".join(buf))
    return [s for s in (p.strip() for p in out) if s]


def _innermost(cmd: str, pick: int) -> tuple[str, str]:
    """Alternate splitting a command list and peeling its wrappers until neither changes, and
    return (ssh host, the command picked). `pick` is 0 for the FIRST command — what the call is —
    and -1 for the LAST, whose exit status the shell reports. Splitting and peeling have to take
    turns: a wrapper's body is a list of its own, and a list's segment may be another wrapper."""
    host = ""
    for _ in range(8):
        cmd = _CD_RE.sub("", cmd.strip()).strip()   # `cd /a && x` is about x
        segs = _split_top_level(cmd)
        seg = segs[pick] if segs else ""
        h, peeled = _peel_wrappers(seg)
        host = host or h
        if peeled == seg:
            return host, seg
        cmd = peeled
    return host, cmd


def _exit_status_producer(cmd: str) -> str:
    """The program whose exit status the shell reports — `docker logs app | grep x` exits with
    grep's status, so asking "did this command fail?" means asking grep."""
    toks = _innermost(cmd, -1)[1].split()
    return os.path.basename(toks[0]) if toks else ""


def _is_probe_answer(args_raw: str, exit_code) -> bool:
    """True when a shell call's nonzero exit is an answer rather than a failed attempt."""
    if exit_code != 1:
        return False
    args = _safe_args(args_raw)
    cmd = str(args.get("command") or args.get("cmd") or "")
    return _exit_status_producer(cmd) in _PROBE_PROGRAMS


def _quoted_body(s: str):
    """The single quoted argument `s` consists of, or None when it is not exactly one. A wrapper
    body followed by more commands (`sh -c "A"; B`) is NOT one argument: peeling it anyway left the
    opening quote behind and the fingerprint came out empty. Such a command must be split into its
    top-level list first, which is what `_innermost` alternates between."""
    s = s.strip()
    if s[:1] not in ("'", '"'):
        return s                          # an unquoted body, e.g. `sh -c ls`
    q, i = s[0], 1
    while i < len(s):
        if s[i] == "\\" and q == '"':      # inside '...' a backslash is a literal character
            i += 2
            continue
        if s[i] == q:
            return s[1:i] if i == len(s) - 1 else None
        i += 1
    return None                           # opens a quote it never closes


def _peel_wrappers(cmd: str) -> tuple[str, str]:
    """Peel transport/elevation prefixes off a shell command → (ssh host, the command being run).

    `ssh <host> '<command>'` puts the real action inside the quotes, and the fingerprint strips
    quoted bodies — so every command ever run on a host collapsed into one bucket and a run that
    was working got halted as stuck (observed 2026-09-19, 'shell:ssh beta.acme.example'). The
    host is kept: the same command failing on two machines is two problems, not one repeated."""
    host = ""
    for _ in range(6):                       # bounded: ssh → sudo → docker exec → sudo → …
        cmd = _CD_RE.sub("", cmd.strip()).strip()
        m = _SSH_RE.match(cmd)
        if m:
            body = _quoted_body(cmd[m.end():])
            if body is None:
                break
            host = host or m.group("host")
            cmd = body
            continue
        m = _SHELL_C_RE.match(cmd)
        if m:
            body = _quoted_body(cmd[m.end():])
            if body is None:
                break
            cmd = body
            continue
        for rx in (_SUDO_RE, _EXEC_RE):
            m = rx.match(cmd)
            if m:
                cmd = cmd[m.end():]
                break
        else:
            break
    return host, cmd


def coarse_fingerprint(tool_name: str, args_raw: str) -> str:
    """A coarse bucket for repeated-failure detection: semantically-similar calls collapse to one
    fingerprint (unlike the exact-signature guard). shell → ssh host + program + first 2 tokens,
    after peeling `cd … &&` and the transport/elevation wrappers and stripping quoted bodies;
    files → action:path; else the tool name."""
    try:
        args = json.loads(args_raw or "{}")
    except Exception:
        args = {}
    if tool_name in ("shell", "command", "bash"):
        host, cmd = _innermost(str(args.get("command") or args.get("cmd") or ""), 0)
        # `\"` inside a double-quoted argument ended the match early, spilling the rest of the
        # argument into the fingerprint — two retries of one command then read as two actions.
        cmd = _re.sub(r"""(['"])(?:\\.|(?!\1).)*\1""", "", cmd, flags=_re.S)  # drop quoted bodies
        cmd = _re.split(r"[|;>]|&&", cmd, maxsplit=1)[0]          # the first action of a pipeline
        toks = [t for t in cmd.split() if t][:3]
        return "shell:" + (host + " " if host else "") + " ".join(toks)
    if tool_name == "files":
        return f"files:{args.get('action','')}:{args.get('path','')}"
    if tool_name == "image":
        # One bucket per image, not one for every image a run makes: three different textures that
        # each failed once are not one action repeated three times (the third time this lesson —
        # the stuck counter must name the ACTION — would otherwise have been relearned).
        return f"image:{args.get('action', '')}:{args.get('path', '')}"
    if tool_name == "video":
        return f"video:{args.get('path', '')}"     # one bucket per clip, as per image
    if tool_name == "browser":
        # Its own bucket per action — and per key for press. Returned bare, a failed click, a
        # refused navigate and a mistyped key were one action repeated three times, and a sub-agent
        # testing a menu (clicks, keys, drags, each allowed to fail once while it learns the page)
        # reached the stop threshold on a run that was getting somewhere.
        action = str(args.get("action") or "")
        if action == "press":
            return f"browser:press:{str(args.get('key') or args.get('text') or '').lower()}"
        return f"browser:{action}"
    if tool_name == "mcp_call":
        # Every MCP tool a run uses arrives through this ONE tool name, so returning it bare put
        # reads, writes, and every server into a single failure bucket. Seven failures across seven
        # DIFFERENT Fennara tools then read as one action repeated seven times, and a run making
        # real progress was halted as stuck — observed 2026-09-05, fingerprint 'mcp_call'. A PINNED
        # MCP tool is already distinct (it is registered as "<server>__<tool>"); only the gateway
        # has to be asked which call it was.
        return f"mcp:{args.get('server','')}:{args.get('tool','')}"
    return tool_name


def _mcp_tool_called(tool_name: str, args_raw: str) -> str:
    """The MCP tool this call actually invokes, or "". Two shapes reach the loop: the gateway
    (`mcp_call`, naming its target in the arguments) and a pinned tool (registered as
    `<server>__<tool>`)."""
    if tool_name == "mcp_call":
        try:
            return str((json.loads(args_raw or "{}") or {}).get("tool") or "")
        except Exception:
            return ""
    return tool_name.rsplit("__", 1)[-1] if "__" in tool_name else ""


def _mcp_writes_to_project(tool_name: str, args_raw: str) -> bool:
    """True when this call changes the project through an MCP server Glyph provisions.
    `provision.writes_to_project` holds the list and the reasoning about what it cannot answer."""
    from glyph.plugins.godot.provision import writes_to_project
    return writes_to_project(_mcp_tool_called(tool_name, args_raw))


# --- verify-before-done gate -------------------------------------------------
# Source-file extensions that count as a "code change" for the gate.
CODE_EXTS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".vue", ".go", ".rs", ".java", ".kt",
    ".c", ".h", ".cpp", ".hpp", ".cc", ".cs", ".rb", ".php", ".swift", ".scala",
    ".sh", ".bash", ".sql", ".r", ".m", ".mm",
}

# Pure docs — editing these alone does NOT count as a change that needs verification.
# Everything else (code, configs: .json/.yml/.mjs/.env/Dockerfile, …) does.
DOC_EXTS = {".md", ".markdown", ".rst", ".txt"}

#: How many times a document's open findings go back to the model to be fixed or rebutted before
#: what is still contradicted goes to the person (claims.py; the claim-ledger design, 2026-10-17).
DOC_ROUND_CAP = 2

#: Canonical fallback messages, exported so the engine's error detection matches by CONSTANT and
#: can never drift from the emit sites. A run whose final message is one of these produced no real
#: report — treating them as ordinary results once let an empty-output leaf be marked done.
NO_RESPONSE_MSG = ("The model did not give a response (it may have run out of space while "
                   "thinking). Try again, rephrase the task, or choose a different model.")
EMPTY_DONE_MSG = "Done — see the actions above."
#: How a run that was stopped ends.
STOPPED_MSG = "⏹ Stopped by user."
#: The head of the visible ending of a run that kept repeating itself (its tail says how).
STUCK_REPEATING_HEAD = "I got stuck — I kept repeating myself without making progress. "
#: The visible ending of a run that repeated one non-idempotent action.
STUCK_LOOP_MSG = ("I was stuck in a loop with the same action and stopped. Try rephrasing the task, "
                  "or choose a different model for this category.")
#: Every visible "stuck" ending starts with one of these.
STUCK_PREFIXES = (STUCK_REPEATING_HEAD, STUCK_LOOP_MSG)
#: A sub-agent whose model call failed outright (server down, connection refused) ends with this and
#: nothing else — it was once judged like a report, so a guessed file path marked the leaf done
#: while no model had run.
MODEL_FAILED_PREFIX = "The model could not respond:"
#: The same failure when it is known to be the CONNECTION: the request never reached a server. Said
#: with the address and the reason, because "Connection error." names neither, and the address is
#: the one thing the person can check (a benchmark's server could not resolve llm-server.local, 2026-10-02).
MODEL_UNREACHABLE_PREFIX = "Could not reach the model server"
ERROR_RESULT_MARKERS: tuple[str, ...] = (NO_RESPONSE_MSG, EMPTY_DONE_MSG, MODEL_FAILED_PREFIX,
                                         MODEL_UNREACHABLE_PREFIX)


def _server_address(llm) -> str:
    """Where this client sends its requests, or "" when it does not say (a test double)."""
    for where in (getattr(getattr(llm, "server", None), "base_url", None),
                  getattr(llm, "_base_url", None), getattr(llm, "base_url", None)):
        if isinstance(where, str) and where:
            return where
    return ""


def _chain(exc: BaseException) -> list[BaseException]:
    """The exception and everything it was raised from, outermost first, each once."""
    out: list[BaseException] = []
    cur: BaseException | None = exc
    while cur is not None and all(cur is not e for e in out):
        out.append(cur)
        cur = cur.__cause__ or cur.__context__
    return out


def _connection_reason(exc: BaseException) -> str:
    """The innermost cause's own words. The SDK wraps the transport's error ("[Errno 8] nodename
    nor servname provided") in one that only says "Connection error." — the reason is underneath."""
    said = [str(e).strip() for e in _chain(exc) if str(e).strip()]
    return said[-1] if said else type(exc).__name__


def _own_words(exc: BaseException) -> str:
    """What `exc` says, or what its causes say when it says nothing, or its type when none of them
    do. httpx's timeouts and a bare TimeoutError have an empty `str()`, and a sub-agent ended "The
    model could not respond: " with nothing after the colon (delegation 61391b81, 2026-10-11)."""
    return str(exc).strip() or _connection_reason(exc)


def model_failure_message(exc: BaseException, llm) -> str:
    """What the run says when its model call raised. A request that never got a connection is said
    as exactly that, with the address and the reason; a connection that broke after it was made is
    said as that; anything else keeps the old wording. Only what was observed: "could not reach" is
    claimed only when the transport says it could not connect, and an address only when the client
    knows one."""
    import socket
    timeouts: tuple = (TimeoutError,)
    try:
        import httpx
        connect_errors: tuple = (httpx.ConnectError, ConnectionRefusedError, socket.gaierror)
        timeouts += (httpx.TimeoutException,)
    except Exception:                                   # noqa: BLE001 — no httpx: the OS errors only
        connect_errors = (ConnectionRefusedError, socket.gaierror)
    try:
        import openai
        connection_failed = isinstance(exc, openai.APIConnectionError)
        timeouts += (openai.APITimeoutError,)
    except Exception:                                   # noqa: BLE001
        connection_failed = False
    chain = _chain(exc)
    if any(isinstance(e, timeouts) for e in chain):
        # Checked FIRST: the SDK's APITimeoutError subclasses APIConnectionError, and a slow model
        # said as a failed connection sends the person to check the network instead of the model.
        return f"{MODEL_FAILED_PREFIX} {_own_words(exc)}"
    where = _server_address(llm)
    at = f" at {where}" if where else ""
    if any(isinstance(e, connect_errors) for e in chain):
        return f"{MODEL_UNREACHABLE_PREFIX}{at}: {_connection_reason(exc)}"
    if connection_failed:
        return (f"{MODEL_FAILED_PREFIX} the connection to the model server{at} failed: "
                f"{_connection_reason(exc)}")
    return f"{MODEL_FAILED_PREFIX} {_own_words(exc)}"


# RECALL_NOTE now lives with the other behaviours' words (behaviours.py) and is re-exported above.

# A shell command that MUTATES the project (deletes/moves/creates files, installs deps,
# rewrites in place) — so removing files via `rm` or editing configs counts as a change
# the verification gate must check, not just `files write` on a source file.
_MUTATES_RE = re.compile(
    r"\b(rm|rmdir|mv|cp|mkdir|touch|tee|truncate|ln)\b"
    r"|\bsed\s+-i|\bperl\s+-i"
    r"|\b(npm|pnpm|yarn)\s+(install|add|remove|uninstall|i)\b"
    # `git stash show` / `git stash list` only READ the stash — counted, they sent a read-only run
    # to the verifier, whose round demoted the run's full report to a `thought`.
    r"|\bgit\s+(rm|mv|apply|checkout|reset|clean|restore|stash(?!\s+(?:show|list)\b))\b",
    re.IGNORECASE,
)


def _is_code_file(path: str) -> bool:
    return os.path.splitext(path or "")[1].lower() in CODE_EXTS


def _is_doc_file(path: str) -> bool:
    return os.path.splitext(path or "")[1].lower() in DOC_EXTS


def _mutates_files(cmd: str) -> bool:
    return bool(_MUTATES_RE.search(cmd or ""))


_ECHO_ARGS_RE = re.compile(r"(^|[|&;(\n])(\s*)(echo|printf)\b[^|&;\n>]*")


def _masked_command(cmd: str) -> str:
    from glyph.tools.shell import _strip_heredocs, _strip_quotes
    return _strip_quotes(_strip_heredocs(cmd or ""))


def _command_shape(cmd: str) -> str:
    """A command with what it SAYS removed (quoted text, heredoc bodies, echo's words): a note appended
    through `tee` with new words each time is still the same command."""
    masked = _ECHO_ARGS_RE.sub(lambda m: m.group(1) + m.group(2) + m.group(3), _masked_command(cmd))
    return " ".join(masked.split())


def _names_code_file(cmd: str) -> bool:
    """Does the command name a code file outside its quoted text (`sed -i '…' app.js`)?"""
    return any(_is_code_file(tok) for tok in re.split(r"[\s|&;<>()]+", _masked_command(cmd)))


def _safe_args(raw: str) -> dict:
    try:
        obj = json.loads(raw or "{}")
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        return {}


# Stateful browser actions whose result legitimately differs each call: scroll advances
# the viewport and screenshot re-captures the (possibly changed) page. The repeat-guard's
# premise ("same call → same result → pointless") is false for these, so it must never skip
# them. The browser tool signals when scrolling can't go further (at_edge) instead.
# Input is the same: pressing Escape twice opens a menu and closes it again, a second drag pans
# further, and `wait` then `console` twice is how a test sees what changed. Skipped as repeats, the
# second Escape would be refused and the test would conclude the menu cannot be closed.
_REPEATABLE_BROWSER_ACTIONS = {"scroll", "screenshot", "press", "drag", "wheel", "resize", "wait",
                               "console", "hover", "images", "tabs", "dialog", "reload"}
#: Browser actions that change the page a person is looking at. A successful one advances the PAGE —
#: its own counter, not `world_version`, which is the workspace's. Borrowing the workspace's made every
#: successful key press decay every other tool's repeat and failure counts, so a failing `npm test`
#: interleaved with presses of Escape ran twenty times with nothing to stop it.
_BROWSER_INPUT_ACTIONS = {"click", "type", "press", "drag", "wheel", "resize", "hover", "back",
                          "forward", "reload", "new_tab", "switch_tab", "close_tab", "upload"}
#: The same input, with the same arguments, this many times in one run is no longer a person using the
#: page. A held key has hold_ms; a long pan is one drag with a longer distance.
_SAME_INPUT_MAX = 40
#: Browser actions that load a different document. What was read, found, listed or saved before them
#: was of another page, so those calls start counting again; the action itself is still a repeat.
_BROWSER_NEW_DOCUMENT_ACTIONS = {"navigate", "sign_in"}
#: Different phrases missing on one unchanged page before find is refused there (refused, never halted:
#: an absence checklist is a legitimate use, and a miss is an answer, not a failed attempt).
_FIND_MISSES_PER_PAGE = 12

# Idempotent read-only tools: a repeated call returns the same data, so instead of skipping
# it with an error (or aborting the whole task), the guard serves the prior result from cache
# with a short note that it is a repeat. Bounded by max_steps, so no hard abort is needed for these.
_CACHEABLE_ON_REPEAT = {"search", "code_search"}
_CACHEABLE_FILES_ACTIONS = {"list", "read"}


def _is_repeatable(tc: ToolCall) -> bool:
    if tc.name != "browser":
        return False
    a = _safe_args(tc.arguments)
    if a.get("action") in _REPEATABLE_BROWSER_ACTIONS:
        return True
    # a click at a point on a canvas: the same spot twice is two presses of the same on-screen button
    return a.get("action") == "click" and a.get("element_index") is None and a.get("x") is not None


def _is_cacheable_read(tc: ToolCall) -> bool:
    """A repeated idempotent read (search, or files list/read) returns the same data — serve it
    from cache with a nudge instead of skipping or aborting; max_steps still bounds the run."""
    if tc.name in _CACHEABLE_ON_REPEAT:
        return True
    if tc.name == "files":
        return _safe_args(tc.arguments).get("action") in _CACHEABLE_FILES_ACTIONS
    return False


#: The XML tool-call dialect Qwen/Hermes-family models emit as plain text when native tool-calling
#: doesn't engage: <function=NAME><parameter=KEY>value</parameter>…</function> (usually, but not
#: always, wrapped in <tool_call>…</tool_call>).
_XML_FN_RE = re.compile(r"<function\s*=\s*([A-Za-z0-9_.-]+)\s*>(.*?)(?:</function>|(?=<function\s*=)|\Z)",
                        re.DOTALL)
_XML_PARAM_RE = re.compile(r"<parameter\s*=\s*([A-Za-z0-9_.-]+)\s*>(.*?)(?:</parameter>|(?=<parameter\s*=)|\Z)",
                           re.DOTALL)
#: Tag-per-tool XML dialect (Cline/Roo/Anthropic style) local models occasionally slip into when
#: native tool-calling doesn't engage, e.g. `<use_files><action>list</action><path>.</path></use_files>`
#: (observed live on Qwen4-35B-A3B, session 68d8c1a3). Requires a matching closing tag so truncated
#: output never promotes partial garbage, and requires the body to consist solely of `<key>val</key>`
#: child tags so ordinary HTML/prose is never mistaken for a call.
_XML_TAG_CALL_RE = re.compile(r"<([A-Za-z_][A-Za-z0-9_.-]*)\s*>(.*?)</\1\s*>", re.DOTALL)
_XML_TAG_PARAM_RE = re.compile(r"<([A-Za-z_][A-Za-z0-9_.-]*)\s*>(.*?)</\1\s*>", re.DOTALL)
#: Raw tool-call syntax appearing INSIDE an argument value — a sure sign the emission was malformed.
_CALL_SYNTAX = re.compile(r"<\s*/?\s*(?:function|parameter|tool_call)\b", re.IGNORECASE)


def _new_call(name: str, args) -> ToolCall:
    # Unique id per promoted call so the recall store + <tool_response id=…> handle don't
    # collide (text-paradigm models emit every call this way).
    if not isinstance(args, str):
        args = json.dumps(args, ensure_ascii=False)
    return ToolCall(id=f"text_{uuid.uuid4().hex[:8]}", name=name, arguments=args)


def extract_text_tool_calls(content: str, registry: ToolRegistry) -> list[ToolCall]:
    """Promote tool calls the model wrote as TEXT into real ToolCalls. Models that don't engage native
    tool-calling emit them in one of two dialects, and BOTH must be understood — an unrecognised call
    is silently treated as the final answer, which ends the run after one turn having done nothing.

    Dialects: a JSON blob (possibly fenced), and the Qwen/Hermes XML form
    `<function=NAME><parameter=KEY>value</parameter></function>`. The loop already writes the XML form
    back out when it echoes a promoted call, so failing to read it in was a one-sided conversation.

    Returns EVERY call found, in order — these models routinely emit several in one turn, and dropping
    all but the first silently loses work."""
    if not content:
        return []

    # --- the XML dialect ---------------------------------------------------------------------
    # A truncated emission — more <parameter= openers than </parameter> closers — means the model was
    # cut off mid-call. The regexes will still yield SOMETHING (they close at the next opener), but that
    # something is a fragment: this is how `clarify` came to ask the user "<parameter=query>", a prompt
    # nobody could answer, blocking the run forever. Promote nothing and let the turn stand as text.
    if content.count("<parameter=") > content.count("</parameter>"):
        return []
    out: list[ToolCall] = []
    for m in _XML_FN_RE.finditer(content):
        name = m.group(1)
        if registry.get(name) is None:
            continue
        args = {k: v.strip() for k, v in _XML_PARAM_RE.findall(m.group(2))}
        # An argument that still holds raw call syntax means the emission was malformed or nested and
        # we mis-parsed it. Running it anyway is how `clarify` came to ask the user "<parameter=query>"
        # — a real prompt built from a fragment. Better to promote nothing and let the turn stand as
        # text than to execute a call whose intent we cannot actually read.
        if any(_CALL_SYNTAX.search(v) for v in args.values()):
            continue
        out.append(_new_call(name, args))
    if out:
        return out

    # --- the tag-per-tool XML dialect (<use_files><action>list</action>…</use_files>) --------
    for m in _XML_TAG_CALL_RE.finditer(content):
        raw_tag, body = m.group(1), m.group(2)
        if registry.get(raw_tag) is not None:
            name = raw_tag
            prefixed = False
        elif raw_tag.startswith("use_") and registry.get(raw_tag[4:]) is not None:
            name = raw_tag[4:]
            prefixed = True
        else:
            continue
        args: dict[str, str] = {}
        pos = 0
        valid = True
        for pm in _XML_TAG_PARAM_RE.finditer(body):
            if body[pos:pm.start()].strip():
                valid = False
                break
            args[pm.group(1)] = pm.group(2).strip()
            pos = pm.end()
        if not valid or body[pos:].strip():
            continue
        if not args and not prefixed:
            continue
        if any(_CALL_SYNTAX.search(v) for v in args.values()):
            continue
        out.append(_new_call(name, args))
    if out:
        return out

    # --- the JSON dialect --------------------------------------------------------------------
    candidates: list[str] = [
        m.group(1) for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", content, re.DOTALL)
    ]
    candidates += [m.group(1) for m in
                   re.finditer(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", content, re.DOTALL)]
    if not candidates:
        start, end = content.find("{"), content.rfind("}")
        if start != -1 and end > start:
            candidates.append(content[start : end + 1])

    for raw in candidates:
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        name = obj.get("tool") or obj.get("name")
        if not name or registry.get(name) is None:
            continue
        out.append(_new_call(name, obj.get("arguments", obj.get("args", obj.get("parameters", {})))))
    return out


def _unwrap_final(content: str) -> str:
    """In strict tool-grammar mode a final answer arrives wrapped as ``{"final": "…"}``.
    Surface the inner text so the user never sees the JSON envelope. Only the exact
    envelope is unwrapped; any other content passes through untouched."""
    s = (content or "").strip()
    if not (s.startswith("{") and s.endswith("}") and '"final"' in s):
        return content
    try:
        obj = json.loads(s)
    except (json.JSONDecodeError, ValueError):
        return content
    if isinstance(obj, dict) and set(obj) == {"final"} and isinstance(obj["final"], str):
        return obj["final"]
    return content


def _assistant_message(content: str, tool_calls: list[ToolCall], reasoning: str = "") -> dict:
    msg: dict = {
        "role": "assistant",
        "content": content or "",
        "tool_calls": [
            {"id": tc.id, "type": "function",
             "function": {"name": tc.name, "arguments": tc.arguments}}
            for tc in tool_calls
        ],
    }
    # Preserve interleaved thinking across tool calls within the same user turn (DeepSeek / GLM-5 /
    # Qwen Thinking Mode spec). Stripping reasoning_content between tool steps forces reasoning
    # models to re-derive the entire problem from scratch on every tool call; carried.py clears it
    # once the user turn finishes so prior turns stay lean.
    if reasoning:
        msg["reasoning_content"] = reasoning
    return msg


def _first_turn_content(task: str, attachments: dict | None, refer_files: bool = False):
    """Build the first user turn, folding in any dropped attachments.

    Document text is inlined under a per-file header (works with any model); images
    become `image_url` parts so a vision model sees them directly. With no image
    attachments the content stays a plain string (unchanged behaviour). The existing
    `_strip_images` fallback covers non-vision models / context overflow.

    `refer_files`: an image or video tool that takes an attached file by reference is in this
    run; only then is each image's `attachment:` reference named."""
    if not attachments:
        return task
    text = task
    for att in attachments.get("texts", []):
        text += f"\n\n--- Attached: {att['name']} ---\n{att['text']}"
    images = attachments.get("images", [])
    if not images:
        return text
    for img in images if refer_files else ():
        # Seen is not reachable: a tool given an image (image edit or video's `image`) needs a name.
        if img.get("ref"):
            text += f"\n\n--- Attached image: {img['name']}, as {img['ref']} ---"
    content = [{"type": "text", "text": text}]
    for img in images:
        content.append({"type": "image_url", "image_url": {"url": img["data_url"]}})
    return content


def _is_image_message(m: dict) -> bool:
    c = m.get("content")
    return isinstance(c, list) and any(p.get("type") == "image_url" for p in c)


def _strip_images(messages: list[dict]) -> None:
    """Replace any image messages with their text only (in place). Used to recover
    when the server can't handle an image prompt (e.g. context-overflow with images)."""
    for i, m in enumerate(messages):
        if _is_image_message(m):
            texts = [p.get("text", "") for p in m["content"] if p.get("type") == "text"]
            messages[i] = {**m, "content": " ".join(t for t in texts if t) or "[screenshot omitted]"}


_IMAGE_FALLBACK_TOKENS = 256   # an image whose size we cannot read still is not free


def _b64_slice(b64: str, start: int, n: int) -> bytes:
    """Bytes [start, start+n) of a base64 payload, decoding only the groups that cover them."""
    g0 = start // 3 * 4
    g1 = -(-(start + n) // 3) * 4
    chunk = b64[g0:g1]
    raw = base64.b64decode(chunk + "=" * (-len(chunk) % 4), validate=False)
    off = start - g0 // 4 * 3
    return raw[off:off + n]


_JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def _image_dims(url: str) -> tuple[int, int] | None:
    """(width, height) from the image's own header — PNG, JPEG, WebP or GIF, told apart by their magic
    bytes (a tool's image is labelled image/png whatever it really is). None when unreadable."""
    i = url.find("base64,")
    if i < 0:
        return None
    b64 = url[i + 7:]
    try:
        head = _b64_slice(b64, 0, 30)
        if head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
            return struct.unpack(">II", head[16:24])
        if head[:6] in (b"GIF87a", b"GIF89a"):
            return struct.unpack("<HH", head[6:10])
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            tag = head[12:16]
            if tag == b"VP8 " and head[23:26] == b"\x9d\x01\x2a":
                w, h = struct.unpack("<HH", head[26:30])
                return w & 0x3FFF, h & 0x3FFF
            if tag == b"VP8L" and head[20] == 0x2F:
                bits = int.from_bytes(head[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if tag == b"VP8X":
                return 1 + int.from_bytes(head[24:27], "little"), 1 + int.from_bytes(head[27:30], "little")
            return None
        if head[:2] == b"\xff\xd8":
            data = _b64_slice(b64, 0, 65536)      # the frame header follows EXIF/ICC, rarely far
            j = 2
            while j + 9 < len(data):
                if data[j] != 0xFF:
                    return None
                marker = data[j + 1]
                if marker == 0xFF:                  # fill byte
                    j += 1
                    continue
                if marker in _JPEG_SOF:
                    h, w = struct.unpack(">HH", data[j + 5:j + 9])
                    return w, h
                if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
                    j += 2
                    continue
                j += 2 + struct.unpack(">H", data[j + 2:j + 4])[0]
    except Exception:
        return None
    return None


def _image_tokens(url: str) -> int:
    """What a vision model will charge for this image, from the image's own header.

    Not the length of the base64 (that tracks compression, not pixels) and not a flat rate: measured
    against the local server, Qwen3-VL charges ~1 token per 1024 pixels — 768x432 -> 338, 1152x648
    -> 722, 1280x720 -> 882, 1920x1080 -> 2042. The frames Glyph sends are mostly 1280x720, so the
    flat 256 undercounted them by 3.4x. That matters beyond the bar: the calibration factor is
    learned as prompt_tokens / estimate. Only PNG was read before, so a JPEG or WebP frame still
    counted as a flat 256.
    """
    dims = _image_dims(url)
    if not dims:
        return _IMAGE_FALLBACK_TOKENS
    w, h = dims
    if not (0 < w <= 16384 and 0 < h <= 16384):
        return _IMAGE_FALLBACK_TOKENS
    return max(_IMAGE_FALLBACK_TOKENS, w * h // 1024)


def _estimate_tokens(messages: list[dict]) -> int:
    """Rough token estimate (~4 chars/token) for the context-usage bar."""
    total = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            # vision message: count the text parts by length, the image by its pixels
            for part in content:
                if part.get("type") == "text":
                    total += len(part.get("text") or "")
                elif part.get("type") == "image_url":
                    # charged as chars, since the whole total is divided by 4 below
                    total += 4 * _image_tokens((part.get("image_url") or {}).get("url") or "")
        else:
            total += len(str(content or ""))
        if m.get("reasoning_content"):
            total += len(str(m.get("reasoning_content") or ""))
        for tc in m.get("tool_calls") or []:
            total += len(str(tc.get("function", {}).get("arguments", "")))
    return total // 4


# Per-model calibration of the rough char/4 estimate against the server's EXACT prompt_tokens.
# Learned each call from ground truth (see run_agent), clamped so one odd reading — or a server
# that doesn't count the system prompt — can't wreck the compaction gate.
# Populated at startup via load_ctx_calib(); written through to DB on every update.
_CTX_CALIB: dict[str, float] = {}


# The band a real char/4 ratio lives in, measured against this server on actual content: repetitive
# text 0.31, prose 0.77-0.96, tool schemas 1.07, dense JSON 1.79. Anything outside it is not a
# tokenisation rate, it is a bad reading. The screenshot readings 5-11x the estimate (a "253k" prompt
# with no matching prefill time) were not the server's at all: streams never asked for usage, so
# `prompt_tokens` was Glyph's own `len(str(content)) // 4` fallback — the base64 of the image.
# Learning from one of those wrote 4.0, and the next turn's estimate — raw x 4 — crossed the split
# ratio at a real occupancy near 13% of the window. 17.3 hours of generation were discarded that way
# in a single six-day run, more than was kept.
CALIB_LO, CALIB_HI = 0.25, 3.0
CALIB_MIN, CALIB_MAX = 0.5, 4.0   # the OLD clamps; the exact values are the fingerprint of the
                                  # writer that produced them, so they are still refused on load


def learn_calibration(prompt_toks: int, raw: int) -> float | None:
    """The factor to store for this turn, or None to keep what the model already had.

    Returning None rather than a clamped value is the whole point: `_clamp` turned an impossible
    reading into a plausible-looking one and wrote it, so 66% of 3,537 measured calls carried a
    factor sitting exactly on a bound. A meter that only ever reads 2x-under or 4x-over is not
    calibrated, it is broken — and it was steering the gate that decides when a task gets cut off."""
    if raw <= 0 or prompt_toks <= 0:
        return None
    ratio = prompt_toks / raw
    return ratio if CALIB_LO <= ratio <= CALIB_HI else None


def load_ctx_calib(persisted: dict[str, float]) -> None:
    """Bulk-load persisted calibration factors into the in-process dict (called at startup).

    A factor sitting on EITHER clamp is discarded rather than loaded. Both are readings taken from
    one extreme turn, not properties of the model: 4.0 is the fingerprint of the retry-summing bug
    (see `_merged_usage` in llm.py), and 0.5 is what repetitive content genuinely measures — 20,000
    identical characters report a 0.51 ratio on the local server, so one such turn teaches 0.5 and
    the next dense turn is then sized at half its true cost. The low end is the dangerous one: it
    HALVES the estimate, so compaction fires at twice the size it was meant to. Dropping either
    costs a single call — the next answer re-learns the factor from the server's own prompt_tokens.
    """
    _CTX_CALIB.update({m: f for m, f in persisted.items()
                       if CALIB_LO <= f <= CALIB_HI and f not in (CALIB_MIN, CALIB_MAX)})


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


#: Providers phrase context rejections differently, but all of them name the real window. Matching it
#: turns a dead-end error into a calibration signal.
_WINDOW_RE = re.compile(
    r"(?:exceeds|exceed|larger than|greater than|beyond)\D{0,40}?(\d[\d,_ ]{2,})\s*[- ]?token|"
    r"context (?:window|length)\D{0,20}?(\d[\d,_ ]{2,})|"
    # vengine (llama.cpp-style): "prompt 32778 tokens exceeds 32768" — the window, bare, at the end.
    # Unread, a verifier's overflow was never learned and the note could not name the window.
    r"\d+\s*tokens?\s+exceeds?\s+(\d[\d,_]{2,})\b(?!\s*[- ]?token)",
    re.IGNORECASE)


def _window_from_error(text: str) -> int | None:
    """The true context window named in a provider's overflow error, if it named one."""
    m = _WINDOW_RE.search(text or "")
    if not m:
        return None
    raw = (m.group(1) or m.group(2) or m.group(3) or "").replace(",", "").replace("_", "").replace(" ", "")
    try:
        n = int(raw)
    except ValueError:
        return None
    return n if 512 <= n <= 10_000_000 else None


_MEMORY_ERROR = re.compile(r"out of memory|memory limit|memory pressure|insufficient memory|\boom\b|"
                           r"prefill_memory|metal[^.]*(?:alloc|memory)", re.IGNORECASE)
_CONTEXT_ERROR = re.compile(r"context (?:length|window|size)|maximum context|too many tokens|"
                            r"prompt is too long|tokens? exceeds?", re.IGNORECASE)
_VISION_ERROR = re.compile(r"\bimages?\b|vision|multi-?modal|image_url", re.IGNORECASE)


#: Asking to be allowed to do the thing that was asked for. Danish and English, because the person
#: writes Danish and the model answers in kind. Matched against the reply's LAST QUESTION only (see
#: `_asks_to_proceed`) so a rhetorical question in a long report isn't read as handing the work back.
_PERMISSION_TO_PROCEED = re.compile(
    r"\b(?:"
    r"skal jeg|skal vi|skal du at jeg"
    r"|ønsker du,?\s+(?:om\s+|at\s+)?(?:jeg|at jeg)"
    r"|vil du have,?\s+(?:at\s+jeg|mig til at|jeg)"
    r"|vil du,?\s+(?:at\s+)?jeg"
    r"|skal det være mig der|må jeg|kan jeg få lov"
    r"|er det ok(?:ay)?,? (?:at|hvis) jeg|er du ok med at jeg|siger du god for"
    r"|shall i|shall we|should i"
    r"|would you like me to|(?:do |would )?you want me to|want me to"
    r"|may i|can i go ahead|is it ok(?:ay)? if i"
    r")\b", re.IGNORECASE)

#: The same question, but about work nobody has asked for yet — an open door held after a finished
#: job ("Vil du have mig til at kigge på noget andet?"). Answering that is the person's to do; being
#: pushed to invent the next job would be worse than the stopping this guard exists to prevent.
#: No trailing \b: it would have to match after "?", where there is no word character, so every
#: alternative ending in one could never fire at all.
_SOMETHING_ELSE = re.compile(
    r"\b(?:noget andet|andet end|andre ting|noget mere|nogen andre|mere\b"
    r"|anything else|something else|anything further|anything more|other things|else\b)",
    re.IGNORECASE)

#: Inline code and addresses carry '?' (a query string, a shell glob) without asking anything.
#: Fences first — a single-backtick span would otherwise eat the opening ``` of a block and leave
#: its contents in the prose.
_NOT_PROSE = re.compile(r"```.*?```|`[^`]*`|https?://\S+", re.DOTALL)
#: Emphasis and quoting sit between a question mark and the end of the line ("…nu?**", "…nu?»"),
#: which is exactly where the sentence split and the endswith test both have to look through it.
_DECORATION = "*_`#>\"'”“’»«)]} \t"   # Danish closes with «, so both guillemets belong here
#: Where one sentence ends and the next begins, for prose that also uses newlines and bullets. The
#: terminator may be followed by decoration before the whitespace, and a few abbreviations end in a
#: full stop without ending a sentence.
_SENTENCE_END = re.compile(r"(?<=[.!?？])[*_`\"'”“’»«)\]}]*\s+|\n+")
_ABBREVIATION = re.compile(r"\b(?:f\.eks|bl\.a|dvs|ca|jf|osv|mm|pga|iflg|e\.g|i\.e|vs|etc|no|fig)\.$",
                           re.IGNORECASE)
#: How much may follow the question and still leave it as what the reply is asking. The real case it
#: has to admit: "**Ønsker du, at jeg anvender de to ændringer og verificerer dem nu?** Det er hele
#: fixet — resten af milepæl 5 … er på plads og grøn." — the question, then one closing line.
_AFTER_QUESTION_CHARS = 240


def _sentences(prose: str) -> list[str]:
    """Split into sentences, re-joining the ones an abbreviation's full stop cut in half."""
    parts, out = _SENTENCE_END.split(prose), []
    for part in parts:
        if out and _ABBREVIATION.search(out[-1]):
            out[-1] = out[-1] + " " + part
        else:
            out.append(part)
    return out


def _last_question(content: str) -> str:
    """The reply's last question, when little enough follows it that it is still what the reply asks.

    It used to be "a '?' anywhere in the last 300 characters, and a permission phrase anywhere in
    those same 300" — two independent tests over one window, so a '?' from a URL plus a declarative
    "skal jeg" elsewhere was enough to fire. Requiring the question to be the very LAST sentence
    then missed 29% of the real ones, including the message this whole change is named after, which
    asks and then adds one closing line. So: the last question, plus a bound on what may follow it.
    """
    prose = _NOT_PROSE.sub(" ", content or "").rstrip()
    if not prose:
        return ""
    after = 0
    for part in reversed(_sentences(prose)):
        part = part.strip().rstrip(_DECORATION)
        if not part:
            continue
        if part.endswith(("?", "？")):
            return part
        after += len(part)
        if after > _AFTER_QUESTION_CHARS:
            return ""
    return ""


def _asks_to_proceed(content: str) -> bool:
    """The reply ENDS by asking permission to carry out work — "Skal jeg gå i gang?", "Ønsker du,
    at jeg anvender de to ændringer?", "Shall I go ahead?".

    Measured on a real session: the person wrote "bare bliv ved indtil du har løst opgaven" and the
    very next run ended with "Ønsker du, at jeg anvender de to ændringer og verificerer dem nu?" —
    permission to apply a change it had already fully diagnosed. Replying with text and no tool call
    ends the task, so a question like that parks the work until a human types.

    It must take a QUESTION, not an offer: "Sig til hvis du vil have mig til at kigge på noget
    andet" is a finished answer with an open door, and nothing should push against it. Nor may it
    take a question about a DIFFERENT job — "Vil du have mig til at kigge på noget andet?" is the
    person's to answer, and pushing there would make the model invent work nobody asked for.

    """
    last = _last_question(content)
    return bool(last) and bool(_PERMISSION_TO_PROCEED.search(last)) \
        and not _SOMETHING_ELSE.search(last)


def _person_said(text: str) -> str:
    """What the person typed while the run worked, as their next turn — word for word. Named so the
    one place a person's own words enter the loop mid-run is told apart from Glyph's nudges."""
    return text


class _AgainAfterProgress:
    """A guard that may fire again only once the run has done more work since it last fired — and
    never more than `cap` times, so a model that keeps producing the same non-answer still finishes.

    A plain once-per-run latch is no guard at all on a 63-turn run: it is spent in the first
    minutes, and the reply cut off mid-sentence hours later goes straight through. Progress is what
    earns a guard its next shot.
    """

    def __init__(self, cap: int = 3) -> None:
        self.cap = cap
        self.fired = 0
        self.at = -1          # the progress count when it last fired

    def ready(self, progress: int) -> bool:
        return self.fired < self.cap and progress > self.at

    def fire(self, progress: int) -> None:
        self.fired += 1
        self.at = progress


def screenshot_dropped_notice(error: str) -> str:
    """What to tell the person when a request carrying a screenshot failed and was retried without it.

    It used to say one thing for every failure — "the model's context is too small for vision.
    Increase the model's context length in LM Studio" — and throw the real error away. A run on
    oMLX with a 150k window showed exactly that while the server's own log said why: the Mac hit its
    memory limit (111 GB) prefilling a 108k-token prompt. Wrong cause, wrong server, wrong advice.
    So: the cause only when the error names one, and the error itself either way."""
    text = re.sub(r"\s+", " ", error or "").strip()
    shown = text if len(text) <= 300 else text[:300] + "…"
    window = _window_from_error(text)
    if window and not _MEMORY_ERROR.search(text):
        # The window is the cause and the image only what could be dropped: say it in that order, so
        # a verifier that outgrew its window does not read as having a screenshot problem.
        return (f"📈 The prompt did not fit the model's context window ({window:,} tokens), so the "
                f"screenshot was dropped and the step retried as text."
                + (f" The server said: {shown}" if shown else ""))
    if _MEMORY_ERROR.search(text):
        why = ("the model server ran out of memory on this prompt. Close other apps, or start the "
               "model with a smaller context length so Glyph compacts sooner")
    elif _CONTEXT_ERROR.search(text):
        why = "the prompt with the image did not fit the model's context window"
    elif _VISION_ERROR.search(text):
        why = ("the model or server could not take the image — if this model has no vision, choose one "
               "that does to use screenshots")
    else:
        why = "the model server refused the request"
    return (f"📷 Screenshot dropped and the step retried as text — {why}."
            + (f" The server said: {shown}" if shown else ""))


def context_calibration(model: str) -> float:
    """The learned char→token correction factor for this model (1.0 until we've seen a real
    usage report). Used by the run-loop AND engine._build_history so both gates agree."""
    return _CTX_CALIB.get(model, 1.0)


def _calibrated_used(messages: list[dict], schema_tokens: int, model: str, *,
                     msg_tokens: int | None = None) -> int:
    """The pre-call context estimate, corrected by the per-model calibration factor. Pass
    ``msg_tokens`` to reuse an estimate already computed this turn instead of walking the list again."""
    raw = (msg_tokens if msg_tokens is not None else _estimate_tokens(messages)) + schema_tokens
    return round(raw * context_calibration(model))


def result_budget_chars(limit: int) -> int:
    """How many characters ONE tool result may take in a window of `limit` tokens before
    `_cap_result_payload` cuts it. Named so a tool that sizes its own answer (release_gap) fits
    under the same number instead of copying it."""
    return max(2000, int(limit * 4 * 0.08)) if limit > 0 else 20000


def _cap_result_payload(payload: str, call_id: str, limit: int, summary: str = "") -> str:
    """Bound ONE tool result against the model's window.

    Trimming only the OLDEST results (see _compact_run_messages, which keeps the 8 most recent intact)
    cannot save a run where a single RECENT result is enormous: a 38k-character file read is ~10k
    tokens, and a couple of those plus the system prompt overflow a 38k window no matter what came
    before it. So cap each result as it arrives — the full text is already in `recall_store`, so
    nothing is lost and the model can fetch the rest with recall()."""
    budget = result_budget_chars(limit)
    if len(payload) <= budget:
        return payload
    # Head AND tail, not a prefix. A prefix is right for a file read and wrong for everything that
    # reports a judgement: a build, a test run, a scene validation all print their work and then the
    # line they are graded on — "3 failed", the compiler summary, the exit status — and
    # `payload[:budget]` kept the work and threw away the judgement.
    # The 4:1 split is deepseek-harness's measured default (headChars 4096 / tailChars 1024 in
    # packages/compaction/compaction-tool-result-pruner/src/config.ts), applied to whatever budget
    # this window allows rather than to a fixed byte count.
    tail_n = max(200, budget // 5)
    head_n = budget - tail_n
    head = payload[:head_n].rstrip()
    tail = payload[-tail_n:].lstrip()
    cut = len(payload) - head_n - tail_n
    return (f"{head}\n…[{cut:,} of {len(payload):,} characters cut from the middle"
            + (f" — {summary}" if summary else "")
            + f'. Full output saved: call recall("{call_id}").]\n{tail}')


def _compact_run_messages(messages: list[dict], limit: int, keep_recent: int = 8,
                          recall_store: dict | None = None, base: int = 0,
                          calib: float = 1.0, est: int | None = None,
                          engage_at: float = 0.75, depth: float = 0.05,
                          resolvable: set | None = None) -> bool:
    """Shrink the oldest large tool results — and the long arguments of old tool calls — IN PLACE
    when the running context nears the model's window, so the server never truncates the system
    prompt + task from the front (which makes the model 'forget' everything and restart from
    scratch). Recent results are kept full; the task and system message are never touched.

    When the result's id is known (native `tool_call_id`, or the `<tool_response id=…>` handle)
    and its full content is in `recall_store`, the trimmed message keeps a useful headline plus a
    `recall("id")` pointer — so the model can fetch the full detail back on demand. Otherwise it
    falls back to a generic cut. The full result stays in `recall_store` regardless of trimming.
    `depth`: how far below `engage_at` a firing trims. Every firing rewrites results early in the
    prompt, so a server that caches prompts reads everything after the first trimmed result
    again; a large-context model (the large tier) trims deep (0.35) so firings stay rare —
    at 0.05 a 448k window fires every ~22k tokens and rereads ~300k each time.
    `resolvable`: ids whose full result recall finds without this run's store — results carried in
    from earlier runs (agent/carried.py), which tool_events holds. They get a pointer too.
    Returns True if anything was trimmed."""
    _e = est if est is not None else _estimate_tokens(messages)
    if limit <= 0 or (_e + base) * calib < engage_at * limit:
        return False
    stop_at = max(0.05, engage_at - depth)   # trim to under where it started, never above it
    trimmed = False
    # Two passes. The first protects the most recent results, because the model is usually acting on
    # them. But protecting them ABSOLUTELY means a run whose recent results are individually huge can
    # never be rescued — so if we're still over budget after trimming the old ones, come back and trim
    # the tail too, all but the very last (which the model just asked for and is about to use).
    for end in (max(1, len(messages) - keep_recent), max(1, len(messages) - 1)):
        if _trim_range(messages, 1, end, limit, recall_store, base, calib, stop_at, resolvable):
            trimmed = True
        if (_estimate_tokens(messages) + base) * calib < stop_at * limit:
            break
    return trimmed


# ── Folding: the compaction that cannot run out ──────────────────────────────────────────────────
# Trimming leaves every turn in place, only shorter, so a run that keeps going still grows by a
# headline, a call and a thought per step. Session d4f8842f (2026-11-01, 1,009 calls) reached
# 445,692 of 524,288 tokens with nothing left to trim, overflowed, and its text-only retry came back
# as one sentence announcing the next edit — which the loop took as the final answer. A fold replaces
# everything between the task and the last few turns with a note the model writes itself, so the size
# of the prompt no longer depends on how long the run has been going.


#: Turns (assistant messages and what answered them) a fold keeps word for word.
FOLD_KEEP_TURNS = 6
#: A fallback digest never grows past this many characters.
_DIGEST_CHARS = 24_000


def _fold_bounds(messages: list[dict], keep_turns: int,
                 head: int | None = None) -> tuple[int, int] | None:
    """(head, tail): messages[:head] is the system prompt, any carried history and the task;
    messages[tail:] the last `keep_turns` turns. The tail starts at an assistant message, so every
    tool result it holds still follows the call it answers. `head` defaults to just after the first
    user message — the run passes its own, since a follow-up's task comes after its history. None
    when there is nothing between them to fold."""
    if head is None:
        head = next((i + 1 for i, m in enumerate(messages) if m.get("role") == "user"), None)
    if head is None:
        return None
    starts = [i for i in range(head, len(messages)) if messages[i].get("role") == "assistant"]
    if len(starts) <= keep_turns:
        return None
    tail = starts[-keep_turns] if keep_turns > 0 else len(messages)
    if tail - head < 2:
        return None
    return head, tail


def _fold_digest(middle: list[dict]) -> str:
    """What the folded turns did, without a model: each turn's words and calls, the newest kept
    when it does not all fit. Used when the model cannot write the note."""
    lines = []
    for m in middle:
        if m.get("role") != "assistant":
            continue
        said = (m.get("content") or "").strip().replace("\n", " ")
        calls = [f'{(tc.get("function") or {}).get("name", "?")}('
                 f'{str((tc.get("function") or {}).get("arguments", ""))[:160]})'
                 for tc in m.get("tool_calls") or []]
        line = (said[:300] + (" → " if said and calls else "") + "; ".join(calls)).strip()
        if line:
            lines.append("- " + line)
    out, size = [], 0
    for line in reversed(lines):
        if size + len(line) > _DIGEST_CHARS:
            out.append(f"- …{len(lines) - len(out)} earlier steps not listed")
            break
        out.append(line)
        size += len(line) + 1
    return "\n".join(reversed(out))


async def _fold_run(messages: list[dict], llm, limit: int, base: int = 0, calib: float = 1.0,
                    keep_turns: int = FOLD_KEEP_TURNS, should_stop=None,
                    head: int | None = None, min_gain: int = 0,
                    emit: Emit = lambda e: None) -> tuple[int, int, bool] | None:
    """Fold the run IN PLACE: the turns between the task and the last `keep_turns` become one note.
    Returns (tokens before, tokens after, whether the model wrote the note) or None when there was
    nothing to fold — or less than `min_gain` tokens between the task and the tail, where a fold
    would cost a model call and free next to nothing. The model is asked with the prefix it was just
    sent, so a server with a prefix cache reads only the request at the end; if it cannot answer, a
    digest of the calls stands in, so a fold always makes room."""
    bounds = _fold_bounds(messages, keep_turns, head)
    if bounds is None:
        return None
    head, tail = bounds
    if min_gain and _estimate_tokens(messages[head:tail]) < min_gain:
        return None
    before = _estimate_tokens(messages)
    request = list(messages[:tail]) + [fold_request()]
    _strip_images(request)
    if limit > 0 and (_estimate_tokens(request) + base) * calib > 0.9 * limit:
        # Asked because the prompt no longer fits: the request must, so cut it down first (a copy —
        # the run's own messages are replaced below either way).
        _trim_range(request, 1, len(request) - 1, limit, None, base, calib, stop_at=0.5)
    note, by_model = "", False
    try:
        turn = await llm.complete(request, [], None, should_stop=should_stop)
        note = (turn.content or "").strip()
        by_model = bool(note) and not turn.tool_calls
    except Exception:
        pass
    if not by_model:
        note = ("(The model could not write a handoff note; these are the steps it took.)\n"
                + _fold_digest(messages[head:tail]))
    folded = sum(1 for m in messages[head:tail] if m.get("role") == "assistant")
    messages[head:tail] = fold_said(folded, note, emit)
    return before, _estimate_tokens(messages), by_model


#: An old call's arguments longer than this are cut: every string in them keeps its first
#: _ARG_HEAD characters. Session d4f8842f (2026-11-01) made 1,009 calls in one run; their arguments —
#: shell scripts and file bodies the model had already run or written — were 1.16 MB of the prompt,
#: about 290k tokens, and nothing trimmed them. The run hit its 524,288-token window and stopped
#: half-way through a fix. What the call did is in its result; the model only needs to see which call
#: it was.
_ARGS_KEEP = 400
_ARG_HEAD = 160


def _cut_strings(v):
    if isinstance(v, str):
        return v if len(v) <= _ARG_HEAD + 40 else v[:_ARG_HEAD] + f" …[{len(v) - _ARG_HEAD:,} chars trimmed]"
    if isinstance(v, dict):
        return {k: _cut_strings(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_cut_strings(x) for x in v]
    return v


def _trim_call_args(tc: dict) -> dict | None:
    """The call with its long argument strings cut, or None when there is nothing worth cutting.
    The arguments stay valid JSON with the same keys, so a server that parses them still can."""
    fn = tc.get("function") or {}
    raw = fn.get("arguments")
    if not isinstance(raw, str) or len(raw) <= _ARGS_KEEP:
        return None
    try:
        new = json.dumps(_cut_strings(json.loads(raw)), ensure_ascii=False)
    except (json.JSONDecodeError, ValueError, TypeError):
        new = raw[:_ARG_HEAD] + f" …[{len(raw) - _ARG_HEAD:,} chars trimmed]"
    if len(new) >= len(raw):
        return None
    return {**tc, "function": {**fn, "arguments": new}}


def _trim_range(messages: list[dict], start: int, end: int, limit: int,
                recall_store: dict | None, base: int, calib: float,
                stop_at: float = 0.70, resolvable: set | None = None) -> bool:
    trimmed = False
    for i in range(start, end):
        m = messages[i]
        if m.get("tool_calls"):
            # Drop old interleaved reasoning_content first when context gets tight: frees the most
            # tokens from older tool steps while keeping recent turns' thinking and tool calls whole.
            if m.get("reasoning_content"):
                m = {k: v for k, v in m.items() if k != "reasoning_content"}
                messages[i] = m
                trimmed = True
                if (_estimate_tokens(messages) + base) * calib < stop_at * limit:
                    break
            calls = [_trim_call_args(tc) for tc in m["tool_calls"]]
            if any(c is not None for c in calls):
                messages[i] = {**m, "tool_calls": [c or tc for c, tc in zip(calls, m["tool_calls"])]}
                trimmed = True
                if (_estimate_tokens(messages) + base) * calib < stop_at * limit:
                    break
            continue
        c = m.get("content")
        if not isinstance(c, str) or len(c) <= 200:
            continue
        if not (m.get("role") == "tool" or c.lstrip().startswith("<tool_response")):
            continue
        rid = m.get("tool_call_id")
        if rid is None:
            mo = re.match(r'\s*<tool_response id="([^"]+)"', c)
            rid = mo.group(1) if mo else None
        entry = (recall_store or {}).get(rid) if rid else None
        # The pointer goes only where the full text is actually retrievable. Advertising
        # recall("id") with nothing stored under that id is a guaranteed failed call at the moment
        # context is shortest — the same rule the orientation brief follows.
        found = bool(rid) and (entry is not None or rid in (resolvable or ()))
        short = c[:160].rstrip() + (
            f' …[older result trimmed — call recall("{rid}") for the rest]' if found
            else " …[older result trimmed to save space]")
        if entry and rid:
            headline = f'{entry["summary"]}  [full output saved — call recall("{rid}") to retrieve it]'
            # A headline is only worth keeping if it is SMALLER than what it replaces. `_summarize`
            # returns a failed call's error text verbatim, so the "summary" of a big failure can be
            # larger than the capped result it stands in for — compaction, running because the
            # prompt is too big, would then make it bigger. Measured on a run that died this way:
            # 46 failed calls carrying 199,016 characters of headline, the largest 43,524 against a
            # 32,000-character cap. Falling back keeps the recall pointer, which is the part that
            # makes the trim recoverable.
            messages[i] = {**m, "content": headline if len(headline) < len(c) else short}
        else:
            messages[i] = {**m, "content": short}
        trimmed = True
        if (_estimate_tokens(messages) + base) * calib < stop_at * limit:
            break
    return trimmed


def _summarize(result: dict, tc: "ToolCall | None" = None) -> str:
    if result.get("repeated_read"):
        return "↩︎ same call — use earlier result"
    if result.get("repeated"):
        return "repeated call — skipped"
    if not result.get("ok"):
        return result.get("error") or "error"
    if (tc and tc.name == "delegate") and result.get("background"):
        status = result.get("status")
        if status == "already_running":
            return "already running — one report will come"
        if status == "queued":
            return "queued — starts when a slot frees"
        if status == "waiting":
            n = int(result.get("waiting_for") or 0)
            return f"waits for {n} writer{'' if n == 1 else 's'} to finish"
        return "started in the background"
    # Tool-aware detail so the user can follow WHAT is happening (which file/query), not
    # just "ok". Uses the call's args, which carry the path/query the model asked for.
    name = tc.name if tc else ""
    args = _safe_args(tc.arguments) if tc else {}
    if name == "files":
        path = args.get("path", "") or "."
        if "entries" in result:
            return f"list {path} ({len(result['entries'])})"
        if "content" in result:
            n = len(result.get("content") or "")
            return f"read {path} ({n} chars)"
        if "action_done" in result:
            return f"{result['action_done']} {path}"
        return (f"{args.get('action', '')} {path}").strip() or "ok"
    if name == "task_decompose" and result.get("added"):
        # The ids it WROTE, and the ones it had to change. Summarised as "ok", this was the line the
        # compaction kept — and the model, seeing its own ask above it, took the id it asked for.
        out = f"split {result.get('parent', '')} → " + ", ".join(result["added"][:6])
        return out + (f" · {result['note']}" if result.get("note") else "")
    if name == "computer" and result.get("did"):
        # What was sent to the app; an effect the driver could not confirm says so, never "done".
        return result["did"] + (" · sent, not confirmed" if result.get("verified") is False else "")
    if name == "search":
        q = args.get("query", "")
        n = len(result.get("results", []))
        return f"🔎 {q} · {n} results" if q else f"{n} results"
    if name == "code_search":
        p = args.get("pattern", "")
        n = result.get("count", len(result.get("matches", [])))
        return f"🔍 {p} · {n} hits" + (" (flere)" if result.get("truncated") else "")
    if "exit_code" in result:
        return f"exit {result['exit_code']}"
    if name == "browser" and result.get("ok"):
        done = result.get("action_done")
        if done == "images":
            return f"🖼 {result.get('count', 0)} images"
        if done == "view_image":
            return f"🖼 {result.get('width')}×{result.get('height')}"
        if done == "download":
            return f"⬇ {result.get('saved_to', '')}"
        if done == "find":
            return f"🔎 {str(args.get('text') or '')[:40]} · {result.get('count', 0)}"
        if done == "tabs":
            return f"{len(result.get('tabs') or [])} tabs"
    if "title" in result:
        # the URL is shown on its own line in the UI (from result.url), so keep the
        # inline summary to just the page title
        return result.get("title") or "ok"
    if result.get("action_done") == "console" and result.get("summary"):
        return str(result["summary"])[:80]      # "3 error(s) since this page loaded", not "console"
    if "action_done" in result:
        return result["action_done"]
    if "results" in result:
        return f"{len(result['results'])} results"
    if "remembered" in result:
        return f"🧠 remembered: {result['remembered'][:48]}"
    if "learned" in result:
        return f"🧠 learned: {result['learned'][:48]}"
    if "escalated" in result:
        return f"🔔 escalated: {result['escalated'][:48]}"
    return "ok"


#: Wrapper markers local models put around a tool call that leak into the arguments string.
_ARG_MARKERS = re.compile(
    r"\[/?(?:END_)?TOOL_(?:REQUEST|CALL)\]|</?tool_call>|</?function_call>|```(?:json)?", re.IGNORECASE)

_CLOSERS = {"{": "}", "[": "]"}


def repair_json_args(raw: str) -> str:
    """Best-effort repair of a tool-argument string a local model got slightly wrong.

    Two failures seen in the wild, together, from one call:
      * the call's wrapper marker bled into the arguments (`…]]\\n[END_TOOL_REQUEST]\\n`);
      * the object was closed with the WRONG bracket — `…"]]` where `…"]}` was meant — leaving the
        object unterminated.
    Both make `json.loads` fail, and the tool is refused with a parser message the model can rarely act
    on. Repairing is strictly better than refusing: the intent is unambiguous, and if the repair doesn't
    parse either we fall through to the original error.

    The repair is structural, never semantic: strip wrapper markers, then re-walk the string tracking
    the bracket stack — a closer that doesn't match the innermost opener is corrected, and anything
    still open at the end is closed. Characters inside strings are never touched."""
    s = _ARG_MARKERS.sub("", raw or "").strip()
    if not s:
        return s
    out, stack, in_str, esc = [], [], False, False
    for ch in s:
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
        elif ch in _CLOSERS:
            stack.append(ch)
            out.append(ch)
        elif ch in ("}", "]"):
            if stack:
                out.append(_CLOSERS[stack.pop()])      # the closer the structure actually calls for
            # a closer with nothing open is stray punctuation — drop it
        else:
            out.append(ch)
    if in_str:
        out.append('"')
    while stack:
        out.append(_CLOSERS[stack.pop()])
    return "".join(out)


#: A `files` action called as if it were a tool of its own. On one plan run the model called `read`
#: and `edit` — each a turn spent on "unknown tool", with nothing in the reply to say what it
#: meant. The intent is not ambiguous: these are exactly the actions of `files`, with its arguments.
_FILES_ACTIONS = frozenset({"read", "write", "append", "edit", "list"})


def _unknown_tool(registry: ToolRegistry, name: str) -> dict:
    """"unknown tool", with the tool it most likely meant when there is one worth naming."""
    names = registry.names()
    hint = ""
    if name == "plan":
        # The old name of the checklist, and the word a model reaches for when it wants to plan.
        which = [f"`{n}` ({what})" for n, what in (
            ("checklist", "your own step list for the task in front of you"),
            ("task_write", "a task tree, to plan work across tasks")) if n in names]
        hint = " Did you mean " + " or ".join(which) + "?" if which else ""
    else:
        import difflib
        close = difflib.get_close_matches(name, names, n=2, cutoff=0.75)
        hint = " Did you mean " + " or ".join(f"`{c}`" for c in close) + "?" if close else ""
    return {"ok": False, "error": f"unknown tool: {name}.{hint}"}


async def _run_bounded_by_work(tool, args, timeout: float):
    """Run a tool under `timeout`, not counting time it spent waiting for a PERSON.

    `waits_for_human` exempts tools that always wait. This is the other case: `shell` mostly runs
    commands and must stay bounded, but it stops to ask for a sudo or ssh password — and that ask
    happens inside this very call. A person slower than TOOL_TIMEOUT had the call cancelled under
    them, the prompt withdrawn, and the next command asked all over again (2026-09-20: four
    prompts withdrawn at 177-180 s, each one answered for nothing).

    `asyncio.wait_for` cannot express it — it cancels when it fires, and how long they took is
    only known once they answer. So the deadline is extended by whatever the shared `HumanWait`
    has accrued, and `asyncio.wait` leaves the task running when a slice expires."""
    wait = _humanwait.HumanWait()
    token = _humanwait.current.set(wait)
    try:
        run = asyncio.ensure_future(tool.run(args))
        deadline = time.monotonic() + timeout
        credited = 0.0
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    gained = wait.elapsed() - credited
                    if gained <= 0:
                        raise asyncio.TimeoutError
                    credited += gained
                    deadline += gained
                    # They may still be at the prompt: look again shortly rather than spin.
                    remaining = max(deadline - time.monotonic(), 0.25)
                done, _ = await asyncio.wait({run}, timeout=remaining)
                if done:
                    return await run
        finally:
            if not run.done():
                run.cancel()          # same as wait_for: the wait is over, so is the call
    finally:
        _humanwait.current.reset(token)


def _norm_args(tc: ToolCall) -> str:
    """A call's arguments with whitespace and key order normalised away, so noise cannot hide a
    repeat. The repeat guard's signature is `f"{name}:{this}"` (a browser call adds its page)."""
    try:
        return json.dumps(json.loads(tc.arguments or "{}"), sort_keys=True)
    except json.JSONDecodeError:
        return tc.arguments or ""


#: Keys of a tool result meant for the PERSON's view only — an image, a video's player — never fed
#: to the model nor kept in a result the model can recall.
_PERSON_ONLY = ("screenshot_b64", "preview_b64", "has_video", "_video_copy")
#: A branch of a concurrent turn that Stop cancelled before it finished — its call's result.
BRANCH_STOPPED = "Stopped before this sub-task finished."
#: A branch that starts no sub-agent (a read) that Stop, or the run's early end, cancelled first.
CALL_STOPPED = "Stopped before this call finished."
#: A branch that DID finish, but the run stopped (Stop, or a halt) before the loop took its result.
#: The note on its real result, under `unread` — never in place of it.
FINISHED_UNREAD = "Finished, but the run had stopped before this result was read."
#: How often a turn waiting on concurrent branches looks at `should_stop`.
_BRANCH_POLL_S = 0.25
#: How many calls that start no sub-agent (a file read, a code search, a recall) run at once in one
#: turn. They wait on the disk and on ripgrep, not on the model server, so its `parallel` says
#: nothing about them; a small fixed cap keeps a turn of twelve reads from starting twelve ripgreps.
READ_CALLS_AT_ONCE = 4


def _call_concurrency(tc: ToolCall, registry: ToolRegistry) -> str | None:
    """How a call may run beside others: "read" (it only reads), "branch" (it writes on a branch of
    its own, landed in ask order — the `implement`/`design` delegate, when the engine allows
    branching), or None (it runs alone, and so does its turn). A tool's `concurrency(args)` says;
    one with only C1's `is_read_only(args)` is "read" when that is true. Anything that does not
    parse, or whose judgement raises, is None: the ordinary path is what reports it. A `files` action called by its own name
    (`read`, `list` …) is judged as `_dispatch` runs it: as that action of `files`."""
    tool = registry.get(tc.name)
    as_files_action = None
    if tool is None and tc.name in _FILES_ACTIONS and registry.get("files") is not None:
        tool, as_files_action = registry.get("files"), tc.name   # `read`/`list` … as `_dispatch` takes them
    kind = getattr(tool, "concurrency", None)
    check = getattr(tool, "is_read_only", None)
    if not callable(kind) and not callable(check):
        return None
    try:
        raw = json.loads(tc.arguments or "{}")
        if not isinstance(raw, dict):
            return None
        if as_files_action:
            raw = {**raw, "action": as_files_action}
        args = tool.args_model(**raw)
        if callable(kind):
            k = kind(args)
            return k if k in ("read", "branch", "review") else None
        return "read" if check(args) else None
    except Exception:       # noqa: BLE001 — a judgement that fails is "runs alone", never the run's end
        # Not only a parse: a tool's own judgement can raise (`files` resolves the path, and a NUL
        # byte in it is a ValueError). The ordinary path runs the call and reports its error.
        return None


def _runs_a_subagent(tc: ToolCall, registry: ToolRegistry) -> bool:
    """Whether this call starts a sub-agent — the only kind of call that holds a model slot."""
    return bool(getattr(registry.get(tc.name), "runs_a_subagent", False))


def _may_run_concurrently(tool_calls: list[ToolCall], registry: ToolRegistry, width: int) -> bool:
    """The cheap part of the question, asked before a turn is primed: two or more calls, and — when
    two or more of them start a sub-agent — room for more than one on the model server. Calls that
    start none (reads) need no slot at all."""
    if len(tool_calls) < 2:
        return False
    subagents = sum(1 for tc in tool_calls if _runs_a_subagent(tc, registry))
    return subagents < 2 or width >= 2


def _split_delegate_lists(tool_calls: list[ToolCall]) -> list[ToolCall]:
    """A `delegate` call with `tasks: [a, b, c]` becomes three delegate calls, one task each, same
    playbook, ids `<id>_1`… — in place, in order. Each is written `tasks: [a]`, and so is a call in
    the old single form (`task`): the recorded reply is the model's own example of how to delegate,
    and a single-task shape there is what it copied next time. Anything else, or anything with no
    task or that does not parse, is left exactly as it came (the ordinary path reports it)."""
    out: list[ToolCall] = []
    for tc in tool_calls:
        args = _safe_args(tc.arguments) if tc.name == "delegate" else {}
        if not isinstance(args, dict):
            args = {}
        task, tasks = args.get("task"), args.get("tasks")
        from glyph.builtin.tools import task_items
        # A string, one in the list, or an object in it: written back as its tasks, each object's
        # with its own playbook.
        pb = args.get("playbook")
        items = task_items(tasks, pb) if isinstance(tasks, (str, list)) else []
        todo = ([(task, pb)] if isinstance(task, str) and task.strip() else []) \
            + [(t, p) for t, p in items if isinstance(t, str) and t.strip()]
        if not todo:
            out.append(tc)
            continue
        rest = {k: v for k, v in args.items() if k not in ("task", "tasks")}
        for i, (t, p) in enumerate(todo, 1):
            one = {**rest, "tasks": [t]}
            if p is not None:
                one["playbook"] = p
            out.append(ToolCall(f"{tc.id}_{i}" if len(todo) > 1 else tc.id, "delegate",
                                json.dumps(one, ensure_ascii=False)))
    return out


def _takes_background(tc: ToolCall, registry: ToolRegistry) -> bool:
    """Whether this call starts a background sub-agent: a `delegate` whose arguments are valid.
    A call that would fail anyway runs the ordinary way, so its error comes back at once and
    nothing is started."""
    tool = registry.get(tc.name) if tc.name == "delegate" else None
    if tool is None or not getattr(tool, "runs_a_subagent", False):
        return False
    try:
        raw = json.loads(tc.arguments or "{}")
    except json.JSONDecodeError:
        try:
            raw = json.loads(repair_json_args(tc.arguments or "{}"))
        except json.JSONDecodeError:
            return False
    if not isinstance(raw, dict):
        return False
    try:
        tool.args_model(**raw)
    except ValidationError:
        return False
    return True


def _runs_concurrently(tool_calls: list[ToolCall], registry: ToolRegistry, seen: dict[str, int],
                       width: int) -> bool:
    """Whether this turn's calls may run at the same time (`_concurrent_kinds` says how)."""
    return _concurrent_kinds(tool_calls, registry, seen, width) is not None


def _concurrent_kinds(tool_calls: list[ToolCall], registry: ToolRegistry, seen: dict[str, int],
                      width: int) -> dict[str, str] | None:
    """Each call's way of running beside the others (call id -> "read" | "branch"), or None when
    the turn runs sequentially. Decided ONCE per turn and handed to the launch: whether a writer
    may branch is a fact about the tree, and asking it twice must never launch as a reader a call
    that was judged a writer. A turn of read-only calls qualifies — each tool's own
    `concurrency(args)` says what a call is, never the model. The turn qualifies with:

    * two or more calls, and — when two or more of them start a sub-agent — room for more than one
      on the model server (`_may_run_concurrently`). A call that starts no sub-agent (a file read,
      a code search) holds no model slot, so a turn of reads runs at once on a one-slot server too;
    * EVERY call one that may run beside others (`_call_concurrency` — a file read or list that
      asks no one, a code search, a recall; the `research` delegate reads; the `implement`/`design`
      delegate writes on its own branch when the engine allows it; `review` runs the tests and
      expects to see the work beside it, so it keeps the turn sequential);
    * no read beside a branch writer: a writer lands on the person's branch after it finishes, and
      a read beside it would see the checkout BEFORE that landing, which the same turn run in order
      would not. A turn with a writer takes sub-agents only;
    * each call with an id of its own (branches are keyed by it — two calls sharing one would share
      one result), and none a call the repeat guard could skip.

    The last rule is what keeps a concurrent turn identical to a sequential one. The guard decides
    per call, in order, whether a call runs at all; a call launched early that it would then skip
    has already run. A call whose signature this run has never seen, in a turn where no two are
    the same, passes every repeat check (seen becomes 1, consecutive 1) — so that is what is
    required, and any other turn takes the ordinary path. Anything that does not parse falls back
    too: the ordinary path is what reports it."""
    if not _may_run_concurrently(tool_calls, registry, width):
        return None
    if len({tc.id for tc in tool_calls}) != len(tool_calls):
        return None
    sigs: set[str] = set()
    kinds: dict[str, str] = {}
    for tc in tool_calls:
        sig = f"{tc.name}:{_norm_args(tc)}"
        if sig in sigs or seen.get(sig, 0):
            return None
        sigs.add(sig)
        kind = _call_concurrency(tc, registry)
        if kind is None:
            return None
        kinds[tc.id] = kind
    # A writer lands on the person's branch after it finishes; a read beside it would see the
    # checkout BEFORE that landing, which the same turn run in order would not. Such a turn takes
    # sub-agents only (C2's rule); anything else keeps it sequential.
    if "branch" in kinds.values() and not all(_runs_a_subagent(tc, registry) for tc in tool_calls):
        return None
    # A review runs the tests and must see what a writer beside it lands; in order, it would.
    if "branch" in kinds.values() and "review" in kinds.values():
        return None
    return kinds


#: The closing line of a turn that handed its work to the queue, when the model gave none usable.
HANDED_OFF_MSG = ("The work is queued for this session and starts as soon as this reply ends — "
                  "follow it in the Plan tab.")


#: What a closing line may not name unless the tool's own note did: a file, a code span, or anything
#: with a digit in it (a count, a task id, "WP1-WP7").
_SPECIFIC_RE = re.compile(r"`[^`]+`|\b[\w-]+\.[A-Za-z]{1,5}\b|\b[\w-]*\d[\w-]*\b")


def _names_what_the_note_did_not(content: str, note: str) -> bool:
    """A closing line is said before the queued run has begun, so whatever it names about that
    work beyond the tool's own note is invented. 98947f0d (2026-11-07): "Opgavetræet er blevet
    oprettet ud fra DEV_PLAN.md (WP1-WP7 med test-gates)" — said before the planner started, and
    the tree it wrote covered WP1 and WP2."""
    known = (note or "").lower()
    return any(m.group(0).strip("`").lower() not in known for m in _SPECIFIC_RE.finditer(content))


async def _close_handed_off_turn(messages: list[dict], llm, emit: Emit, should_stop,
                                 note: str = "") -> None:
    """End a turn whose tool queued this session's next run (a tool with `ends_turn_on_ok`).

    That run waits for THIS turn to finish — a session never runs twice at once — so every step
    the turn takes after the call is spent waiting on itself. Observed 2026-10-13 (23d42a01): after
    `plan_from_here` the model polled with `sleep` for three minutes, ran `plan_run` on a tree not
    yet written, then built the work itself, which the two queued runs would have done again. So
    the loop, not the model, decides the turn is over: one closing line is asked with NO tools on
    offer (`messages` already ends in the `handed_off` behaviour asking for it), and whatever it
    says, nothing more runs. A reply that is empty, still reaches for a tool, or cannot be had
    becomes `HANDED_OFF_MSG` — and so does one that names a file, a code span or a number the
    tool's `note` did not (`_names_what_the_note_did_not`)."""
    content = ""
    try:
        turn = await llm.complete(messages, [],
                                  on_token=lambda d: emit(ev.AssistantToken(delta=d)),
                                  on_reasoning=lambda d: emit(ev.ReasoningToken(delta=d)),
                                  should_stop=should_stop)
        if not getattr(turn, "tool_calls", None):
            content = (getattr(turn, "content", "") or "").strip()
    except Exception:   # noqa: BLE001 — the turn ends either way; only its wording is lost
        content = ""
    if not content or "<tool_call>" in content or _names_what_the_note_did_not(content, note):
        content = HANDED_OFF_MSG
    messages.append({"role": "assistant", "content": content})
    emit(ev.AssistantMessageComplete(content=content))


async def _prime_turn(tool_calls: list[ToolCall], registry: ToolRegistry, width: int) -> list:
    """Let each tool of a turn that might run concurrently settle, ONCE and off the event loop, what
    it needs to judge its calls (`prime_turn`; the delegate asks git whether the tree may branch).
    Judged per call on the loop, a large repository's `git status` ran once per writer call and
    stalled every session and socket meanwhile. Returns the tools primed, to `end_turn` after."""
    if not _may_run_concurrently(tool_calls, registry, width):
        return []
    primed = []
    for name in dict.fromkeys(tc.name for tc in tool_calls):
        tool = registry.get(name)
        prime = getattr(tool, "prime_turn", None)
        if prime is None or not asyncio.iscoroutinefunction(prime):
            continue
        try:
            await prime()
        except Exception:                   # noqa: BLE001 — unprimed, it judges as before
            continue
        primed.append(tool)
    return primed


async def _dispatch(registry: ToolRegistry, tc: ToolCall, emit: Emit | None = None) -> dict:
    tool = registry.get(tc.name)
    as_files_action = None
    if tool is None and tc.name in _FILES_ACTIONS and registry.get("files") is not None:
        tool, as_files_action = registry.get("files"), tc.name
    if tool is None:
        return _unknown_tool(registry, tc.name)
    if as_files_action is None and hasattr(registry, "activate_tools"):
        # Called by its name while hidden (small models write calls as text from what they have
        # seen, and the loop promotes them): it runs — and from now on it is in the list, so the
        # next turn's schema, and a strict grammar, can express it properly.
        registry.activate_tools([tc.name])
    try:
        raw = json.loads(tc.arguments or "{}")
    except json.JSONDecodeError as exc:
        try:
            raw = json.loads(repair_json_args(tc.arguments or "{}"))
        except json.JSONDecodeError:
            return {"ok": False, "error": f"arguments were not valid JSON: {exc}"}
    if not isinstance(raw, dict):
        return {"ok": False, "error": "arguments must be a JSON object"}
    if as_files_action:
        raw = {**raw, "action": as_files_action}
    try:
        args = tool.args_model(**raw)
    except ValidationError as exc:
        return {
            "ok": False,
            "error": f"invalid arguments: {exc}",
            "expected_schema": tool.args_model.model_json_schema(),
        }
    # A tool may carry its own bound (`timeout_s`) — still a bound, only the number is its own. The
    # image tool needs one: the first image after a while loads 33 GB before it can start (spec §7.1).
    bound = getattr(tool, "timeout_s", None) or _config.TOOL_TIMEOUT
    token = _progress.current.set(
        (lambda text: emit(ev.ToolCallProgress(id=tc.id, tool=tc.name, text=text))) if emit else None)
    call_token = _progress.call_id.set(tc.id)
    try:
        if getattr(tool, "waits_for_human", False):
            return await tool.run(args)          # a person is not a hung subprocess — wait for them
        if getattr(tool, "runs_a_subagent", False):
            return await tool.run(args)          # bounded by the sub-agent's own step cap, not by wall clock
        return await _run_bounded_by_work(tool, args, bound)
    except asyncio.TimeoutError:
        return {"ok": False, "error": f"tool '{tc.name}' timed out after {bound}s"}
    except Exception as exc:
        # A tool failure (e.g. a browser timeout) must not crash the run — feed it
        # back as a result so the agent can adapt, and the loop can finish.
        return {"ok": False, "error": f"tool failed: {type(exc).__name__}: {exc}"}
    finally:
        _progress.current.reset(token)
        _progress.call_id.reset(call_token)


async def run_agent(task: str, llm, registry: ToolRegistry, emit: Emit, **kwargs) -> list[dict]:
    """Run the agent loop (`_run_agent`). A browser that has to tell the PERSON something (it fell
    back to a headless browser, and why) says it through `browser_container.announcer`; the engine
    sets one per run that reaches the session's event bus. When nothing outer did — a CLI, a caller
    of its own — this run's `emit` is that bus, for the length of the run."""
    from glyph.tools import browser_container
    token = None
    if browser_container.announcer.get() is None:
        def _tell(message: str) -> bool:
            emit(ev.Notice(message=message))
            return True
        token = browser_container.announcer.set(_tell)
    try:
        return await _run_agent(task, llm, registry, emit, **kwargs)
    finally:
        if token is not None:
            browser_container.announcer.reset(token)


async def _run_agent(task: str, llm, registry: ToolRegistry, emit: Emit,
                    *, max_steps: int = 25, extra_system: str = "",
                    history: list[dict] | None = None,
                    context_limit: int = 8192, model: str = "",
                    should_stop=None, think: bool = True,
                    verify_before_done: bool = True,
                    verifier=None, on_verify_escalate=None,
                    persist_calib=None,
                    record_turn=None,
                    on_context_overflow=None,
                    on_model_answered=None,
                    context_split_ratio: float | None = None,
                    large_model: bool = False,
                    push_when_asking: bool = True,
                    read_only_intent: bool = False,
                    inbox=None,
                    attachments: dict | None = None,
                    classify_ending=None,
                    manifest: Manifest | None = None,
                    hooks: Hooks | None = None,
                    changes: dict | None = None,
                    context_budget: int | None = None,
                    plan_continue=None) -> list[dict]:
    # context_budget: what this model handles well (agent/context_budget.py), below its window. The
    # trim gate and the one-result cap use the smaller of the two; a mid-run window correction moves
    # `context_limit` only, so a budget is never lifted by a server saying it holds more.
    # manifest: the system prompt as named contributors (see manifest.py). The loop puts `persona`
    # first unless the caller named its own. Without one, `extra_system` is the contributor `extra`
    # — so every run, a sub-agent's or a test's included, has a bill.
    # classify_ending: `async (reply) -> {"ending", "claims_work"} | None` (see ending.py) — reads how
    # a final reply ends in ANY language, for when the Danish/English regexes below match nothing.
    # None (sub-agents, tests) means the regexes are all there is.
    # push_when_asking: whether a reply that ends by asking permission is pushed back on instead of
    # ending the run. False for runs whose job is to answer rather than to act — the independent
    # verifier (its verdict must be read as written, never argued with into an approval) and a run
    # under PLAN MODE, where stopping to be asked is the design, not a failure.
    # inbox: what the person says while this run works (agent/interject.Interjection), taken at the
    # top of every step as their next message. A wait on background sub-agents wakes for it, and a
    # final answer with something in it carries on to answer that too. None: nobody can speak to it.
    # read_only_intent: the person has said not to start the work (they answered the plan offer "not
    # yet" / "only plan" — Engine.hold_plan_start). With a read-only `files` it is what lets a run
    # that changed nothing end on "…skal jeg også rette den?" instead of being pushed to act.
    # hooks: the behaviours that hang on the five hook points (hooks.py). None → this model's
    # bundle, built fresh for this run so no behaviour's once-per-run latch outlives it.
    # changes: filled as the run goes, for a caller that judges the work afterwards (a plan leaf's
    # verifier): `paths`, every file it wrote, absolute — files outside any repository included,
    # which git never shows — and `code`, whether it changed anything that is not prose.
    # _carries: the names of the behaviours this model's bundle carries, for the ones still said
    # from inside the loop — the loop asks the bundle, never the model's size, whether one applies.
    # Every one of them is said through `_behave` (below), the one gate that leaves out what the
    # bundle does not carry; `_on` asks the same question where a behaviour also steers the run.
    _bundle = bundle_for(large_model)
    _carries = carried(_bundle)
    if context_budget is None:
        # A caller that names no budget (a judge, the coordinator, a researcher) still gets its
        # model's: on GLM a verifier ran 480 tool calls with every gate at 75% of a 1M window.
        from glyph.agent.context_budget import context_budget as _budget_for
        context_budget = _budget_for(model if isinstance(model, str) else "", context_limit) or None

    _peak = 0   # the largest prompt the server measured in this run (ContextUsage.peak)

    def _gate() -> int:
        """The limit the trim and cap gates measure against: the budget when it is smaller."""
        if context_budget and context_budget > 0 and (context_limit <= 0 or context_budget < context_limit):
            return int(context_budget)
        return context_limit
    if hooks is None:
        hooks = default_hooks(_bundle)
    # The run says RunFinished just before each of its returns; this holds it back until after_run
    # has fired in the `finally` at the bottom, so no return path — present or future — skips it.
    emit = HoldRunFinished(emit)
    emit(ev.RunStarted(task=task, model=model))
    emit(ev.LoopProgress(count=0, limit=_config.LOOP_STOP))
    # A copy, never the caller's manifest: adding persona and no_think to it would leak this run's
    # composition into whatever the caller builds next.
    _manifest = Manifest()
    if manifest is None or "persona" not in manifest.names():
        _manifest.add("persona", SYSTEM_PERSONA)
    for _c in (manifest.contributors() if manifest is not None else []):
        _manifest.add(_c.name, _c.text)
    _manifest.add("extra", extra_system)
    if not think and not getattr(llm, "supports_effort", True):
        # Only a fallback now. reasoning_effort:"none" genuinely stops the thinking (measured:
        # 0 reasoning tokens), so on a server that takes the field this prompt hack is dead
        # weight. On a server that rejected it, this is the only way left to turn thinking off.
        _manifest.add("no_think", "/no_think")
    system = _manifest.render()
    # What this run is told names tools; the run is shown them (docs/harness.md, "nothing
    # unreachable"). Everything but the persona, which names none, plus the task itself — a nudge
    # re-run, a directive composed outside the engine and a plan leaf's brief all arrive as the task.
    if hasattr(registry, "activate_tools"):
        _told = "\n\n".join(c.text for c in _manifest.contributors() if c.name != "persona")
        registry.activate_tools(cited_tools(_told + "\n\n" + (task if isinstance(task, str) else ""),
                                            registry))
    messages: list[dict] = [{"role": "system", "content": system}]
    messages.extend(history or [])  # prior turns so follow-ups have context
    _refer = getattr(registry, "get", None)
    messages.append({"role": "user", "content": _first_turn_content(
        task, attachments, refer_files=bool(
            _refer and (_refer("image") is not None or _refer("video") is not None)))})
    _fold_head = len(messages)   # a fold keeps everything up to and including the task

    # Per-run recall store: full tool results spill here (id -> {summary, result}) so compaction
    # can replace old results with a short headline + recall id without losing the detail.
    recall_store: dict[str, dict] = {}
    _recall = registry.get("recall")
    if _recall is not None:
        _recall.store = recall_store

    did_tool = False
    tool_turns = 0       # turns that used tools
    real_turns = 0       # turns where a tool ACTUALLY ran (not repeat-skipped) — what the
                         # push-back guards below count as progress. tool_turns would count a
                         # turn the loop itself rules out as no progress, so a model repeating
                         # one skipped call could re-arm a guard by standing still.
    repeat_soft_nudged = False  # True once the one-time repeat_soft "you've repeated this" nudge fired
    compacted_once = False
    over_budget_warned = False
    _last_fold_step = -10   # a fold that could not get under FOLD_RATIO is not repeated every turn
    _overflow_folds = 0     # folds forced by a rejected prompt since the last answered turn
    quiet_since = 0            # real_turns when the last change to disk happened — keyed on the
                               # STRETCH, not on "has anything ever changed", so a run that writes
                               # early and then circles for hours is seen too (quiet_stretch)
    answered_checked = False   # the once-per-run "what is actually loaded now?" check
    # There is NO cap on how much work a run may do. A nudge used to fire at 14 tool turns —
    # "STOP collecting and give your complete, concrete answer/assessment" — calibrated for a
    # 25-step cap. This install runs uncapped, so it landed a third of the way into real work and
    # turned "keep fixing" into "write a report and ask". Calling tools IS the work; only a
    # genuinely stuck run (the repeat and no-progress guards below) is interrupted.
    code_changed = False
    docs_changed = False    # docs-only runs face the verifier too — a promised document that does
                            # not exist or does not say what was asked is a missing deliverable
    # every file this run wrote, absolute, in order — where the verifier is sent, including files
    # outside any repository (the caller's `changes["paths"]` when it asked for them)
    changed_paths: list[str] = changes.setdefault("paths", []) if changes is not None else []
    world_version = 0    # advances whenever a file-mutating tool call SUCCEEDS; the repeat/
                         # no-progress guards use it so a re-verify after a real edit never counts
                         # as a stuck repeat (change-aware).
    verifier_passed = False   # the INDEPENDENT verifier approved — the only thing that surfaces work
    # Three shapes of "this turn is not a finished answer". Each may fire again once the run has
    # done more work since the last time — and each gives up after a few rounds, so a model that
    # answers every push with the same non-answer still finishes.
    # Per-milestone continuation counter for approved Living Plans with pause_between_milestones
    # OFF: nudges at most once per unchanged milestone so genuine blockers still stop cleanly.
    _plan_continue_state: dict = {"milestone": "", "count": 0}
    surfaced: set[str] = set()   # replies already put in front of the person mid-run, so the exit
                                 # below never shows one of them a second time
    empty_again = _AgainAfterProgress()  # the turn said nothing at all
    cut_short = _AgainAfterProgress()  # the reply was truncated mid-sentence
    claimed = _AgainAfterProgress()    # the reply reports work in a run where no tool ran
    verify_attempts = 0
    _last_verifier_feedback = ""
    VERIFY_CAP = 3
    verify_cap = VERIFY_CAP   # mutable: the user can grant +RETRY_GRANT more rounds at escalation
    RETRY_GRANT = 5
    # A document is verified claim by claim (claims.py). Its findings go back to the model whatever
    # the verdict — fix or rebut each — and the next verification re-checks only what was disputed or
    # changed. `doc_rounds` counts the rounds sent back; past the cap the person decides.
    doc_ledger = None
    doc_rounds = 0
    doc_round_cap = DOC_ROUND_CAP
    prev_sig: str | None = None
    consecutive = 0
    seen: dict[str, int] = {}
    seen_wv: dict[str, int] = {}       # sig → world_version at which it last ran (change-aware repeat)
    page_version = 0                   # advances on successful browser input (see _BROWSER_INPUT_ACTIONS)
    document_version = 0               # advances on a successful navigate / sign_in
    same_input: dict[str, int] = {}    # repeatable browser input sig → times sent this run
    same_input_wv: dict[str, int] = {}  # input sig → input_world when it was last counted
    input_world = 0                    # advances only on a real change to code (not notes, not a no-op rewrite)
    # Shell commands and MCP writes cannot say whether they changed anything. Each reopens the input cap
    # once — a command of a new shape, a new call naming a code file, a new MCP write — until the files
    # tool really changes code again. Two no-op commands alternating then reopen it twice, not for ever.
    input_reopened: set[str] = set()
    find_inputs: set[str] = set()      # distinct inputs that worked since the page loaded / the project changed
    find_inputs_at = (0, 0)            # (document_version, world_version) that set belongs to
    page_url = ""                      # the address the browser last reported after input or a load
    find_misses: dict[str, set[str]] = {}  # page state → phrases not on it since its last find hit
    browser_failed: dict[str, int] = {}  # exact browser call (no page version) → times it has failed
    last_bump_sig: str | None = None   # sig of the call that last advanced world_version (self-bump guard)
    last_result: dict[str, dict] = {}  # last ok result per signature, for cacheable repeats
    last_shell_output: dict[str, tuple[str, str]] = {}  # sig → (stdout, stderr) of last ok read-only shell run
    coarse_fail: dict[str, int] = {}   # per-run failure count keyed by coarse_fingerprint
    coarse_fail_wv: dict[str, int] = {}  # fp → world_version at its last failure (change-aware no-progress)
    noprogress_nudged: set[str] = set()  # fps that already got a no-progress nudge this run
    unproductive = 0    # consecutive turns with no progress (no real tool call, no final answer)
    loop_nudged = False  # True once the firm no-progress nudge has been injected this streak
    REPEAT_NUDGE = 2  # 2nd+ identical call IN A ROW → skip it and nudge the model
    REPEAT_TOTAL = 3  # same exact call this many times total (even interleaved) → skip + nudge
    REPEAT_ABORT = 6  # still hammering the same call → truly stuck, stop gracefully
    # max_steps <= 0 means "no cap" — run until the model finishes, the user stops it,
    # or the repeat-guard aborts a genuinely stuck loop. Otherwise cap at max_steps.
    _capped = not (max_steps is None or max_steps <= 0)
    _waits = 0          # replies that only waited for background sub-agents: not the model's work
    # Build the tool schemas once and reuse them across turns (identical unless a hidden tool is
    # exposed — by find_tool, a call by name, or evidence — tracked by registry.revision, rebuilt
    # by _refresh_schemas only when it changes).
    _schemas = registry.schemas()
    schema_tokens = len(json.dumps(_schemas)) // 4
    _schema_rev = getattr(registry, "revision", 0)
    # The bill for this prompt: contributors and tool rows are priced when the schemas are (re)built
    # — the system prompt is fixed for the run — and only the history row moves turn to turn. It is
    # priced as the meter's own estimate minus the system message, so bill and bar read one number
    # without walking the message list a second time each turn.
    _system_est = len(system) // 4   # = _estimate_tokens of the system message, without a walk
    _bill_fixed = _manifest.bill(tools=_schemas, history=[])[:-1]

    def _bill(msg_est: int) -> list[dict]:
        return _bill_fixed + [{"name": "history", "tokens": max(0, msg_est - _system_est)}]

    def _refresh_schemas() -> None:
        """Rebuild the exposed schemas when the shown set moved (find_tool, a hidden tool called by
        name, evidence such as a truncation) — the schemas, their tokens and the bill together."""
        nonlocal _schemas, schema_tokens, _schema_rev, _bill_fixed
        _rev = getattr(registry, "revision", 0)
        if _rev != _schema_rev:
            _schemas = registry.schemas()
            schema_tokens = len(json.dumps(_schemas)) // 4
            _schema_rev = _rev
            _bill_fixed = _manifest.bill(tools=_schemas, history=[])[:-1]

    # `recall` is evidence-activated: the first time this run cuts a result down to a recall id,
    # the tool is exposed and RECALL_NOTE is said once. Set by the per-result cap during a turn's
    # tool calls and acted on at the top of the next turn — a note between one turn's tool results
    # would split them from the call that asked for them.
    recall_pending = False
    recall_said = registry.get("recall") is None   # nothing to point at → nothing to say
    # A history carried from earlier runs (agent/carried.py) can already hold recall pointers: those
    # results were cut when the session was compacted. Exposed before the first turn, or the model is
    # shown `recall("…")` with no tool to call it.
    if not recall_said and any('recall("' in m.get("content") for m in (history or [])
                               if isinstance(m.get("content"), str)):
        recall_pending = True
    # The results carried in with the history: recall finds them in tool_events, so a trim inside
    # this run leaves them a pointer instead of cutting the evidence the history was carried for.
    _carried_ids = {m.get("tool_call_id") for m in (history or [])
                    if m.get("role") == "tool" and m.get("tool_call_id")}
    _carried_ids |= {mo.group(1) for m in (history or []) if m.get("role") == "user"
                     and isinstance(m.get("content"), str)
                     and (mo := re.match(r'\s*<tool_response id="([^"]+)"', m["content"]))}

    def _on(name: str) -> bool:
        """Whether this run's bundle carries behaviour `name`. Law 8, "off means absent": a
        behaviour the bundle leaves out must not act at all — not only stay quiet — so a site whose
        behaviour also steers the run (continues it, answers inside a tool result) asks this in its
        own condition, and the run goes on exactly as if the rule had never been written."""
        return name in _carries

    def _behave(name: str, text: str | None = None, tokens: int = 0) -> None:
        """The one gate every behaviour said from inside this loop goes through. Returns at once
        when the run's bundle does not carry `name` (required ones are always carried —
        `check_bundle` refuses a bundle that drops one). With `text`, says it to the model as a
        tagged user message (`speak`); without, records that it acted (`spoke`) — a notice to the
        person, or words that ride inside a tool result, priced at `tokens`."""
        if not _on(name):
            return
        if text is not None:
            speak(messages, name, text, emit)
        else:
            spoke(name, emit, tokens)

    def _expose_recall() -> None:
        nonlocal recall_pending, recall_said
        recall_pending = False
        if recall_said:
            return
        recall_said = True
        if hasattr(registry, "activate_tools"):
            registry.activate_tools(["recall"])
        _behave("recall_note", RECALL_NOTE)
        _refresh_schemas()

    def _turn_state() -> TurnState:
        """The read-only view a hook gets: this run's counters as they stand right now."""
        return TurnState(real_turns=real_turns, tool_turns=tool_turns, consecutive=consecutive,
                         unproductive=unproductive, quiet_since=quiet_since,
                         world_version=world_version, did_tool=did_tool, bundle=_bundle,
                         push_when_asking=push_when_asking)

    # A turn of read-only calls runs them at the same time (`_runs_concurrently`). Only the
    # EXECUTION moves: each call's tool run is launched up front, as its own task, and everything
    # else the loop does for a call — the repeat guard, the events, the recording, the behaviours,
    # the transcript — still happens per call in the order the model asked, when the loop reaches
    # it and awaits that call's task instead of dispatching it. The turn reads exactly as a
    # sequential one would, except that the work took less time.
    _branches: dict[str, asyncio.Task] = {}     # call id → its launched run, until the loop takes it
    _branch_tool: dict[str, str] = {}           # call id → its tool, for a result nobody took
    _branch_ms: dict[str, int] = {}             # call id → how long its own run took
    _branch_slot: dict = {}                     # call id → its landing slot (a writing branch)
    _branch_subagent: set[str] = set()          # call ids whose branch runs a sub-agent
    _branches_stopped = False                   # Stop has cancelled this turn's branches (once)
    # Every valid `delegate` call starts its sub-agent HERE and returns at once (agent/background.py).
    # Reports are said at the top of a step; a reply with no call while any is busy waits instead
    # of ending; every way out cancels what is left (the `finally` below).
    def _bg_row_result(tc: ToolCall, result: dict) -> None:
        # A background call's row gets its ONE result when its sub-agent begins, or — cancelled
        # before it did — "stopped before it started". Said at start, "queued" or "started" would
        # stand on the row for good over a sub-agent that never ran.
        emit(ev.ToolCallResult(id=tc.id, tool=tc.name, ok=bool(result.get("ok")),
                               summary=_summarize(result, tc), result=result, ms=0))

    def _bg_row_waiting(tc: ToolCall, line: str) -> None:
        # Until then its row says what it waits for (its writers, a slot): with no word at all, a
        # call that had not begun read exactly like a running sub-agent. Never sent once it has
        # begun, and the row shows it only while the call has no result.
        emit(ev.ToolCallProgress(id=tc.id, tool=tc.name, text=line, waiting=True))

    def _bg_scope(text: str) -> list[str] | None:
        # Which repositories a task names — the engine's `repos_of`, read when a call starts.
        repos_of = getattr(registry.get("delegate"), "repos_of", None)
        return repos_of(text) if callable(repos_of) else None

    _background = (BackgroundDelegations(
        lambda tc: _dispatch(registry, tc, emit),
        # The server's slots less one for this orchestrator, which keeps calling while they run;
        # all of them when the sub-agents' model lives on another server or on a disjoint Slipstream
        # node (`background_width`).
        width=background_width(getattr(llm, "server", None),
                               getattr(registry.get("delegate"), "subagent_server", None),
                               orchestrator_model=getattr(llm, "model", "") or "",
                               subagent_model=getattr(registry.get("delegate"), "subagent_model", "") or ""),
        on_begin=_bg_row_result, on_never_began=_bg_row_result, on_wait=_bg_row_waiting,
        scope=_bg_scope)
        if registry.get("delegate") is not None else None)
    _bg_kinds: dict[str, str | None] = {}       # this turn's background calls → kind, at start
    _bg_said: dict[str, str] = {}               # this turn's background calls → status said
    _bg_titles: list[tuple[str, str]] = []      # …and (title, status) each, in the order started

    def _launch_branches(calls: list[ToolCall], kinds: dict[str, str]) -> None:
        """Say every call has started, in order, then launch their runs behind two gates; the rest
        wait their turn in the order asked. Calls that start a sub-agent run at most as many at once
        as the server has `parallel` slots for (`concurrent_budget`). Every other call (a read) holds no model slot: it waits on the disk or
        ripgrep, so it has a small bound of its own, READ_CALLS_AT_ONCE."""
        nonlocal _branches_stopped
        model_ids = {tc.id for tc in calls if _runs_a_subagent(tc, registry)}
        width = 1
        if model_ids:
            width, _ = concurrent_budget(getattr(llm, "server", None), len(model_ids), context_limit,
                                         model=getattr(llm, "model", "") or "")
        model_gate = asyncio.Semaphore(width)               # sub-agents: the server's slots
        read_gate = asyncio.Semaphore(READ_CALLS_AT_ONCE)   # everything else: its own small bound
        _branches_stopped = False
        _branch_subagent.clear()
        _branch_subagent.update(model_ids)
        # The calls that write on a branch of their own land in the order asked: one chain for the
        # turn, each such call handed its place in it (its slot) through its task's context.
        writers = [tc.id for tc in calls if kinds.get(tc.id) == "branch"]
        chain = LandingChain(len(writers)) if writers else None
        slots = {cid: chain.slot(i) for i, cid in enumerate(writers)} if chain else {}
        _branch_slot.clear()
        _branch_slot.update(slots)

        async def _one(tc: ToolCall) -> dict:
            gate = model_gate if tc.id in model_ids else read_gate
            slot = slots.get(tc.id)
            set_landing_slot(slot)          # likewise: None for a call that only reads
            try:
                await gate.acquire()
                held = [True]

                def _leave_gate() -> None:
                    if held[0]:
                        held[0] = False
                        gate.release()
                if slot is not None:
                    # A finished branch waiting its turn to land gives its place in the bound
                    # back: held, a slow first writer kept every later one from even starting.
                    slot.on_wait = _leave_gate
                try:
                    t0 = time.monotonic()
                    try:
                        return await _dispatch(registry, tc, emit)
                    finally:
                        _branch_ms[tc.id] = int((time.monotonic() - t0) * 1000)
                finally:
                    _leave_gate()
            finally:
                if slot is not None:
                    # Resolved however this branch ended — also when it never reached its runner
                    # (a bad argument, a cancel while it waited for the gate) — so no later branch
                    # waits for ever on it. The runner resolves it itself as soon as it has landed.
                    slot.done()

        for tc in calls:
            emit(ev.ToolCallStart(id=tc.id, tool=tc.name, args_raw=tc.arguments))
        for tc in calls:
            _branches[tc.id] = asyncio.create_task(_one(tc))
            _branch_tool[tc.id] = tc.name

    def _stop_branches() -> None:
        """Stop reaches every branch: the one being waited on and all still to come."""
        nonlocal _branches_stopped
        _branches_stopped = True        # once: a second cancel would cut short a branch's own cleanup
        for t in _branches.values():
            t.cancel()

    def _stopped_result(cid: str) -> dict:
        """The result of a branch Stop cancelled, or one the run left behind unfinished. A Stop that
        came while its work was landing let the landing finish (half a cherry-pick is worse than
        either outcome) — and then the result says what the landing did. "Stopped" alone, over work
        that is now on the person's branch, is a line that lies. So is "sub-task" over a read that
        started none. (A branch that HAD finished is not stopped at all: `_unread_result`.)"""
        slot = _branch_slot.pop(cid, None)
        text = getattr(slot, "stopped_text", None)
        if text:
            # What its runner recorded before the cancel went on: whether it had finished, what
            # the landing did, and where the work is — the same words as its row.
            out = {"ok": False, "error": text, "stopped": True}
            if getattr(slot, "branch", None) and slot.branch in text:
                out["branch"] = slot.branch
            return out
        said = BRANCH_STOPPED if cid in _branch_subagent else CALL_STOPPED
        return {"ok": False, "error": said, "stopped": True}

    async def _execute(tc: ToolCall) -> dict:
        """This call's result: its launched branch's when it has one, a background start for a
        delegate, else it runs now."""
        if tc.id in _bg_kinds:
            out = _background.start(tc, _bg_kinds[tc.id])
            _bg_said[tc.id] = out.get("status", "")
            _bg_titles.append((str(out.get("task") or ""), _bg_said[tc.id]))
            return out
        task = _branches.get(tc.id)
        if task is None:
            return await _dispatch(registry, tc, emit)
        # Still in `_branches` while it is waited on, so a run cancelled HERE cancels it too.
        while not task.done():
            if not _branches_stopped and should_stop and should_stop():
                _stop_branches()
            await asyncio.wait({task}, timeout=_BRANCH_POLL_S)
        _branches.pop(tc.id, None)
        if task.cancelled():
            return _stopped_result(tc.id)
        exc = task.exception()
        if exc is not None:          # _dispatch turns an Exception into a result; this is the rest
            return {"ok": False, "error": f"tool failed: {type(exc).__name__}: {exc}"}
        return task.result()

    def _unread_result(cid: str, task: asyncio.Task) -> dict:
        """A branch that finished, but whose result the run never took: its REAL result and `ok`,
        with the note under `unread`. A success shown as a failed step — or stored as one, so a
        later `recall` of the id finds only the note — would be a line that lies."""
        _branch_slot.pop(cid, None)
        result = task.result()
        if not isinstance(result, dict):
            result = {"ok": True, "result": result}
        result = {k: v for k, v in result.items() if k not in _PERSON_ONLY}
        return {**result, "unread": FINISHED_UNREAD}

    async def _drop_branches() -> None:
        """Cancel every branch no call has taken — the run is leaving the turn early (an abort,
        an exception, its own cancellation) — and wait for each to finish its cleanup. Each of
        them said it started (`_launch_branches`), so each is given its end too: a stopped result.
        Without it the step stayed `running` on screen for good. One that had already finished is
        given what it returned (`_unread_result`)."""
        left = list(_branches.items())
        _branches.clear()
        # Which had finished is read BEFORE the cancel: cancelling a done task is a no-op, so after
        # it a finished branch and a stopped one would look alike.
        finished = {cid for cid, t in left
                    if t.done() and not t.cancelled() and t.exception() is None}
        for _, t in left:
            t.cancel()
        if left:
            await asyncio.gather(*(t for _, t in left), return_exceptions=True)
        for cid, t in left:
            if cid in finished:
                out = _unread_result(cid, t)
                summary = FINISHED_UNREAD
            else:
                out = _stopped_result(cid)
                summary = out["error"]
            emit(ev.ToolCallResult(id=cid, tool=_branch_tool.get(cid, ""), ok=bool(out.get("ok")),
                                   summary=summary, result=out, ms=_branch_ms.pop(cid, 0) or 0))

    async def _fold(why: str, keep_turns: int = FOLD_KEEP_TURNS, min_gain: int = 0) -> bool:
        """Fold the run (_fold_run) and tell the person. True when it made the prompt smaller."""
        try:
            got = await _fold_run(messages, llm, _gate(), base=schema_tokens,
                                  calib=context_calibration(model), keep_turns=keep_turns,
                                  should_stop=should_stop, head=_fold_head, min_gain=min_gain,
                                  emit=emit)
        except Exception:
            got = None
        if got is None:
            return False
        before, after, by_model = got
        emit(ev.Notice(message=(
            f"🗜 {why}: condensed the earlier steps of this run into a handoff note, from about "
            f"{before:,} to {after:,} tokens"
            + ("" if by_model else " (a list of its steps: the model could not write the note)")
            + ". The work continues.")))
        return after < before

    async def _fold_overflow(exc: Exception, first: bool) -> bool:
        """The server refused the prompt as too long: fold, and True when the turn should be asked
        again. Twice at most per answered turn, the second keeping fewer turns. `first`: asked before
        the screenshot retry — which then gets the case where only the image tipped the prompt over,
        since dropping it costs nothing — and the rejection's window is learned here."""
        nonlocal context_limit, _overflow_folds, _last_fold_step
        text = str(exc)
        real = _window_from_error(text)
        if (isinstance(exc, ModelStalled) or _MEMORY_ERROR.search(text)
                or not (real or _CONTEXT_ERROR.search(text)) or _overflow_folds >= 2 or not _on("fold")):
            return False
        window = min(w for w in (real, context_limit) if w and w > 0) if (real or context_limit > 0) else 0
        if first and window and any(_is_image_message(m) for m in messages):
            text_only = [m for m in messages if not _is_image_message(m)]
            if ((_estimate_tokens(text_only) + schema_tokens) * context_calibration(model)
                    < _config.FOLD_RATIO * window):
                return False
        _overflow_folds += 1
        if real and real < context_limit:
            context_limit = real   # every gate in this run measures against it from now on
        _strip_images(messages)
        if not await _fold("The prompt no longer fit the model's context window",
                           keep_turns=FOLD_KEEP_TURNS if _overflow_folds == 1 else 2):
            return False
        _last_fold_step = _step
        if first and real and on_context_overflow is not None:
            try:
                await on_context_overflow(model, real)
            except Exception:
                pass
        return True

    # Everything from here to the end is one try: `after_run` fires in its `finally` on every way
    # out that returns — not when the run raises — and the held RunFinished is let through after it.
    _raised = False
    try:
        await hooks.fire("before_run", _turn_state(), messages, emit)
        for _step in itertools.count():
            if _capped and _step - _waits >= max_steps:
                break
            if recall_pending:
                _expose_recall()
            _refresh_schemas()
            if should_stop and should_stop():
                emit(ev.AssistantMessageComplete(content=STOPPED_MSG))
                emit(ev.RunFinished())
                return messages
            if _background is not None:
                for _rep in _background.take_finished():
                    _behave("subagent_report",
                            subagent_report_text(_rep, _background.running_lines()))
            if inbox is not None:
                # What an earlier step took has been in front of the model for a whole turn since:
                # answered, so a later failure of this run does not send it round again.
                inbox.settle()
                # What the person said meanwhile: their next message. Already in the conversation
                # (`user_said` wrote and showed it), so it is not said again — only shown to the model.
                for _said in inbox.take():
                    messages.append({"role": "user", "content": _person_said(_said)})
            # Compute the context estimate ONCE per turn (it walks the whole message list). Reuse it for
            # the meter, the compaction guard, and — unless a nudge/compaction mutates the list this turn
            # — the post-call calibration below. Negligible at 8k, real at ~100k+.
            _pre_est = _estimate_tokens(messages)
            _est_dirty = False
            _used = _calibrated_used(messages, schema_tokens, model, msg_tokens=_pre_est)
            _turn_bill = _bill(_pre_est)
            emit(ev.ContextUsage(used=_used, limit=context_limit, bill=_turn_bill, budget=_gate(), window=context_limit, peak=_peak))

            # Trim BEFORE considering a split. The order used to be the other way round, and it made the
            # compactor unreachable for exactly the runs it was written for: the split gate fired at
            # CONTEXT_SPLIT_RATIO (0.65) and returned, while the compactor sat below it behind its own
            # 0.75 gate, which a leaf could therefore never reach. Measured over six days: 27 splits,
            # 24.25 of 68.8 hours of generation inside delegations that ended in one, and not a single
            # leaf ever compacted.
            #
            # It is also the right order on its own terms. Trimming is cheap and recoverable — the full
            # text stays in recall_store and the model can fetch it back. Splitting is expensive and
            # lossy: the leaf's work is discarded, the task is re-planned, and the run starts again with
            # a shorter record of what it was doing. You try the cheap remedy first.
            _engage = 0.75
            if context_split_ratio:
                # Engage below the split, or the split still wins the race and nothing changes.
                _engage = min(0.75, max(0.15, context_split_ratio - 0.10))
            if _compact_run_messages(messages, _gate(), recall_store=recall_store,
                                     base=schema_tokens, calib=context_calibration(model), est=_pre_est,
                                     engage_at=_engage, depth=0.35 if _bundle == "large" else 0.05,
                                     resolvable=_carried_ids):
                if not recall_said and any(
                        'recall("' in m.get("content") for m in messages
                        if isinstance(m.get("content"), str)):
                    _expose_recall()
                _est_dirty = True
                _pre_est = _estimate_tokens(messages)
                _used = _calibrated_used(messages, schema_tokens, model, msg_tokens=_pre_est)
                _turn_bill = _bill(_pre_est)
                emit(ev.ContextUsage(used=_used, limit=context_limit,
                                     bill=_turn_bill, budget=_gate(), window=context_limit, peak=_peak))   # the bar shows what is left
                if not compacted_once and _on("compaction"):
                    compacted_once = True
                    emit(ev.Notice(message="🗜 Compressing older context to save space for the task."))
                    _behave("compaction")

            # Still near the window after trimming: fold. A leaf with a split armed splits before it
            # gets here (CONTEXT_SPLIT_RATIO is below FOLD_RATIO); every other run has no other way
            # out but the provider's rejection.
            if (_gate() > 0 and _used >= _config.FOLD_RATIO * _gate()
                    and _step - _last_fold_step >= 3 and _on("fold")):
                _last_fold_step = _step
                if await _fold("The context window was nearly full", min_gain=_gate() // 10):
                    _est_dirty = True
                    _pre_est = _estimate_tokens(messages)
                    _used = _calibrated_used(messages, schema_tokens, model, msg_tokens=_pre_est)
                    _turn_bill = _bill(_pre_est)
                    emit(ev.ContextUsage(used=_used, limit=context_limit, bill=_turn_bill,
                                         budget=_gate(), window=context_limit, peak=_peak))

            # Context-based decomposition, tested on the number AFTER trimming: a leaf that has already
            # done real work (≥1 tool turn) and is still over its share of the window after everything
            # trimmable has been trimmed is genuinely too big for one focused execution.
            if (context_split_ratio and tool_turns >= 1
                    and context_limit > 0 and _used > context_split_ratio * context_limit):
                emit(ev.Notice(message="🔀 This task needs more than one focused step — splitting it into subtasks."))
                emit(ev.AssistantMessageComplete(
                    content=f"{_config.SPLIT_SENTINEL} context budget reached — decompose the remaining work."))
                emit(ev.RunFinished())
                return messages
            # `_compact_run_messages` answers "did I trim anything", and that was all anyone asked. The
            # question that decides whether this run survives is a different one — is the prompt small
            # enough NOW — and when the bulk is something compaction may not touch (the task itself,
            # tool-call arguments, assistant turns) the answer is no and nothing said so. A run then grew
            # in silence until the provider refused it: one measured leaf compacted at call 43 and made
            # 164 more calls. Deliberately NOT a stop: a rejection is still how the real window gets
            # learned, and a leaf that can split has already done so at CONTEXT_SPLIT_RATIO above.
            if context_limit > 0 and not over_budget_warned and _on("over_budget"):
                _now = _calibrated_used(messages, schema_tokens, model,
                                        msg_tokens=(None if _est_dirty else _pre_est))
                if _now >= _config.COMPACT_FAILED_RATIO * context_limit:
                    over_budget_warned = True
                    emit(ev.Notice(message=(
                        f"📈 This task is using {_now:,} of its {context_limit:,}-token window and the "
                        f"parts that can be compressed already have been. If it stops here, it outgrew "
                        f"the window rather than failing at the work.")))
                    _behave("over_budget")

            # Before the turn: the behaviours on this hook (quiet_stretch, read_loop, …) see the
            # run's counters and may speak. The model has not been asked yet, so what they say is in
            # this turn's prompt — and the pre-call estimate no longer matches what is sent.
            _before_turn = len(messages)
            await hooks.fire("before_turn", _turn_state(), messages, emit)
            if len(messages) != _before_turn:
                _est_dirty = True

            _tc_delta_kw = {}
            if _supports_tool_call_delta(llm):
                def _on_tc_delta(index: int, cid: str, name: str, args_delta: str, reset: bool) -> None:
                    if _is_streaming_file_tool(name):
                        emit(ev.ToolCallDelta(
                            index=index, id=cid, tool=name, args_delta=args_delta, reset=reset,
                        ))
                _tc_delta_kw["on_tool_call_delta"] = _on_tc_delta

            async def _ask() -> AssistantTurn:
                return await llm.complete(
                    messages, _schemas,
                    on_token=lambda d: emit(ev.AssistantToken(delta=d)),
                    on_reasoning=lambda d: emit(ev.ReasoningToken(delta=d)),
                    should_stop=should_stop,
                    **_tc_delta_kw,
                )

            try:
                turn: AssistantTurn = await _ask()
            except Exception as exc:
                # The prompt no longer fits: fold and ask again, rather than end the run or retry the
                # same prompt minus a screenshot. That retry is how session d4f8842f ended — accepted
                # 407 tokens under the window, it answered with one sentence announcing the next edit,
                # and a reply without a call is a final answer.
                if await _fold_overflow(exc, first=True):
                    continue
                # A prompt with a screenshot can overflow / be rejected by the server.
                # Drop the image(s) and retry once as text before giving up. A stall is not a
                # rejection: the call already retried it, and the image is not why the model went quiet.
                if any(_is_image_message(m) for m in messages) and not isinstance(exc, ModelStalled):
                    _strip_images(messages)
                    _est_dirty = True  # stripped image content changes the estimate mid-turn
                    emit(ev.Notice(message=screenshot_dropped_notice(str(exc))))
                    # A rejection that names the real window is the calibration signal even when the
                    # text-only retry then succeeds — it used to be learned only if the retry failed too.
                    _real_first = _window_from_error(str(exc))
                    if _real_first and on_context_overflow is not None:
                        try:
                            await on_context_overflow(model, _real_first)
                        except Exception:
                            pass
                    try:
                        turn = await _ask()
                    except Exception as exc2:
                        exc = exc2
                    else:
                        exc = None
                if exc is not None and await _fold_overflow(exc, first=False):
                    continue
                if exc is not None:
                    # The server often TELLS us the real window in the rejection ("… exceeds the
                    # 38400-token context window"). That number is ground truth — better than anything we
                    # can detect, because a provider may report the architecture's ceiling for a model
                    # loaded with far less. Record it so the compaction gate is right from the next run,
                    # and say plainly what happened instead of a raw provider error.
                    real = _window_from_error(str(exc))
                    if real and on_context_overflow is not None:
                        try:
                            await on_context_overflow(model, real)
                        except Exception:
                            pass
                    if real and real < context_limit:
                        emit(ev.RunError(message=(
                            f"This model's context window is {real:,} tokens, but Glyph had been told it "
                            f"was {context_limit:,} — so it didn't compact in time. It now knows the real "
                            f"size and will compact earlier. Try again.")))
                    elif real:
                        emit(ev.RunError(message=(
                            f"The work outgrew this model's {real:,}-token window. That's rarely the "
                            f"conversation — it's usually a few large tool results (a big file read or "
                            f"command output) piling up in one run. Continue in a new session, split the "
                            f"task, or raise the model's context length.")))
                    else:
                        emit(ev.RunError(message=model_failure_message(exc, llm)))
                    return messages

            _overflow_folds = 0   # answered: a later overflow may fold again
            # Session token meter: count what this model call processed (prompt + completion).
            if turn.usage:
                # What was actually sent: a nudge or an image strip may have changed the list after the
                # pre-call estimate. Walked at most once, and shared by the bill and the calibration.
                _sent_est = _estimate_tokens(messages) if _est_dirty else _pre_est
                _turn_bill = _bill(_sent_est)
                emit(ev.TokenUsage(prompt=turn.usage.get("prompt", 0), completion=turn.usage.get("completion", 0)))
                # Ground truth from the local server: show the EXACT prompt size on the context bar,
                # and learn this model's char→token rate so the pre-call estimate + compaction gate
                # are accurate. `messages` here is still exactly what was sent (the assistant turn is
                # appended later), so the raw estimate lines up with prompt_tokens.
                # NOT turn.usage["prompt"] — that is the session meter, which sums every call a
                # retried turn made. The context bar and the calibration factor both ask how big the
                # prompt the model was given actually was, and that is one call's worth.
                prompt_toks = turn.usage.get("prompt_last", turn.usage.get("prompt", 0))
                # Everything below treats prompt_toks as the SERVER'S measurement. When the server
                # reported nothing it is Glyph's own estimate (llm.py marks it), and then the bar keeps
                # the pre-call estimate it already shows, nothing is learned from it, and turn_metric
                # does not record it as what the server said.
                _measured = bool(prompt_toks) and not turn.usage.get("estimated")
                if _measured:
                    _peak = max(_peak, int(prompt_toks))   # the meter's "peak": this run's largest prompt
                if not _measured and on_model_answered is not None and not answered_checked:
                    # The loaded-window probe does not need a measured prompt — it asks the provider
                    # what it is running. 0 says "no prompt size to offer as evidence".
                    answered_checked = True
                    try:
                        corrected = await on_model_answered(model, 0)
                    except Exception:
                        corrected = None
                    if corrected and corrected > context_limit:
                        emit(ev.Notice(message=(
                            f"↔ This model is loaded with {corrected:,} tokens, not the "
                            f"{context_limit:,} Glyph had been told. Using the real window.")))
                        context_limit = corrected
                if not _measured and record_turn is not None:
                    try:
                        await record_turn(model=model or "", context_limit=context_limit,
                                          estimate=_used, calib=context_calibration(model),
                                          prompt_tokens=None,
                                          completion_tokens=turn.usage.get("completion", 0),
                                          wait_ms=turn.usage.get("wait_ms", 0),
                                          gen_ms=turn.usage.get("gen_ms", 0),
                                          ttft_ms=turn.usage.get("ttft_ms"),
                                          bill=_turn_bill)
                    except Exception:
                        pass
                if _measured:
                    emit(ev.ContextUsage(used=prompt_toks, limit=context_limit, bill=_turn_bill, budget=_gate(), window=context_limit, peak=_peak))
                    # The model has now ANSWERED, which is the first moment a local provider can say
                    # what it is loaded with — before the first call there is nothing running to ask,
                    # and only the model card (the architecture's ceiling) can be read. So if a ceiling
                    # learned from an old rejection is sizing this run, take the one chance to check it
                    # against the process that is now up.
                    #
                    # A prompt this size having been accepted is separate evidence, but it cannot be
                    # relied on alone: compaction keeps prompts UNDER the window it was given, so a
                    # window that is too small suppresses the very proof that would disprove it.
                    if on_model_answered is not None and (not answered_checked
                                                          or prompt_toks > context_limit > 0):
                        answered_checked = True
                        try:
                            corrected = await on_model_answered(model, prompt_toks)
                        except Exception:
                            corrected = None
                        if corrected and corrected > context_limit:
                            emit(ev.Notice(message=(
                                f"↔ This model is loaded with {corrected:,} tokens, not the "
                                f"{context_limit:,} Glyph had been told. Using the real window.")))
                            context_limit = corrected
                            emit(ev.ContextUsage(used=prompt_toks, limit=context_limit,
                                                 bill=_turn_bill, budget=_gate(), window=context_limit, peak=_peak))
                    # Reuse the pre-call estimate when nothing mutated the message list this turn; the
                    # assistant turn is appended AFTER this block, so an untouched list is still exactly
                    # what was sent. Recompute only if a nudge/compaction/image-strip changed it.
                    # Record what this call cost, beside what Glyph believed it would. The pair is the
                    # point: `estimate` is the number the compaction gate and the split ratio are both
                    # measured against, and until it sits next to the server's own prompt_tokens in a
                    # durable row, "why did that run die" stays a reconstruction.
                    if record_turn is not None:
                        try:
                            await record_turn(model=model or "", context_limit=context_limit,
                                              estimate=_used, calib=context_calibration(model),
                                              prompt_tokens=prompt_toks,
                                              completion_tokens=turn.usage.get("completion", 0),
                                              wait_ms=turn.usage.get("wait_ms", 0),
                                              gen_ms=turn.usage.get("gen_ms", 0),
                                              ttft_ms=turn.usage.get("ttft_ms"),
                                              bill=_turn_bill)
                        except Exception:
                            pass   # measurement must never break the run it measures
                    raw = _sent_est + schema_tokens
                    factor = learn_calibration(prompt_toks, raw)
                    if factor is not None:
                        _CTX_CALIB[model] = factor
                        if persist_calib is not None and model:
                            try:
                                await persist_calib(model, factor)
                            except Exception:
                                pass  # persistence failure must not interrupt the run

            # Emit a Notice if the model's turn was detected as a loop and handled
            if getattr(turn, "looped", False):
                emit(ev.Notice(message="⚠️ The model was looping — retried / cut off."))

            # stop may have fired mid-generation — halt before acting on a partial turn
            if should_stop and should_stop():
                emit(ev.AssistantMessageComplete(content=STOPPED_MSG))
                emit(ev.RunFinished())
                return messages

            tool_calls = turn.tool_calls or extract_text_tool_calls(turn.content, registry)

            if not tool_calls:
                # Strict mode wraps a final answer as {"final": "…"} — surface just the text.
                turn.content = _unwrap_final(turn.content)
                if _background is not None and _background.busy():
                    # Not an ending: sub-agents are still out, or one finished during this reply.
                    # The text is said as an ordinary message; the run waits, and the next step
                    # says the report(s). Not judged, not unproductive, not a step.
                    if turn.content.strip():
                        emit(ev.AssistantMessageComplete(content=turn.content, reasoning=turn.reasoning))
                        messages.append({"role": "assistant", "content": turn.content})
                    await _background.wait_any(should_stop, also=inbox)
                    _waits += 1
                    continue
                # A turn with no tool call, about to be judged as a final answer.
                await hooks.fire("before_final_answer", _turn_state(), messages, emit)
                # ── Run-level unproductive-turn circuit-breaker (no-tool-call path) ──
                # Only count as unproductive if the turn has no final answer (empty content).
                # A turn with real content is a productive final answer and should not count.
                _empty_turn = not turn.content.strip()
                if _empty_turn:
                    unproductive += 1
                    emit(ev.LoopProgress(count=unproductive, limit=_config.LOOP_STOP))
                    if not loop_nudged and unproductive >= _config.LOOP_NUDGE and _on("deliberating"):
                        loop_nudged = True
                        _behave("deliberating", DELIBERATING)
                    if unproductive >= _config.LOOP_STOP:
                        if verifier is None:
                            emit(ev.Notice(message="⚠️ Stopped — a sub-task got stuck thinking without acting and was halted."))
                            emit(ev.AssistantMessageComplete(internal=True, content=(
                                _config.STUCK_SENTINEL
                                + f" I got stuck deliberating without acting for {unproductive} consecutive turns.")))
                            emit(ev.RunFinished())
                            return messages
                        else:
                            emit(ev.AssistantMessageComplete(content=(
                                STUCK_REPEATING_HEAD
                                + "This is NOT marked done; here's where I am: I was unable to take "
                                f"any concrete action for {unproductive} consecutive turns. "
                                "Please rephrase the task or try a different approach.")))
                            emit(ev.RunFinished())
                            return messages
                # ── end circuit-breaker (no-tool-call path) ───────────────────────────
                empty = not turn.content.strip()
                cut_off = turn.finish_reason == "length"
                # An empty turn is NOT a finished answer. The model either went quiet after
                # tool use, or was cut off mid-thinking — reasoning models (qwen3, …) can spend
                # their whole generation budget on chain-of-thought and emit no content at all.
                # Nudge once for a real answer instead of declaring "done".
                if (empty and not loop_nudged and empty_again.ready(real_turns)
                        and (did_tool or cut_off or turn.reasoning.strip()) and _on("no_final_answer")):
                    empty_again.fire(real_turns)
                    _behave("no_final_answer", no_final_answer_text(cut_off))
                    continue
                # What the reply claims, read in any language. Session 47fc… ended "Klaret … alt er
                # verificeret i browseren" from a run that had called no tool at all, so the model is
                # asked — only on a run with no tool call yet, the one case the branch below acts on.
                # It only REPORTS — the decision stays in the branch — and no answer means no
                # push-back, which is how this loop behaved before it existed. How a reply ENDS no
                # longer pushes anything: an offer, a question, a named next step or a trailing colon
                # is the answer (asked_permission, said_unfinished, promised_not_done and
                # dangling_colon were removed 2026-10-14/15).
                _ending = None
                if (not empty and not cut_off and push_when_asking and classify_ending is not None
                        and turn.content not in surfaced
                        and not _asks_to_proceed(turn.content)
                        and real_turns == 0 and claimed.ready(real_turns)):
                    try:
                        _ending = await classify_ending(turn.content)
                    except Exception:
                        _ending = None
                # It reports work done — changed, fixed, run, verified — in a run where no tool ran.
                # Observed: "Klaret. Fem procedurelle lag er nu erstattet … alt er verificeret i
                # browseren", zero tool calls. The verification gate below never saw it: it keys on what
                # changed on disk, and nothing had. Not emitted first, unlike the branches that follow:
                # this is the one ending where the reply itself is the thing that is not true.
                if (not empty and not cut_off and push_when_asking and real_turns == 0
                        and bool((_ending or {}).get("claims_work")) and claimed.ready(real_turns)
                        and _on("claimed_without_tool")):
                    claimed.fire(real_turns)
                    messages.append({"role": "assistant", "content": turn.content})
                    _behave("claimed_without_tool", CLAIMED_WITHOUT_TOOL)
                    continue
                # Cut off with something on the page. The branch above handles a turn that was cut off
                # while EMPTY; a truncated turn that did say something matched neither, so it surfaced
                # as the answer. Observed, in full: "Mit hackete beregning var dålig. Enkel, korrekt
                # mätning direkt från formlerna:" — then the run ended and the person typed "fortsæt".
                # No `did_tool` term: a truncated answer is incomplete whether or not a tool ran first,
                # and a first-turn answer cut mid-sentence is exactly as unfinished as a later one.
                if not empty and cut_off and cut_short.ready(real_turns) and _on("cut_off"):
                    cut_short.fire(real_turns)
                    messages.append({"role": "assistant", "content": turn.content})
                    _behave("cut_off", CUT_OFF)
                    continue
                # Verification gate: when a verifier is injected (top-level orchestrator run), an
                # artefact-producing run MUST pass an independent verifier before it surfaces —
                # ALWAYS, even if the model ran its own tests (self-testing doesn't bypass it).
                # Reject → fix-loop (cap); cap reached → escalate. Sub-agents pass verifier=None:
                # their report is the answer.
                if verify_before_done and (code_changed or docs_changed) and verifier is not None and not verifier_passed:
                    # What the run changed, and so what kind of check it needs, is decided here from
                    # its own writes — never left to the verifier to guess from "this workspace".
                    _changed = tuple(changed_paths)
                    _kind = deliverable_kind(_changed, code_changed=code_changed)
                    _overruled = False
                    _again = {}
                    if _kind == "document" and doc_ledger is not None:
                        # The reply answers the last round: its `C<n>: rebut — …` lines go to the
                        # re-check with the entries they dispute.
                        doc_ledger.attach_rebuttals(turn.content)
                        _again = {"recheck": doc_ledger}
                    # The reply being judged is not in `messages` yet; the verifier reads its claim
                    # off the last assistant message, which was the turn BEFORE it (verify bench
                    # 2026-11-15: an empty tool-call turn, so no false claim was ever shown).
                    _judged = ([*messages, {"role": "assistant", "content": turn.content}]
                               if turn.content.strip() else messages)
                    if verify_attempts >= verify_cap:
                        ok, feedback = False, _last_verifier_feedback
                    else:
                        verify_attempts += 1
                        emit(ev.Notice(message=f"🔍 Verifying (attempt {verify_attempts}/{verify_cap})…"))
                        ok, feedback = await verifier(_judged, task=task, changed=_changed, kind=_kind,
                                                      **_again)
                        # No verdict is not a rejection. A verifier that was stopped, crashed or
                        # outgrew its window said nothing about the work: it costs no attempt, the
                        # model is told nothing (there are no findings to fix), and the person
                        # decides — verify again, approve, or stop. Never surfaced as done.
                        while not ok and isinstance(feedback, NoVerdict):
                            verify_attempts -= 1
                            emit(ev.Notice(message="⚠️ " + feedback))
                            decision = "stop"
                            if on_verify_escalate is not None:
                                decision = await on_verify_escalate(feedback, incomplete=True)
                            if decision == "retry":
                                verify_attempts += 1
                                emit(ev.Notice(message="🔍 Verifying again…"))
                                ok, feedback = await verifier(_judged, task=task, changed=_changed,
                                                              kind=_kind, **_again)
                                continue
                            if decision == "override":
                                emit(ev.Notice(message=(
                                    "⚠️ Approved by you without a verdict — verification could not "
                                    "complete, so this work was not independently checked.")))
                                _overruled = True
                                break
                            emit(ev.AssistantMessageComplete(content=(
                                f"This is NOT verified. {feedback}"
                                + (f"\n\nWhat I reported, unchecked:\n\n{turn.content.strip()}"
                                   if turn.content.strip() else ""))))
                            emit(ev.RunFinished())
                            return messages
                        _last_verifier_feedback = feedback
                    _ledger_now = (getattr(feedback, "ledger", None)
                                   if _kind == "document" and not _overruled else None)
                    if _ledger_now is not None:
                        # A document's rounds are its own; they do not spend the code fix-loop's.
                        verify_attempts -= 1
                        doc_ledger = _ledger_now
                        fresh = doc_ledger.fresh_findings()
                        if fresh and doc_rounds < doc_round_cap:
                            doc_rounds += 1
                            _con = sum(c.status == "contradicted" for c in fresh)
                            emit(ev.Notice(message=(
                                f"🔍 Verification checked {len(doc_ledger.checked())} claims in the "
                                f"document: {_con} contradicted, {len(fresh) - _con} could not be "
                                f"checked — sent back to be fixed or rebutted (round "
                                f"{doc_rounds}/{doc_round_cap}).")))
                            _behave("verify_findings", verify_findings_text(doc_ledger.feedback_text(fresh)))
                            continue
                        if doc_ledger.contradicted():
                            disputed = doc_ledger.disputed_text()
                            decision = "stop"
                            if on_verify_escalate is not None:
                                decision = await on_verify_escalate(disputed)
                            if decision == "retry":
                                doc_round_cap += 1
                                doc_rounds += 1
                                emit(ev.Notice(message="🔁 One more round on the disputed claims."))
                                _behave("verify_findings", verify_findings_text(
                                    doc_ledger.feedback_text(doc_ledger.contradicted())))
                                continue
                            if decision == "override":
                                emit(ev.Notice(message=(
                                    "⚠️ Approved by you with claims the verifier holds contradicted:\n"
                                    + disputed)))
                                verifier_passed = True
                            else:
                                emit(ev.AssistantMessageComplete(content=(
                                    "This is NOT approved. " + disputed
                                    + (f"\n\nWhat I reported:\n\n{turn.content.strip()}"
                                       if turn.content.strip() else ""))))
                                emit(ev.RunFinished())
                                return messages
                        else:
                            verifier_passed = True
                            _gaps = doc_ledger.could_not_check()
                            if _gaps:
                                emit(ev.Notice(message=(
                                    "🔍 Approved, but verification could not check:\n"
                                    + "\n".join(doc_ledger.item(c) for c in _gaps))))
                    elif _overruled:
                        verifier_passed = True   # the person approved work nobody could judge
                    elif ok:
                        verifier_passed = True   # independently approved → fall through and surface
                    elif verify_attempts >= verify_cap:
                        # Couldn't auto-fix within the cap. Let the user grant more attempts ("Retry"),
                        # overrule ("Approve anyway"), or stop — the user has the final word.
                        decision = "stop"
                        if on_verify_escalate is not None:
                            decision = await on_verify_escalate(feedback)
                        if decision == "retry":
                            # Grant another batch of rounds and let the model keep fixing + re-verifying.
                            verify_cap += RETRY_GRANT
                            emit(ev.Notice(message=f"🔁 Retrying — {RETRY_GRANT} extra attempts."))
                            _behave("verify_rejected_retry", verify_rejected_retry_text(feedback))
                            continue
                        if decision == "override":
                            emit(ev.Notice(message="⚠️ Approved by user despite a REJECTED verdict in verification."))
                            verifier_passed = True   # user overrode → surface with caveats on record
                        else:
                            emit(ev.AssistantMessageComplete(content=(
                                "I could not get the work approved by the verifier after "
                                f"{verify_cap} attempts. Concrete findings:\n\n{feedback}\n\n"
                                "This is NOT marked as done — let me know if you want me to continue.")))
                            emit(ev.RunFinished())
                            return messages
                    else:
                        _behave("verify_rejected", verify_rejected_text(feedback))
                        continue
                if empty and not did_tool:
                    # No answer AND no work done. A SINGLE such turn → surface honestly (below) — that's
                    # intended + tested (test_empty_final_without_tools_is_not_nudged). But once the
                    # circuit-breaker is accumulating across REPEATED no-progress turns (unproductive > 1),
                    # keep going so it can nudge at LOOP_NUDGE and abort at LOOP_STOP.
                    if unproductive > 1:
                        continue
                    # No answer AND no work done — surface it honestly. The canned "Done …"
                    # below is only legitimate when the model actually did something via tools;
                    # using it here would persist a bogus turn that poisons the session history
                    # and makes every retry repeat the same empty answer.
                    emit(ev.AssistantMessageComplete(content=NO_RESPONSE_MSG,
                                                     reasoning=turn.reasoning))
                    emit(ev.RunFinished())
                    return messages
                # Anything the push-back above already surfaced is on the record. A model that answers
                # it by repeating itself, or by going quiet, must not put the same reply in front of the
                # person two to four times — nor replace a real report with the canned "Done".
                if surfaced and (not turn.content.strip() or turn.content in surfaced):
                    if inbox is not None:
                        inbox.settle()
                    emit(ev.RunFinished())
                    return messages
                content = turn.content if turn.content.strip() else EMPTY_DONE_MSG
                emit(ev.AssistantMessageComplete(content=content, reasoning=turn.reasoning))
                def _reset_verify_for_next_phase() -> None:
                    nonlocal verifier_passed, verify_attempts, verify_cap, _last_verifier_feedback
                    nonlocal doc_ledger, doc_rounds, doc_round_cap, code_changed, docs_changed
                    verifier_passed = False
                    verify_attempts = 0
                    verify_cap = VERIFY_CAP
                    _last_verifier_feedback = ""
                    doc_ledger = None
                    doc_rounds = 0
                    doc_round_cap = DOC_ROUND_CAP
                    code_changed = docs_changed = False
                    changed_paths.clear()

                if inbox is not None and inbox:
                    # The person spoke while this answer was written: it is not the last word.
                    # The top of the next step takes what they said. A verdict already given covers
                    # the work it saw; what is changed from here on is judged again with a fresh
                    # verification budget.
                    messages.append({"role": "assistant", "content": content})
                    if verifier_passed:
                        _reset_verify_for_next_phase()
                    continue
                if plan_continue is not None and not empty and did_tool and _on("plan_continue"):
                    try:
                        _next_ms = plan_continue()
                    except Exception:                      # noqa: BLE001 — never fail a finished turn
                        _next_ms = None
                    if _next_ms is not None:
                        _mid, _mtitle = _next_ms
                        if _mid != _plan_continue_state["milestone"]:
                            _plan_continue_state["milestone"] = _mid
                            _plan_continue_state["count"] = 0
                        if _plan_continue_state["count"] < 1:
                            _plan_continue_state["count"] += 1
                            messages.append({"role": "assistant", "content": content})
                            if verifier_passed:
                                _reset_verify_for_next_phase()
                            _behave("plan_continue", plan_continue_text(_mid, _mtitle))
                            continue
                if inbox is not None:
                    inbox.settle()
                emit(ev.RunFinished())
                return messages

            did_tool = True
            tool_turns += 1
            _any_real_dispatch = False  # tracks if ≥1 tool actually ran (not repeat-skipped) this turn
            # A model that wrote its call(s) as TEXT (turn.tool_calls empty → we promoted them)
            # works in a plain-text paradigm and typically does NOT understand OpenAI role:tool
            # result messages — so it never "sees" results and restarts every turn. Keep the whole
            # exchange as readable text for it; native tool-callers keep the structured format.
            # One delegate call carrying a list of tasks is several calls, split HERE — before the
            # reply is recorded — so history, concurrency and each sub-agent's thread see exactly
            # what they would had the model written one call per task (DelegateArgs.tasks).
            tool_calls = _split_delegate_lists(tool_calls)
            text_emitted = not turn.tool_calls
            if text_emitted:
                # This model can't do native tool-calling reliably — remember it so strict
                # (grammar-constrained) mode auto-engages for it on the next run.
                try:
                    from glyph.agent.constrained import note_text_toolcalls
                    note_text_toolcalls(model)
                except Exception:
                    pass
                # Normalise the call(s) into canonical Hermes <tool_call> text, so the whole
                # exchange (assistant <tool_call> → <tool_response> → …) matches what the model
                # is trained on and it stays on-pattern instead of re-narrating from scratch.
                call_text = "\n".join(
                    "<tool_call>\n"
                    + json.dumps({"name": t.name, "arguments": _safe_args(t.arguments)}, ensure_ascii=False)
                    + "\n</tool_call>"
                    for t in tool_calls)
                messages.append({"role": "assistant", "content": call_text})
            else:
                messages.append(_assistant_message(turn.content, tool_calls, turn.reasoning))
            _bg_kinds.clear()
            _bg_said.clear()
            _bg_titles.clear()
            _bg = [tc for tc in tool_calls if _background is not None and _takes_background(tc, registry)]
            if _bg:
                # Each background call's kind is decided ONCE, now, with the tree primed: whether a
                # writer may branch is a fact about the tree as it is when the call comes.
                _dt = registry.get("delegate")
                try:
                    if hasattr(_dt, "prime_turn"):
                        await _dt.prime_turn()
                    _bg_kinds.update({tc.id: _call_concurrency(tc, registry) for tc in _bg})
                finally:
                    if hasattr(_dt, "end_turn"):
                        _dt.end_turn()
            _rest = [tc for tc in tool_calls if tc.id not in _bg_kinds]
            _primed = await _prime_turn(_rest, registry, client_parallel(llm))
            try:
                _kinds = _concurrent_kinds(_rest, registry, seen, client_parallel(llm))
            finally:
                for _t in _primed:
                    _t.end_turn()
            if _kinds is not None:
                _launch_branches(_rest, _kinds)  # starts said in order now; each result below, in order
            # A call that queued this session's next run (`ends_turn_on_ok`) ends the turn after this
            # round: see `_close_handed_off_turn`.
            _handed_off = False
            _handed_note = ""
            for tc in tool_calls:
                # Normalise args so whitespace/key-order noise can't hide a repeat.
                norm = _norm_args(tc)
                sig = f"{tc.name}:{norm}"
                _act = _safe_args(tc.arguments).get("action") if tc.name == "browser" else None
                if tc.name == "browser":
                    # A read of the page after input is a look at a different page, not a repeat.
                    if _act in _BROWSER_NEW_DOCUMENT_ACTIONS:
                        sig += f"@page{page_version}"          # the same address again is still a repeat
                    else:
                        sig += f"@page{page_version}.{document_version}"
                # scroll/screenshot are stateful (see _is_repeatable): never skip or count them.
                # A delegate whose sub-agent still runs is answered `already_running` and starts
                # nothing; a model re-sending it to "check on it" is waiting, not looping — never
                # counted toward the repeat breaker, which would cancel the very sub-agent it polls.
                repeatable = _is_repeatable(tc) or (
                    tc.id in _bg_kinds and _background.is_running(tc))
                input_cap_hit = False
                failed_before = 0
                if tc.name == "browser":
                    _in = f"{tc.name}:{norm}"
                    if _act == "find":
                        # A find's answer is a fact about the page STATE it ran on: another document, a
                        # project change, or an input not sent on this page before. The same no-op key
                        # pressed again does not make the page a different one to look at.
                        if find_inputs_at != (document_version, world_version):
                            find_inputs, find_inputs_at = set(), (document_version, world_version)
                        _find_state = f"doc{document_version}.w{world_version}.in{len(find_inputs)}|{page_url}"
                        # find itself ignores case and runs of whitespace
                        _find_q = " ".join(str(_safe_args(tc.arguments).get("text") or "").lower().split())
                        _in = f"browser:find:{_find_q}@{_find_state}"
                    failed_before = browser_failed.get(_in, 0)
                    if repeatable or _act in _BROWSER_INPUT_ACTIONS:
                        # Input that advances the page is never skipped as a repeat, so the cap is what
                        # stops the same tab switch or click being sent for ever — while the code is
                        # unchanged. After a real change to the code, the same click is a re-test of the fix.
                        if same_input_wv.get(_in) != input_world:
                            same_input[_in] = 0
                            same_input_wv[_in] = input_world
                        same_input[_in] = same_input.get(_in, 0) + 1
                        input_cap_hit = same_input[_in] > _SAME_INPUT_MAX
                cacheable_read = _is_cacheable_read(tc)
                if repeatable:
                    consecutive = 0
                    prev_sig = None
                else:
                    # Change-aware: if the workspace advanced since this EXACT call last ran, it's a
                    # legitimate re-verify (build→edit→build), not a stuck repeat — drop its history so
                    # neither the total-repeat skip nor the consecutive circuit breaker counts it.
                    _prev_wv = seen_wv.get(sig)
                    if _prev_wv is not None and _prev_wv != world_version and last_bump_sig != sig:
                        seen[sig] = 0
                        if sig == prev_sig:
                            consecutive = 0
                    seen[sig] = seen.get(sig, 0) + 1
                    consecutive = consecutive + 1 if sig == prev_sig else 1
                    prev_sig = sig
                    seen_wv[sig] = world_version   # remember the world as of this occurrence

                # Hard abort only for NON-idempotent repeats (e.g. the same write/command in a
                # loop). Repeated reads are served from cache below and bounded by max_steps, so
                # they must never kill the task with the "stuck in a loop" message.
                if not repeatable and not cacheable_read and consecutive >= REPEAT_ABORT:
                    emit(ev.AssistantMessageComplete(content=STUCK_LOOP_MSG))
                    emit(ev.RunFinished())
                    return messages

                if tc.id not in _branches:      # a launched branch already said it started
                    emit(ev.ToolCallStart(id=tc.id, tool=tc.name, args_raw=tc.arguments))
                started = time.monotonic()
                if failed_before >= 3 and _on("browser_failed_thrice"):
                    # The page version moves with every successful input, so the ordinary repeat guard
                    # sees a call that failed, then a press that worked, then the same failing call as
                    # three different calls. The exact call failing a third time is the same mistake.
                    result = {"ok": False, "repeated": True, "error": BROWSER_FAILED_THRICE}
                    _behave("browser_failed_thrice", tokens=len(BROWSER_FAILED_THRICE) // 4)
                elif (_act == "find" and _find_q not in find_misses.get(_find_state, ())
                      and len(find_misses.get(_find_state, ())) >= _FIND_MISSES_PER_PAGE
                      and _on("find_miss_cap")):
                    result = {"ok": False, "repeated": True,
                              "error": find_miss_cap_text(len(find_misses[_find_state]))}
                    _behave("find_miss_cap", tokens=len(result["error"]) // 4)
                elif input_cap_hit and _on("same_input_cap"):
                    result = {"ok": False, "repeated": True,
                              "error": same_input_cap_text(_act or "input", _SAME_INPUT_MAX)}
                    _behave("same_input_cap", tokens=len(result["error"]) // 4)
                elif not repeatable and (consecutive >= REPEAT_NUDGE or seen[sig] >= REPEAT_TOTAL):
                    # the exact same call again (in a row, or repeatedly across the run).
                    if cacheable_read and sig in last_result and _on("cached_repeat_read"):
                        # Idempotent read (search / files list+read): the result is already earlier
                        # in the context, so DON'T re-append the whole thing (that bloats context and
                        # can overflow the window) — just a short pointer to where it is.
                        result = {"ok": True, "repeated_read": True, "note": CACHED_REPEAT_READ}
                        _behave("cached_repeat_read", tokens=len(CACHED_REPEAT_READ) // 4)
                        _any_real_dispatch = True  # cached read still returns useful data → counts as progress
                    elif _on("repeat_soft"):
                        # Inform-don't-block (the large bundle): a capable model repeating a call is
                        # usually re-verifying a fix, not stuck. Dispatch it anyway; nudge at most once
                        # so the context isn't spammed. The change-aware consecutive breaker above still
                        # hard-stops a genuine world-unchanged runaway.
                        if not repeat_soft_nudged:
                            repeat_soft_nudged = True
                            _behave("repeat_soft", REPEAT_SOFT)
                        result = await _execute(tc)
                        _any_real_dispatch = True
                        if cacheable_read and isinstance(result, dict) and result.get("ok"):
                            last_result[sig] = result
                    elif _on("repeat_skip"):
                        # don't re-run it; say so. `repeated` keeps the inline log compact; the
                        # model still gets `error`.
                        result = {"ok": False, "repeated": True, "error": REPEAT_SKIP}
                        _behave("repeat_skip", tokens=len(REPEAT_SKIP) // 4)
                    else:
                        # a bundle with neither repeat guard: the call simply runs
                        result = await _execute(tc)
                        _any_real_dispatch = True
                        if cacheable_read and isinstance(result, dict) and result.get("ok"):
                            last_result[sig] = result
                else:
                    result = await _execute(tc)
                    _any_real_dispatch = True
                    if cacheable_read and isinstance(result, dict) and result.get("ok"):
                        last_result[sig] = result
                if tc.id in _bg_kinds:
                    if tc.id not in _bg_said:       # answered without starting: a repeat skipped
                        _bg_titles.append((task_title(tc), NOT_STARTED_REPEAT))
                    if tc.id == next(reversed(_bg_kinds)) and isinstance(result, dict):
                        # The reply's last background call says what all of them became — whether
                        # it ran or not.
                        result["sub_agents"] = sub_agents_line(_bg_titles)
                # Verify-gate tracking: only count calls that actually ran (not repeat-skips).
                _mutated_now = False   # did THIS successful call change the workspace? → advance world_version
                _moves_input = False   # did it change the CODE? → a repeated click is a re-test again
                if isinstance(result, dict) and not result.get("repeated"):
                    if tc.name == "files" and result.get("ok"):
                        a = _safe_args(tc.arguments)
                        if a.get("action") in ("write", "append", "edit"):
                            _wrote = str(result.get("path") or a.get("path") or "")
                            if _wrote and _wrote not in changed_paths:
                                changed_paths.append(_wrote)
                            if _is_doc_file(a.get("path", "")):
                                docs_changed = True
                            else:
                                code_changed = True
                                _moves_input = not result.get("unchanged")
                                if _moves_input:
                                    input_reopened.clear()
                            _mutated_now = True
                    elif _mcp_writes_to_project(tc.name, tc.arguments) and result.get("ok"):
                        # Work done THROUGH an MCP server is still work. Without this the world never
                        # advanced in a Fennara-driven Godot project, so failure counts never decayed
                        # and a progressing run was halted for repeating itself.
                        code_changed = True
                        _mutated_now = True
                        _moves_input = sig not in input_reopened
                        input_reopened.add(sig)
                    elif tc.name in ("image", "video") and result.get("ok"):
                        # A generated image is a file the run made (spec §7.4). Work is recognised by tool
                        # NAME, so without this an image-only task never advanced the world, tripped the
                        # "nothing changed on disk" notice, and skipped the verifier — the same trap as
                        # MCP work that was invisible to the loop.
                        code_changed = True
                        _mutated_now = True
                    elif (tc.name == "browser" and result.get("ok")
                          and _act in _BROWSER_INPUT_ACTIONS):
                        page_version += 1     # the page changed under the person using it — not the workspace
                        if find_inputs_at != (document_version, world_version):
                            find_inputs, find_inputs_at = set(), (document_version, world_version)
                        find_inputs.add(f"{tc.name}:{norm}")   # an input already sent on this page does not move it
                    elif tc.name == "browser" and result.get("ok") and _act in _BROWSER_NEW_DOCUMENT_ACTIONS:
                        document_version += 1  # another document: what was found or saved before was elsewhere
                    elif tc.name == "shell":
                        cmd = _safe_args(tc.arguments).get("command", "")
                        if _mutates_files(cmd):
                            code_changed = True  # e.g. removed files via `rm`, installed deps
                            if result.get("ok") and result.get("exit_code") in (0, None):
                                _mutated_now = True  # only a SUCCESSFUL mutation advances the world
                                _shape = "shape:" + _command_shape(cmd)
                                _moves_input = (_shape not in input_reopened
                                                or (sig not in input_reopened and _names_code_file(cmd)))
                                input_reopened.update((_shape, sig))
                        elif result.get("ok") and result.get("exit_code") in (0, None):
                            # Polling a long-running background job (e.g. `sleep 175; tail -1 job.log`)
                            # repeats the exact same read-only shell command while external state moves.
                            # Changing stdout/stderr proves real progress, not a stuck loop — reset the
                            # repeat counters for this command so REPEAT_ABORT only triggers once output
                            # actually stalls.
                            _out = (str(result.get("stdout") or ""), str(result.get("stderr") or ""))
                            _prev_out = last_shell_output.get(sig)
                            last_shell_output[sig] = _out
                            if _prev_out is not None and _out != _prev_out:
                                if sig == prev_sig:
                                    consecutive = 1
                                seen[sig] = 1
                if changes is not None and code_changed:
                    changes["code"] = True
                if _mutated_now:
                    world_version += 1   # the workspace changed → later identical calls are re-verifies
                    quiet_since = real_turns   # and the quiet stretch starts again from here
                    last_bump_sig = sig  # remember WHO bumped it — a call must not reset its own counter
                if _moves_input:
                    input_world += 1
                if (tc.name == "browser" and isinstance(result, dict) and not result.get("repeated")
                        and result.get("ok") and (_act in _BROWSER_INPUT_ACTIONS or _act in _BROWSER_NEW_DOCUMENT_ACTIONS)):
                    # not view_image/download: their url is the file's
                    page_url = str(result.get("new_url") or result.get("url") or page_url)
                if _act == "find" and isinstance(result, dict) and not result.get("repeated"):
                    if result.get("ok"):
                        find_misses.pop(_find_state, None)          # a hit: the model is finding things here
                    elif result.get("action_done") == "find" and result.get("count") == 0:
                        find_misses.setdefault(_find_state, set()).add(_find_q)
                # No-progress detector: track coarse-fingerprint failures and nudge/stop when
                # the model keeps hammering the same failing action without changing strategy.
                # A branch Stop cancelled did not try and fail — counted, three stopped delegates
                # read as one action failing three times and the run ended `stuck`, not stopped.
                # Nor did it succeed, so it clears nothing either. A stopped call, sub-agent or
                # read, did not try and fail: every stopped result carries `stopped`.
                if isinstance(result, dict) and not result.get("stopped"):
                    _failed = (
                        not result.get("repeated")
                        and (result.get("ok") is False
                             or (tc.name in ("shell", "command", "bash")
                                 and result.get("exit_code") not in (0, None)))
                    )
                    if _failed and tc.name == "browser":
                        browser_failed[_in] = browser_failed.get(_in, 0) + 1
                    if not _failed and not result.get("repeated"):
                        # A call that now works clears its own bucket: the model corrected it. This was
                        # browser-only, so the only way down for a shell or MCP bucket was a
                        # world_version bump — which a LOCAL file mutation gives and a command that
                        # changed a remote host does not. The counter could then only rise, and a run
                        # interleaving successes with failures over ssh was halted while it worked
                        # (observed 2026-09-19, session be8e7f46).
                        _ok_fp = coarse_fingerprint(tc.name, tc.arguments)
                        coarse_fail.pop(_ok_fp, None)
                        noprogress_nudged.discard(_ok_fp)
                    # A find that ran and found nothing is an answer about this page, not an attempt that
                    # failed: seven different words on seven pages are not one action repeated, so a miss
                    # never halts the run. The same phrase on an unchanged page state is refused after 3
                    # (browser_failed, keyed by that state), and more than _FIND_MISSES_PER_PAGE different
                    # phrases on one are refused too. A find that could not run (no text, no page) has no
                    # count and still counts here.
                    _find_miss = (tc.name == "browser" and result.get("action_done") == "find"
                                  and result.get("count") == 0)
                    # The shell's equivalent of a find that matched nothing: `grep` exits 1 when the
                    # log did not contain the string, `dpkg -l | grep pkg` when the package is not
                    # installed. That is the probe answering, and counting it as a failed attempt put
                    # ordinary diagnosis into the stuck counter (observed 2026-09-19, session
                    # be8e7f46). It stays `_failed`, exactly as a find miss does, so that a fruitless
                    # probe does not CLEAR a real failure either — it is simply not counted.
                    _probe_answer = (tc.name in ("shell", "command", "bash")
                                     and _is_probe_answer(tc.arguments, result.get("exit_code")))
                    if _failed and not _find_miss and not _probe_answer:
                        _fp = coarse_fingerprint(tc.name, tc.arguments)
                        # Change-aware: progress was made (the workspace advanced) since this fingerprint
                        # last failed → decay its count so genuinely DIFFERENT errors don't accumulate.
                        if _fp in coarse_fail_wv and coarse_fail_wv[_fp] != world_version:
                            coarse_fail[_fp] = 0
                            noprogress_nudged.discard(_fp)
                        coarse_fail[_fp] = coarse_fail.get(_fp, 0) + 1
                        coarse_fail_wv[_fp] = world_version
                        _n = coarse_fail[_fp]
                        if _n >= _config.NOPROGRESS_STOP:
                            # Still failing after STOP attempts — the run is genuinely stuck; stop it.
                            ms_pre = _branch_ms.pop(tc.id, None)
                            if ms_pre is None:
                                ms_pre = int((time.monotonic() - started) * 1000)
                            image_b64_pre = result.pop("screenshot_b64", None)
                            result.pop("preview_b64", None)   # never into a stored result (spec §7.2)
                            result.pop("has_video", None)
                            result.pop("_video_copy", None)
                            summary_pre = _summarize(result, tc)
                            recall_store[tc.id] = {"summary": summary_pre, "result": result}
                            emit(ev.ToolCallResult(
                                id=tc.id, tool=tc.name, ok=False,
                                summary=summary_pre, result=result, ms=ms_pre,
                            ))
                            if text_emitted:
                                messages.append({"role": "user", "content": (
                                    f'<tool_response id="{tc.id}">\n'
                                    + json.dumps({"name": tc.name, "content": result}, ensure_ascii=False)
                                    + "\n</tool_response>")})
                            else:
                                messages.append(
                                    {"role": "tool", "tool_call_id": tc.id,
                                     "content": json.dumps(result, ensure_ascii=False)})
                            # Its result is in, like every other one: the hook sees it before the
                            # run stops, so a behaviour on after_tool_result misses no result.
                            await hooks.fire("after_tool_result", _turn_state(), messages, emit)
                            emit(ev.Notice(message=f"⚠️ Stopped — a sub-task got stuck repeating '{_fp}' without progress and was halted."))
                            emit(ev.AssistantMessageComplete(internal=True, content=(
                                _config.STUCK_SENTINEL
                                + f" I got stuck on '{_fp}' after {_n} attempts without progress and stopped.")))
                            emit(ev.RunFinished())
                            return messages
                        elif (_n == _config.NOPROGRESS_NUDGE and _fp not in noprogress_nudged
                              and _on("no_progress")):
                            # Hit the nudge threshold for this fp — inject ONE nudge message.
                            noprogress_nudged.add(_fp)
                            _behave("no_progress", no_progress_text(_fp, _n))
                if (isinstance(result, dict) and result.get("ok")
                        and result.get("end_turn", True)
                        and getattr(registry.get(tc.name), "ends_turn_on_ok", False)):
                    _handed_off = True
                    _handed_note = str(result.get("note") or "")
                ms = _branch_ms.pop(tc.id, None)
                if ms is None:
                    ms = int((time.monotonic() - started) * 1000)
                # Pull any screenshot out before logging/feeding back — the base64 is
                # huge, so it never enters the event or the text tool result; it's
                # attached as a separate image message for vision models instead.
                image_b64 = result.pop("screenshot_b64", None) if isinstance(result, dict) else None
                # `preview_b64` is for the PERSON only (spec §7.2): a generated image must always reach
                # them, but a model without vision fails on an image — and on this machine MLX vision has
                # crashed the model process. It rides the same Screenshot event, which the engine saves
                # under the call's id, so it survives a reload with no new code.
                preview_b64 = result.pop("preview_b64", None) if isinstance(result, dict) else None
                # A video's player is the person's too: the flag rides the event; the session copy is
                # already where the row's player reads it, and its path is nothing the model can use.
                has_video = bool(result.pop("has_video", False)) if isinstance(result, dict) else False
                if isinstance(result, dict):
                    result.pop("_video_copy", None)
                shown_b64 = image_b64 or preview_b64
                summary = _summarize(result, tc)
                if shown_b64:
                    summary = f"📷 {summary}"  # show the user that an image came with this step
                    # Surface it to the USER (over the websocket only — not the context).
                    emit(ev.Screenshot(b64=shown_b64, caption=summary))
                # Spill the full result to the recall store so compaction can later replace this
                # message with a headline + recall id without losing the detail.
                recall_store[tc.id] = {"summary": summary, "result": result}
                if _bg_said.get(tc.id) in ("started", "queued", "waiting"):
                    pass    # its row's one result comes when its sub-agent begins (_bg_row_result)
                else:
                    emit(ev.ToolCallResult(
                        id=tc.id, tool=tc.name, ok=bool(result.get("ok")),
                        summary=summary, result=result, ms=ms, has_screenshot=bool(shown_b64),
                        has_video=has_video,
                    ))
                if text_emitted:
                    # Feed the result back in the Hermes <tool_response> format these text-paradigm
                    # models are TRAINED on: a role:tool message would
                    # be invisible to them, so use a readable turn carrying the exact tags + shape.
                    # The id="…" lets compaction leave a recall handle (see _compact_run_messages).
                    _raw = json.dumps({"name": tc.name, "content": result}, ensure_ascii=False)
                    body = _cap_result_payload(_raw, tc.id, _gate(), summary)
                    messages.append({"role": "user", "content": (
                        f'<tool_response id="{tc.id}">\n' + body + "\n</tool_response>")})
                else:
                    # The characters the result holds, not their escapes: a model shown `tændte`
                    # and `🟡` copies them into its own edits, and on 24/10 a Python edit
                    # carrying that surrogate pair emptied a file no repository could give back.
                    _raw = json.dumps(result, ensure_ascii=False)
                    body = _cap_result_payload(_raw, tc.id, _gate(), summary)
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": body})
                if body is not _raw and not recall_said:
                    recall_pending = True       # cut to a recall id: expose recall before the next turn
                if image_b64:
                    # Keep only the most recent screenshot: multiple images quickly blow
                    # the context window, and many servers can't truncate image prompts.
                    _strip_images(messages)
                    messages.append({"role": "user", "content": [
                        {"type": "text",
                        # Not "the current page": this same path carries a Godot scene render from
                        # Fennara's `screenshot_scene` and a simulator frame, not only a browser page.
                        # The sentence is what the model reads beside the image, so it must not name a
                        # surface the image did not come from.
                         "text": "Screenshot from the tool you just called — use the image to answer:"},
                        {"type": "image_url",
                         "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
                    ]})
                await hooks.fire("after_tool_result", _turn_state(), messages, emit)
            await _drop_branches()   # none is left unless a call was never taken — never let one run on
            if _handed_off:
                _behave("handed_off", HANDED_OFF)
                await _close_handed_off_turn(messages, llm, emit, should_stop, note=_handed_note)
                emit(ev.RunFinished())
                return messages
            if (_background is not None and tool_calls
                    and all(_bg_said.get(tc.id) == "already_running" for tc in tool_calls)):
                # Every call only asked after a sub-agent that is still running: a wait, not work.
                await _background.wait_any(should_stop, also=inbox)
                _waits += 1

            # ── Unproductive counter: reset on real dispatch, increment on all-repeat-skipped ──
            if _any_real_dispatch:
                real_turns += 1   # what the push-back guards below count as "it has done more work"
                unproductive = 0
                loop_nudged = False
                emit(ev.LoopProgress(count=0, limit=_config.LOOP_STOP))
            else:
                # All tool calls were repeat-skipped → no real work happened this turn
                unproductive += 1
                emit(ev.LoopProgress(count=unproductive, limit=_config.LOOP_STOP))
                if not loop_nudged and unproductive >= _config.LOOP_NUDGE and _on("deliberating"):
                    loop_nudged = True
                    _behave("deliberating", DELIBERATING)
                if unproductive >= _config.LOOP_STOP:
                    if verifier is None:
                        emit(ev.Notice(message="⚠️ Stopped — a sub-task got stuck in a repeat loop and was halted."))
                        emit(ev.AssistantMessageComplete(internal=True, content=(
                            _config.STUCK_SENTINEL
                            + f" I got stuck in a repeat loop for {unproductive} consecutive turns.")))
                        emit(ev.RunFinished())
                        return messages
                    else:
                        emit(ev.AssistantMessageComplete(content=(
                            STUCK_REPEATING_HEAD
                            + "This is NOT marked done; here's where I am: I made no new progress "
                            f"for {unproductive} consecutive turns. Please rephrase the task.")))
                        emit(ev.RunFinished())
                        return messages
            # ── end unproductive counter ───────────────────────────────────────────────

        # only reachable when a finite cap was set (unlimited runs exit via return above)
        emit(ev.RunError(message=f"reached max steps ({max_steps}) without finishing"))
        return messages
    except BaseException:
        _raised = True
        raise
    finally:
        # A run that leaves mid-turn (an abort's return, an exception, its own cancellation) takes
        # its launched branches with it: a sub-agent of a finished run must not keep working.
        await _drop_branches()
        if _background is not None:
            await _background.cancel_all()
        try:
            if not _raised:
                await hooks.fire("after_run", _turn_state(), messages, emit)
        finally:
            emit.release()
