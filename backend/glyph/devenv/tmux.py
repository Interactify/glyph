"""tmux argv, and nothing else. Kept free of I/O so the shapes can be asserted without tmux
installed — plus one skip-if-missing test that proves tmux agrees with them."""
from __future__ import annotations

import shlex

SESSION_PREFIX = "glyph-"


def session_name(project_id: str) -> str:
    """The session name IS the ownership record: `glyph-*` was started by us, anything else is not."""
    return f"{SESSION_PREFIX}{project_id}"


def service_command(service) -> str:
    """What the tmux window runs. An in-container service execs in; `-it` gives it the TTY the watch
    process expects, which tmux provides. `shlex.quote` on the start command guarantees a single
    quote inside it cannot terminate the outer quoting early."""
    if service.where == "in-container" and service.container:
        return f"docker exec -it {service.container} sh -lc {shlex.quote(service.start)}"
    return service.start


def window_argv(session: str, window: str, command: str) -> list[str]:
    return ["tmux", "new-window", "-d", "-t", session, "-n", window, command]


def new_session_argv(session: str, window: str, command: str) -> list[str]:
    return ["tmux", "new-session", "-d", "-s", session, "-n", window, command]


def capture_argv(session: str, window: str) -> list[str]:
    return ["tmux", "capture-pane", "-p", "-t", f"{session}:{window}"]


def history_argv(session: str, window: str, lines: int = 2000) -> list[str]:
    """Like `capture_argv` but reaches into the scrollback.

    Deliberately a SECOND function rather than a parameter on `capture_argv`: readiness
    (`ready.check_ready`'s `log` kind) matches against the visible pane and would change meaning if
    it suddenly saw thousands of historical lines, including output from a previous run."""
    return ["tmux", "capture-pane", "-p", "-S", f"-{int(lines)}", "-t", f"{session}:{window}"]


def list_windows_argv(session: str) -> list[str]:
    """Every window in the session, as `name<TAB>id`.

    A window NAME is not always addressable. tmux's target grammar is `session:window.pane` and it
    splits on the FIRST dot, so `glyph-p1:acme.example/dev` asks for window `acme`, pane
    `com/dev` and answers `can't find pane: com/dev` — measured against tmux 3.7c on a window
    created with exactly that name. `resolve_project_plan` produces exactly that name on the real
    four-repo Acme project. A window ID (`@3`) has no grammar to be misread by, and
    `session:@3` captures the same pane, so a reader holding the id can address any window whatever
    it is called."""
    return ["tmux", "list-windows", "-t", session, "-F", "#{window_name}\t#{window_id}"]


def parse_windows(stdout: str) -> dict[str, str]:
    """`name -> window id`. Split on the LAST tab: an id never contains one and a window name is
    free text. First occurrence wins, which is the lowest window index — names are qualified
    precisely so two repos' `dev` windows cannot collide, and if one ever did, the lower index is
    the window that has been running."""
    out: dict[str, str] = {}
    for line in (stdout or "").splitlines():
        name, sep, wid = line.rpartition("\t")
        if sep and name and wid.startswith("@"):
            out.setdefault(name, wid)
    return out


def kill_argv(session: str) -> list[str]:
    return ["tmux", "kill-session", "-t", session]


def kill_window_argv(session: str, window: str) -> list[str]:
    """Kill ONE window. `window` must be what `runner.window_target` resolved — an id (`@3`) for any
    name tmux's `session:window.pane` grammar could misread, which is every name with a dot in it."""
    return ["tmux", "kill-window", "-t", f"{session}:{window}"]


def list_sessions_argv() -> list[str]:
    return ["tmux", "list-sessions", "-F", "#{session_name}"]


def parse_sessions(stdout: str) -> list[str]:
    """Only ours. `list-sessions -F` prints one name per line; the plain format prints
    "name: 2 windows", so take everything before the first colon either way."""
    out = []
    for line in (stdout or "").splitlines():
        name = line.split(":", 1)[0].strip()
        if name.startswith(SESSION_PREFIX):
            out.append(name)
    return out
