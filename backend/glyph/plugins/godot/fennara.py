"""What Fennara says about itself — parsed, never inferred.

`--project-path` binding could not be proven by measurement (spec §0.3): a project that has
never been opened in Godot has no import index, so a correctly-bound call and a call that fell
through to some other project fail with the same words. Nothing here guesses around that. The
only question these functions answer is the one the daemon answers for itself: which project
paths does it currently have connected?

Comparison is on `os.path.realpath` of BOTH sides. Fennara prints its paths with a trailing
slash, and on macOS a scratch path under /tmp is a symlink to /private/tmp — raw string equality
would call a connected project disconnected for either reason alone.
"""
from __future__ import annotations

import os
import re

# Only a line whose first non-space token is "Path:" — so the "Active project path:" line above
# the list is not counted as a second connected project. `\r` is in the trailing class alongside
# " \t" so a CRLF-terminated status text (Fennara runs on Windows, which `provision.py` supports)
# does not leave a trailing "\r" glued onto the captured path — `$` in MULTILINE mode matches only
# right before "\n", never before "\r\n" as a unit, so without this the "\r" would otherwise be
# swallowed into the non-greedy path group instead of matched here.
_PATH_LINE = re.compile(r"^[ \t]*Path:[ \t]*(?P<path>\S.*?)[ \t\r]*$", re.MULTILINE)


def _normalise(path: str) -> str:
    """An absolute, symlink-resolved path with no trailing separator. "" stays ""."""
    p = (path or "").strip().rstrip("/\\")
    return os.path.realpath(p) if p else ""


def connected_projects(status_text: str) -> list[str]:
    """The project paths `fennara_status` reports as connected, normalised. Never invents one."""
    return [_normalise(m.group("path")) for m in _PATH_LINE.finditer(status_text or "")]


def is_connected(status_text: str, root: str) -> bool:
    """Does the daemon report THIS project connected? An empty root is never connected."""
    target = _normalise(root)
    return bool(target) and target in connected_projects(status_text)


#: A successful `fennara_status` that says, in its own words, that the daemon is not there. The MCP
#: process answers `fennara_status` whether or not the daemon is alive — that is the three-layer
#: point — so this is the daemon's own account of itself.
_DAEMON_DOWN_LINES = (
    "daemon: not connected", "daemon: not running", "daemon: not detected",
    "running daemon: not detected",
)


def daemon_reported_down(status_text: str) -> bool:
    """Does a SUCCESSFUL status report say the daemon is gone?

    Under-matches on purpose. This is the gate in front of killing a Godot editor, so it answers
    False for anything it does not positively recognise — a status format that changed, an empty
    body, a report that simply lists no connected project. "No project is connected" is
    `not_connected`, a different fault with its own (safe) handling; only an explicit statement
    about the DAEMON authorises a restart. Missing a variant costs a run that stops and asks; a
    false positive costs someone's unsaved scene."""
    low = (status_text or "").lower()
    return any(marker in low for marker in _DAEMON_DOWN_LINES)


def binding_problem(text: str) -> str:
    """The binding fault a tool result names, if any: "not_connected" (retryable — the editor
    is not open), "ambiguous" (two editors on one project; a person has to close one),
    "daemon_down" (the daemon process itself is gone even though the editor is still open —
    only a person restarting the editor can fix it), or ""."""
    low = (text or "").lower()
    # Fennara/the MCP layer's own structured sentinel tokens are checked FIRST and win over the
    # daemon_down sentence below on purpose: they are precise (Fennara chose the exact string),
    # whereas a hand-written sentence could in principle appear alongside either token in some
    # future wrapped/rethrown error.
    if "ambiguous_project_binding" in low:
        return "ambiguous"
    if "bound_project_not_connected" in low:
        # Kept, and never observed. Measured against fennara-mcp 0.4.2, a call with NO editor open
        # returns the same human sentence as a dead daemon ("Open a Godot project with Fennara
        # enabled"), so real traffic lands on `daemon_down` below and this branch does not fire. It
        # stays because it costs nothing and a future Fennara may start sending it — but nothing
        # downstream may ASSUME it: the recovery path decides "no editor" from the process table,
        # not from this token.
        return "not_connected"
    # daemon_down is matched ONLY on Fennara's own sentence — deliberately NOT on the bare socket
    # error ("Connection refused" / "os error 61" / ECONNREFUSED) that accompanies it, even though
    # that error is real and present in the one captured sample. `run_scene_edit_script` executes
    # the user's OWN GDScript inside the editor, and this repo ships multiplayer/networking
    # skills: a script whose `peer.connect_to_host()` or similar fails produces Godot's own
    # generic "Connection refused" with no mention of Fennara anywhere in it. That text is
    # indistinguishable from a dead daemon by socket error alone, and the two failures call for
    # opposite advice — so matching the generic phrase would confidently misdiagnose a user's own
    # bug as a dead daemon.
    #
    # The two failure modes are NOT symmetric, which is why this under-matches on purpose: missing
    # a future daemon_down wording variant just degrades to today's behaviour — an unrecognised,
    # but still HONEST, error reaching the model. A false positive here is worse than that: it
    # hands a person confident, wrong advice ("restart the Godot editor") about their own working
    # code, and a person who trusts it and restarts can lose unsaved scene edits over an error
    # that had nothing to do with Fennara at all — exactly the harm the no-auto-restart ruling
    # elsewhere in this fix exists to prevent, just moved from an automatic action to bad advice.
    if "open a godot project with fennara enabled" in low:
        return "daemon_down"
    return ""
