"""What is uncommitted in a repository, and an offer to commit it.

A shift refuses to start on a tree with the user's own uncommitted changes, which is right — those
changes may be theirs and an autonomous loop must not fold them into its work. But "you have
uncommitted changes on 'main' — commit or stash them first" is a dead end at exactly the moment it
is least welcome: observed, a shift was refused at 10:00 over one modified lock file and nothing ran
for the next six hours, because the person who could have committed it had left.

So the refusal carries what it found — the files, and a message to commit them under — and the
answer becomes one click instead of a terminal. Nothing here commits on its own: the user reads the
list, edits the message and says yes. That is the whole point of showing it.

The suggested message is derived from the paths, not written by a model. It has to be right every
time on a screen someone is about to press a button on, it is trivially editable, and a lock file
is exactly the case where the deterministic answer is also the best one.
"""
from __future__ import annotations

import os

#: Dependency lock files across the ecosystems Glyph meets. A change to one of these and nothing
#: else is a dependency update — nearly always the tail of an `npm audit fix` — and saying so is
#: more useful than any generic wording.
LOCKFILES = {
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
    "composer.lock", "Cargo.lock", "poetry.lock", "uv.lock", "Gemfile.lock",
    "go.sum", "Pipfile.lock", "mix.lock",
}


#: What git's C-quoting means, beyond the octal byte escapes handled separately.
_C_ESCAPES = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
              "\\": "\\", '"': '"'}


def _closing_quote(text: str) -> int:
    """Index of the quote that closes the one at position 0, skipping escaped quotes."""
    i = 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == '"':
            return i
        i += 1
    return len(text) - 1


def _unquote(path: str) -> str:
    """git C-quotes any path with a space, a backslash or a non-ASCII byte. Decode it properly.

    `core.quotepath` defaults to true, so a Danish filename prints as `"h\303\246ndelse.md"` —
    octal escapes of its UTF-8 bytes. Stripping the quotes and un-escaping only `\"` leaves the
    literal text `h\303\246ndelse.md`, a path that does not exist: `git add` then dies with
    "pathspec did not match any files", nothing is staged, and the card reports "the paths may be
    ignored" — sending the user to look at .gitignore for a file that is not there. Every retry
    fails the same way, which is the six-hour dead end this feature exists to remove."""
    path = path.strip()
    if not (len(path) >= 2 and path[0] == '"' and path[-1] == '"'):
        return path
    body, out, i = path[1:-1], bytearray(), 0
    while i < len(body):
        ch = body[i]
        if ch != "\\" or i + 1 >= len(body):
            out.extend(ch.encode("utf-8"))
            i += 1
            continue
        nxt = body[i + 1]
        if nxt.isdigit() and len(body) >= i + 4:          # \NNN — one raw byte, octal
            try:
                out.append(int(body[i + 1:i + 4], 8))
                i += 4
                continue
            except ValueError:
                pass
        out.extend(_C_ESCAPES.get(nxt, nxt).encode("utf-8"))
        i += 2
    return out.decode("utf-8", errors="replace")


def parse_porcelain(text: str) -> list[dict]:
    """`git status --porcelain` into [{code, path}], newest git's rename arrow resolved.

    The path is the one that exists NOW — for a rename that is the right-hand side, which is what
    has to be staged and what a person needs to see."""
    out: list[dict] = []
    for line in (text or "").splitlines():
        if len(line) < 4:
            continue
        code, rest = line[:2].strip() or "??", line[3:]
        # The rename arrow only separates two paths when it is OUTSIDE the quoting. A file named
        # `a -> b.txt` is C-quoted (git quotes any path with a space) and printed as one path
        # containing the arrow; splitting on it first yielded `b.txt"` — a name that matches
        # nothing, so the commit staged nothing and the user was sent to read .gitignore.
        if rest.startswith('"'):
            end = _closing_quote(rest)
            head, tail = rest[:end + 1], rest[end + 1:]
            rest = tail.split(" -> ", 1)[1] if tail.startswith(" -> ") else head
        elif " -> " in rest:                      # "R  old -> new", both unquoted
            rest = rest.split(" -> ", 1)[1]
        path = _unquote(rest)
        if path:
            out.append({"code": code, "path": path})
    return out


def suggest_message(files: list[dict]) -> str:
    """A commit subject for these changes, plus the file list as the body.

    Deterministic on purpose: this is prefilled into a field someone is about to press Commit on."""
    paths = [f["path"] for f in files]
    if not paths:
        return ""
    names = [os.path.basename(p) for p in paths]
    body = "\n".join(f"- {f['code']} {f['path']}" for f in files)

    if all(n in LOCKFILES for n in names):
        subject = (f"chore(deps): update {names[0]}" if len(names) == 1
                   else f"chore(deps): update {len(names)} lockfiles")
    elif len(paths) == 1:
        subject = f"chore: update {paths[0]}"
    else:
        subject = f"chore: update {len(paths)} files"
    # One file is already named in the subject; repeating it as a body is noise. Several are not,
    # so the body is the only place a person can see what they are about to commit.
    return f"{subject}\n\n{body}\n" if len(paths) > 1 else subject


async def describe_uncommitted(root: str, *, run_command) -> dict:
    """{files, message} for `root`, or empty when it is clean.

    Nothing is filtered out. A leftover `docs/atlas/` used to be hidden here, back when Glyph
    generated it — which meant those files could never be committed from the app at all, since the
    source-control bar can only offer what this lists. The atlas is deleted; a file there now is an
    ordinary file in the person's repository and is shown like any other."""
    # `-uall`: without it git collapses an untracked DIRECTORY to one line with a trailing slash,
    # so the card showed `?? scratch/` and `git add -- scratch/` then committed every file beneath
    # it — a card that named no file inside it, and a commit that contained several. The list shown
    # has to be the list committed, or the whole premise of the card is false.
    raw = await run_command(["git", "status", "--porcelain", "-uall"], root)
    files = parse_porcelain(raw)
    return {"files": files, "message": suggest_message(files)}


async def commit_uncommitted(root: str, message: str, *, run_command,
                             paths: list[str] | None = None) -> dict:
    """Commit `paths` (default: everything uncommitted) in `root` under `message`.

    Stages the exact paths rather than `git add -A`, so what the user was shown is what is
    committed — a file that appeared between the screen being drawn and the button being pressed
    is not swept in by a decision nobody made.

    Uses the user's own git identity and does NOT skip hooks: this is their commit on their branch,
    not the autopilot recovering its own leftover. A pre-commit hook that refuses is an answer, and
    reporting it is more useful than bypassing it."""
    message = (message or "").strip()
    if not message:
        return {"ok": False, "error": "a commit message is required"}
    if paths is None:
        found = await describe_uncommitted(root, run_command=run_command)
        paths = [f["path"] for f in found["files"]]
    if not paths:
        return {"ok": False, "error": "there is nothing uncommitted to commit"}

    await run_command(["git", "add", "--", *paths], root)
    staged = (await run_command(["git", "diff", "--cached", "--name-only"], root)).strip()
    if not staged:
        return {"ok": False, "error": "nothing could be staged — the paths may be ignored"}
    # `-- <paths>` is not decoration. `git commit -m` commits the WHOLE INDEX, so anything the user
    # had staged themselves before pressing the button went in too — under a subject naming only
    # the files the card showed. Reproduced: a user-staged `staged.txt` landed in a commit titled
    # "chore: update shown.txt". With the pathspec, git commits only these paths and leaves the
    # rest of their index exactly as it was.
    before = (await run_command(["git", "rev-parse", "HEAD"], root)).strip()
    await run_command(["git", "commit", "-m", message, "--", *paths], root)

    # Verify rather than trust — `run_command` swallows exit codes, so a hook that refused the
    # commit would otherwise be reported as success and the shift would refuse again seconds later.
    #
    # The question is whether HEAD MOVED, not whether the tree is clean. A pre-commit hook that
    # rewrites a file (a formatter) leaves it dirty again straight after a perfectly good commit;
    # reading that as a refusal told the user nothing had been committed while the commit was on
    # their branch — and since the card stays up on failure, each press added another duplicate.
    after = (await run_command(["git", "rev-parse", "HEAD"], root)).strip()
    if not after or after == before:
        left = await describe_uncommitted(root, run_command=run_command)
        still = {f["path"] for f in left["files"]} & set(paths)
        return {"ok": False, "error": (
            "the commit did not go through — a pre-commit hook may have refused it."
            + (f" Still uncommitted: {', '.join(sorted(still))}" if still else ""))}
    sha = (await run_command(["git", "rev-parse", "--short", "HEAD"], root)).strip()
    return {"ok": True, "sha": sha, "committed": list(paths)}
