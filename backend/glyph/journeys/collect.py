"""Per-part output, timestamped, so a journey can say WHEN each service saw something.

Nothing in Glyph stored this before. `start_environment` records `log_path=None`, the tmux pane is
the only store, `stop_environment` kills it first, and a compose service has no pane at all. Every
one of those is a way for a part to look silent when it was merely unread — and downstream, in
`carrier.py`, silent-because-unread is indistinguishable from silent-because-nothing-happened. So
this layer either produces output or RAISES; it never returns an empty list to mean "could not".

The injected `run_command` raises only on a SPAWN failure, so the raise has to be built here for
everything else it drops — see `CouldNotRead` for the three. What is left after them is one genuine
state and not an ambiguity: a host window that exists, was read, and has printed nothing yet."""
from __future__ import annotations

import time
from dataclasses import dataclass

from glyph.devenv import tmux
# Re-exported deliberately: the argv lives beside `capture_argv` because that is where a reader
# looking for tmux shapes will go, but every consumer of it is a collector concern.
from glyph.devenv.tmux import history_argv  # noqa: F401
from glyph.improve.sources import TimedOut

__all__ = ["CouldNotRead", "Observation", "collect", "merge", "history_argv"]


class CouldNotRead(RuntimeError):
    """A part's output was not READ — as distinct from a part that had nothing to say.

    `run_command` (`server.py:2041`) raises by itself on a spawn failure and on nothing else, which
    leaves three failures it hands back looking exactly like success:

    * a read KILLED for exceeding its timeout — `TimedOut` is a `str` subclass that IS empty
      (`sources.py:340`), deliberately, so that its ~forty callers written against `-> str` do not
      change behaviour. Asking is this caller's job. Read from that file, not run against a real
      timeout;
    * a host part with no tmux window to read — `capture-pane` prints nothing on stdout and exits
      1, and the contract carries neither the code nor the stderr. Measured against tmux 3.7c;
    * a compose read that produced nothing at all — same shape, same silence. Measured against the
      real Acme stack.

    Everything downstream reads an absent line as evidence of absence, so this is raised rather
    than reported: a journey that could not look is `unverifiable`, never a pass."""

    def __init__(self, part: str, reason: str):
        super().__init__(f"{part}: {reason}" if part else reason)
        self.part = part
        self.reason = reason


@dataclass(frozen=True)
class Observation:
    part: str
    at: float          # unix seconds
    line: str


def _parse_docker_stamp(line: str, fallback: float) -> tuple[float, str]:
    """`docker compose logs --timestamps` prefixes RFC3339Nano. Keep the real clock when present —
    it is the only true per-line time we ever get, and `within:` assertions are only as good as it."""
    head, sep, rest = line.partition(" ")
    if not sep or "T" not in head:
        return fallback, line
    try:
        from datetime import datetime
        stamp = head.replace("Z", "+00:00")
        if "." in stamp:                       # trim nanoseconds to microseconds
            base, _, frac = stamp.partition(".")
            digits = "".join(c for c in frac if c.isdigit())[:6]
            tz = frac[len(digits):].lstrip("0123456789")
            stamp = f"{base}.{digits}{tz or '+00:00'}"
        return datetime.fromisoformat(stamp).timestamp(), rest
    except Exception:
        return fallback, line


def _compose_target(service) -> str:
    """The name DOCKER knows this service by — the one place a qualified service name is taken
    apart again.

    `resolve_project_plan` renames every service to `<part>/<service>` on a multi-part project
    (plan.py:177-207) and nothing downstream splits that back: it is the identity the tmux window,
    the process row and the output route all share, so `Observation.part` keeps it whole. docker
    knows nothing of it. `docker compose logs acme-api/redis` answers `no such service` on
    stderr and exits 1 — and since the run_command contract drops both, the part simply comes back
    silent. Measured: every compose part of the real four-repo Acme project did."""
    if service.container:
        return service.container
    prefix = f"{service.part}/" if service.part else ""
    name = service.name
    return name[len(prefix):] if prefix and name.startswith(prefix) else name


async def _read_one(service, *, run_command, session: str, now: float,
                    windows: dict[str, str]) -> list[Observation]:
    if service.where == "compose":
        target = _compose_target(service)
        # `--no-log-prefix` is load-bearing, not tidiness. Without it docker writes the container
        # name first — `acme-mysql  | 2026-08-28T11:22:01.632651754Z ...`, measured against
        # the real stack — so `--timestamps`' clock is no longer at the head of the line, every line
        # falls back to the sample time, and `within:` quietly measures nothing. We ask for one
        # service at a time, so the prefix identifies nothing we did not already know.
        raw = await run_command(
            ["docker", "compose", "logs", "--no-color", "--no-log-prefix", "--timestamps",
             "--tail", "2000", target],
            service.root or ".")
        if isinstance(raw, TimedOut):
            raise CouldNotRead(service.name, "`docker compose logs` was killed for exceeding its timeout")
        out = []
        for ln in (raw or "").splitlines():
            if not ln.strip():
                continue
            at, text = _parse_docker_stamp(ln.strip(), now)
            out.append(Observation(part=service.name, at=at, line=text))
        if not out:
            # Zero lines is a FAILED READ on this branch, not a quiet service — the one asymmetry
            # with tmux below, and it is earned. `--tail 2000` replays the container's STORED
            # history rather than only what is new, so a compose service that has ever written a
            # byte has lines to give: the real Acme stack's four returned 407, 81, 509 and
            # 2000. Both failures I could reproduce return exactly zero bytes with the reason on
            # stderr, which the contract discards — a root with no compose file ("no configuration
            # file provided", exit 1) and a name docker does not know ("no such service", exit 1).
            # There is no cheap positive proof of existence to lean on the way `windows` is below,
            # so absence of output is the proof we have. The cost is a container that has genuinely
            # never printed anything, which makes the journey unverifiable rather than wrong — the
            # direction this whole layer chooses.
            raise CouldNotRead(service.name, f"`docker compose logs` printed nothing for {target!r}")
        return out
    # By WINDOW ID, never by name. tmux target grammar is `session:window.pane`, split on the FIRST
    # dot, so `glyph-p1:acme.example/dev` reads as pane `com/dev` and answers `can't find pane`
    # — and `acme.example/dev` is a real service name on the real four-repo project. The map is
    # also the existence proof this branch needs: a window we found is a window we can read, so an
    # empty capture from it is genuinely "nothing printed yet" and not a failure.
    window = windows.get(service.name)
    if not window:
        raise CouldNotRead(service.name, f"no tmux window by that name in session {session!r}")
    raw = await run_command(tmux.history_argv(session, window), ".")
    if isinstance(raw, TimedOut):
        raise CouldNotRead(service.name, "`tmux capture-pane` was killed for exceeding its timeout")
    # capture-pane carries no clock. Stamping every line with the sample time is honest at the
    # resolution we have: it says "this had been printed by now", which is what `within:` needs.
    return [Observation(part=service.name, at=now, line=ln.strip())
            for ln in (raw or "").splitlines() if ln.strip()]


async def _windows(services, *, run_command, session: str) -> dict[str, str]:
    """The session's `name -> window id` map, resolved ONCE for the whole sample.

    Once, because every part shares the session and a second listing between two captures would be
    a second answer to the same question. Not at all when nothing needs it: a compose-only project
    has no tmux session and may be on a machine with no tmux at all, and `run_command` RAISES on a
    spawn failure — so asking anyway would fail the whole read of a healthy project."""
    if not any(s.where != "compose" for s in services):
        return {}
    raw = await run_command(tmux.list_windows_argv(session), ".")
    if isinstance(raw, TimedOut):
        raise CouldNotRead("", f"`tmux list-windows` for session {session!r} was killed for "
                               "exceeding its timeout")
    return tmux.parse_windows(raw)


async def collect(services, *, run_command, session: str, since: float = 0.0) -> list[Observation]:
    """Every part's output as one timestamped list. Raises if a part could not be read at all —
    see the module docstring for why that must not degrade to an empty list."""
    now = time.time()
    windows = await _windows(services, run_command=run_command, session=session)
    batches = [await _read_one(s, run_command=run_command, session=session, now=now, windows=windows)
               for s in services]
    return merge(batches, since=since)


def merge(batches, *, since: float = 0.0) -> list[Observation]:
    out = [o for b in batches for o in b if o.at >= since]
    return sorted(out, key=lambda o: (o.at, o.part))
