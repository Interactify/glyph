"""The `Co-Authored-By` line that names Glyph's bot account on the commits Glyph makes.

A commit keeps the person's own identity as author — that is whose machine and checkout it is — and
carries this line as well, the way GitHub shows "Claude" on a commit Claude helped write. The address
is the bot's `<id>+<login>@users.noreply.github.com`: GitHub links that to the account, so the commit
shows the bot's name and avatar beside the person's.

Two routes, because Glyph commits in two ways:

* Glyph's own code (`git commit` it spells out itself) appends the line with `with_trailer`.
* The agent's shell, where a model types `git commit` in any of a hundred shapes, gets `hook_env`: a
  config-defined `prepare-commit-msg` hook (`hook.<name>.*`, git 2.55 here) passed in the environment.
  It runs IN ADDITION to the repository's own hooks, never instead of them; `--no-verify` does not
  skip it; and a git too old to know `hook.*` simply ignores the keys.

The line has to be true. A cherry-pick or rebase replays a commit somebody else wrote, so the hook
leaves a replay alone (`CHERRY_PICK_HEAD` is set for both). The hook can never block a commit: any
failure in it ends in `true`.

With no bot account configured — or only half of one — there is no line at all. A noreply address
without the id is not linked to any account, and a guessed one could name somebody else.
"""
from __future__ import annotations

import re

#: What GitHub allows in a login: letters, digits and single hyphens — and a GitHub App's bot,
#: `<slug>[bot]`. Checked, not just trusted, because the login is spliced into a shell one-liner
#: (single-quoted there, so the brackets are no glob) and into every commit message.
_LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?$")
#: A trailer line, `Key: value`. The last paragraph of a message is a trailer block when every
#: line in it looks like this.
_TRAILER_LINE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*: \S")

NAME = "Glyph"
HOOK = "glyph-coauthor"

_identity: dict = {"login": None, "id": None}


def configure(login: str | None, user_id) -> None:
    """Record the bot account Glyph works as. Called when the settings load and when the token is
    saved; anything incomplete or malformed clears it."""
    try:
        uid = int(user_id) if user_id not in (None, "") else None
    except (TypeError, ValueError):
        uid = None
    ok = bool(login) and bool(_LOGIN_RE.match(str(login))) and uid is not None and uid > 0
    _identity["login"] = str(login) if ok else None
    _identity["id"] = uid if ok else None


def trailer() -> str:
    """`Co-Authored-By: Glyph <id+login@users.noreply.github.com>`, or "" with no bot account."""
    if not _identity["login"]:
        return ""
    return f"Co-Authored-By: {NAME} <{_identity['id']}+{_identity['login']}@users.noreply.github.com>"


def with_trailer(message: str) -> str:
    """`message` with the line appended — into its trailer block when it ends in one, else as a
    paragraph of its own. Unchanged when the line is already there or there is no bot account."""
    line = trailer()
    if not line or line in message:
        return message
    body = message.rstrip("\n")
    last = body.rsplit("\n\n", 1)
    if len(last) == 2 and all(_TRAILER_LINE.match(ln) for ln in last[1].splitlines()):
        return f"{body}\n{line}"
    return f"{body}\n\n{line}"


def hook_env(environ) -> dict:
    """The environment entries that make every `git commit` run under them carry the line, appended
    after whatever `GIT_CONFIG_*` entries `environ` already has. {} with no bot account."""
    line = trailer()
    if not line:
        return {}
    try:
        n = max(0, int(environ.get("GIT_CONFIG_COUNT") or 0))
    except (TypeError, ValueError):
        n = 0
    # `$1` is the message file. `|| true` and the final `true`: whatever happens in here, the
    # commit goes ahead — attribution is never a reason for a commit to fail.
    command = (f"{HOOK.replace('-', '_')}() {{ "
               f"git rev-parse -q --verify CHERRY_PICK_HEAD >/dev/null 2>&1 || "
               f"git interpret-trailers --in-place --if-exists addIfDifferent "
               f"--trailer '{line}' \"$1\" >/dev/null 2>&1 || true; true; }}; {HOOK.replace('-', '_')}")
    return {
        "GIT_CONFIG_COUNT": str(n + 2),
        f"GIT_CONFIG_KEY_{n}": f"hook.{HOOK}.event",
        f"GIT_CONFIG_VALUE_{n}": "prepare-commit-msg",
        f"GIT_CONFIG_KEY_{n + 1}": f"hook.{HOOK}.command",
        f"GIT_CONFIG_VALUE_{n + 1}": command,
    }
