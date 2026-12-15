"""What a tmux pane leaves behind, and how to prove it is gone.

argv and parsers only — no I/O, the same rule `tmux.py` keeps, so every decision here can be
asserted without tmux, `ps` or `lsof` installed. The calls live in `runner.py`, which is where the
injected `run_command` is.

**What tmux already does, measured rather than assumed.** `tmux kill-session` sends SIGHUP to the
pane's process GROUP, not to the pane's process alone. A dev server's ordinary tree —
`npm run dev` -> `node .../vite` -> `esbuild --service` — shares the pane's group, so all three die
with the session. That was measured against tmux 3.7c and a real Vite 7 / esbuild 0.25 tree:
kill-session left nothing behind and freed the port. So the common case needs nothing from this
module, and a reader who assumes "a grandchild always survives" is wrong.

**What it does not do.** A child that LEAVES that group survives — `setsid`, an explicit
`setpgid`, a `detached: true` spawn, any of the ways a service daemonises itself. Measured the same
way: a pane running `sh -c "python3 serve.py & sleep 600"` where `serve.py` calls `os.setsid()`
leaves that process alive after kill-session, reparented to PID 1, still holding its port. That is
the gap this module closes, and it is narrower than "every grandchild" — but it is the shape that
strands a port, because daemonising and holding a port are the same habit.

**Why an explicit PID set and never `killpg` on a group we did not create.** The pane's own group
is safe to sweep: tmux puts each pane in a new session of its own, so that group can contain
nothing but the pane's descendants. A group id read off some OTHER process is not safe — Glyph's
own server shares its group with anything it spawned without `start_new_session`, so a stray pgid
would take the server down with it. `reapable` therefore only ever returns pids reachable FROM a
pane pid, and refuses a root it cannot trust.

**Why the set is collected BEFORE the kill.** A descendant is found by walking `ppid` links. The
moment its parent dies the link is gone — the survivor reparents to PID 1 and is indistinguishable
from every other orphan on the machine. So the tree is read while it is still intact, and the pids
kept from that read are what gets killed and then re-checked."""
from __future__ import annotations


def list_panes_argv(session: str) -> list[str]:
    """Every pane in the session, as `window name<TAB>pane pid`.

    `-s` asks about the SESSION, so there is no `session:window.pane` target to be misread — the
    trap `tmux.list_windows_argv` documents and `runner.window_target` exists to work around. A
    window called `acme.example/dev` is simply a name in a column here, which is why this is the
    one reader in the dev-env code that needs no id resolution."""
    return ["tmux", "list-panes", "-s", "-t", session, "-F", "#{window_name}\t#{pane_pid}"]


def parse_panes(stdout: str) -> dict[str, int]:
    """`window name -> pane pid`. Split on the LAST tab, like `tmux.parse_windows`: a pid never
    contains one and a window name is free text.

    A window with several panes yields its FIRST — Glyph never splits a window, so a second pane is
    something a person opened by hand, and the pane holding the service is the one tmux created
    first. A line whose right-hand side is not digits is dropped rather than guessed at."""
    out: dict[str, int] = {}
    for line in (stdout or "").splitlines():
        name, sep, pid = line.rpartition("\t")
        if sep and name and pid.strip().isdigit():
            out.setdefault(name, int(pid.strip()))
    return out


def ps_argv() -> list[str]:
    """`pid ppid pgid` for every process. No `args=`: this is used to build the tree and to ask who
    is still alive, and a command line with spaces in it only makes the columns ambiguous."""
    return ["ps", "-eo", "pid=,ppid=,pgid="]


def parse_ps(stdout: str) -> list[tuple[int, int, int]]:
    """`(pid, ppid, pgid)` rows. A line that is not three integers is skipped — never defaulted,
    because a zero in any column would make a pid look like a child of init or a group of its own."""
    rows: list[tuple[int, int, int]] = []
    for line in (stdout or "").splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        pid, ppid, pgid = fields[0], fields[1], fields[2]
        if pid.isdigit() and ppid.isdigit() and pgid.isdigit():
            rows.append((int(pid), int(ppid), int(pgid)))
    return rows


def reapable(rows: list[tuple[int, int, int]], roots: list[int], *,
             protect: set[int] | None = None) -> set[int]:
    """Every pid belonging to `roots` — their descendants, plus whatever shares their process
    group — read off a `ps` listing taken while the tree is still intact.

    Both relations are needed and neither implies the other. The DESCENDANT walk catches a child
    that left the group (the `setsid` case this module exists for), which no group test would find.
    The GROUP test catches a process whose intermediate parent has already exited, so its `ppid`
    link to the root is gone while it still sits in the pane's group — the shape `npm run dev`
    leaves behind when the npm wrapper exits before the server it started.

    A root of 0 or 1 is refused outright: PID 1 is init and a pgid of 0 is not a group, and either
    one read out of a mangled listing would select most of the machine. `protect` is the caller's
    own pid and process group — never killed, whatever the listing says, so a misread can cost the
    reap but can never cost the server running it.

    The walk is bounded by the number of rows: a `ps` listing cannot really contain a ppid cycle,
    but a parser working on hostile text should not be the thing that discovers otherwise."""
    protect = protect or set()
    trusted = {r for r in roots if r > 1 and r not in protect}
    if not trusted:
        return set()
    children: dict[int, list[int]] = {}
    group: dict[int, list[int]] = {}
    for pid, ppid, pgid in rows:
        children.setdefault(ppid, []).append(pid)
        group.setdefault(pgid, []).append(pid)
    found: set[int] = set()
    queue = list(trusted)
    for _ in range(len(rows) + len(trusted) + 1):
        if not queue:
            break
        pid = queue.pop()
        if pid in found or pid <= 1 or pid in protect:
            continue
        found.add(pid)
        queue.extend(children.get(pid, ()))
        if pid in trusted:
            # Only a ROOT's group is swept. A descendant that started a group of its own is not a
            # licence to sweep that group's other members: tmux vouches for the pane's group and
            # for nothing else, and a `pgid` further down could be shared with anything.
            queue.extend(group.get(pid, ()))
    return found - protect


def ancestors(rows: list[tuple[int, int, int]], pid: int) -> set[int]:
    """`pid` and every process it descends from, up to init.

    This is what `reapable`'s `protect` is built from, and the reason it is a WALK rather than the
    three obvious ids. Glyph is not guaranteed to be a stranger to the tree being swept: a server
    started from inside a terminal — including a tmux pane — is a descendant of that pane, and a
    sweep of the pane's group would take the server down mid-stop, which reads to the user as Glyph
    crashing when they pressed Stop. Protecting `os.getpid()` alone would not have caught it; the
    process actually in the group is an ancestor several links up.

    Bounded by the row count for the same reason `reapable`'s walk is: a listing cannot really
    contain a cycle, and a parser should not be what finds out otherwise."""
    parent = {p: pp for p, pp, _ in rows}
    out: set[int] = set()
    cur = pid
    for _ in range(len(rows) + 1):
        if cur <= 0 or cur in out:
            break
        out.add(cur)
        cur = parent.get(cur, 0)
    return out


def alive(rows: list[tuple[int, int, int]], pids: set[int]) -> set[int]:
    """Which of `pids` the listing still shows. The proof that a stop actually stopped something —
    and, read the other way, the proof that it did not."""
    return {pid for pid, _, _ in rows} & set(pids)


def kill_argv(pids, signal: str) -> list[str]:
    """`kill -SIG pid...`, lowest pid first so a parent is signalled before the children it might
    otherwise restart. `signal` is a NAME (`TERM`, `KILL`) — a number would be one transposition
    away from a different signal, and every caller here has a name to hand."""
    return ["kill", f"-{signal}", *[str(p) for p in sorted(set(pids))]]


def listening_argv(port: int) -> list[str]:
    """Who is LISTENing on `port`, as bare pids. `-nP` keeps `lsof` from resolving hosts and
    service names, which is both slow and irrelevant — the question is only whether the socket is
    held. Same invocation `portguard._pids_on_port` already uses, so a machine where one works is a
    machine where the other does."""
    return ["lsof", "-nP", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-t"]


def parse_listening(stdout: str) -> set[int]:
    """The pids `lsof -t` printed. EMPTY IS AMBIGUOUS and this function does not resolve it: `lsof`
    prints nothing both for "no one is listening" and for "lsof is not installed", and
    `run_command` swallows the difference (it keeps stdout and drops the exit code). The caller has
    to decide what an empty answer means for what it is asking — see `runner._port_holders`."""
    return {int(p) for p in (stdout or "").split() if p.strip().isdigit()}


def cmdline_argv(pid: int) -> list[str]:
    """The command line of one pid, for saying WHO is holding a port rather than just that someone
    is. Reported, never matched on: a name is for the person reading the message, and a decision
    made by grepping a command line is the guess `portguard` can afford (it owns both sides) and
    this cannot (the holder may be any program on the machine)."""
    return ["ps", "-o", "command=", "-p", str(int(pid))]
