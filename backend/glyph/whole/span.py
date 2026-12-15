"""What a change spans: per part, the commits between the project's line and HEAD, and the files they
touch. Read-only git only — `merge-base`, `rev-parse`, `diff --name-only`, `status --porcelain`; nothing
here checks out, stashes, commits or writes in a part's root."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from glyph.improve.work_branch import branch_exists, default_branch


@dataclass
class PartSpan:
    part: str
    root: str
    line: str = ""
    base: str = ""
    tip: str = ""
    files: list[str] = field(default_factory=list)
    examined: bool = False
    reason: str = ""
    dirty: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


async def _git(run_command, root: str, *argv: str) -> str:
    try:
        return (await run_command(["git", *argv], root) or "").strip()
    except Exception:
        return ""


async def change_span(parts: list[tuple[str, str]], *, line: str, run_command) -> dict[str, PartSpan]:
    """Per usable part: the line is `line` when that branch exists there, else the repository's own
    default branch; the change is `merge-base(line, HEAD)..HEAD`. A part that cannot be compared is
    `examined=False`, with the reason."""
    out: dict[str, PartSpan] = {}
    for name, root in parts or []:
        name, root = str(name), str(root or "")
        if not root.strip():
            continue
        span = PartSpan(part=name, root=root)
        out[name] = span
        tip = await _git(run_command, root, "rev-parse", "HEAD")
        if not tip:
            span.reason = "not a git repository with a commit"
            continue
        chosen = line if line and await branch_exists(run_command, root, line) else ""
        chosen = chosen or await default_branch(run_command, root)
        if not chosen:
            span.reason = "no line to compare against"
            continue
        base = await _git(run_command, root, "merge-base", chosen, "HEAD")
        if not base:
            span.reason = f"HEAD shares no history with {chosen}"
            continue
        diff = await _git(run_command, root, "diff", "--name-only", base, tip) if base != tip else ""
        span.line, span.base, span.tip = chosen, base, tip
        span.files = [f for f in diff.splitlines() if f.strip()]
        span.dirty = bool(await _git(run_command, root, "status", "--porcelain"))
        span.examined = True
    return out
