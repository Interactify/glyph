"""A run's agents share one checkout: who is working in it, and what a review changed — from git.

Since 9/10 a `delegate` runs in the background (background.py), so the main run and its sub-agents
work in the same folders at the same time. `RepoLocks` keeps two RUNS apart; nothing kept a run's
own agents apart, and nothing held a review to "only reports" but the words of its task.

On 2026-10-11 (session 4009c88d) a `review` sub-agent told "READ-ONLY ... do not change files" ran
`npm install --save-exact react@18.3.1`, started `npm run build` in the background, and put
package.json and package-lock.json back with `git checkout --` two minutes later. Ten seconds into
that the main run built the same folder and drew its conclusion from the reviewer's experiment. A
look at git when the reviewer ENDED would have read clean — it had put the files back itself.

So the look is per call, and it is said where it is read:

* `Ledger` — one per run. Every shell/python call of every watched agent is in it while it runs (a
  background process for as long as it lives and its agent has not finished), with the
  repositories it is about. A call that starts beside another agent's call in the same repository
  is told so on its own result, and so is the other.
* `Watch` — one per agent. A report-only one (a `review`) takes git's picture of the run's
  repositories before and after each call; what moved during the call is told at once, recorded,
  named in its report at the end — put back or not — and claimed in the ledger, so another agent's
  command in that repository is told whose half-finished change it is looking at.

It INFORMS; it never refuses a command. Which commands change things cannot be read off their text
without guessing, and a guard that guesses refuses legitimate work (guards audit, 26/9). git's
answer is not a guess. Ignored files (node_modules, build output) are not in git's answer; a
command running beside another in the same repository is, whatever it touches.

Which repositories a command is ABOUT is read off its working directory and the run's own
repository paths in its text — derived, and only used to scope a warning: a miss is today's
silence, a false hit one extra line.
"""
from __future__ import annotations

import asyncio
import itertools
import os
import re
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from glyph.agent import repo_state

#: Longest stretch of a command's text a warning quotes.
_QUOTE = 80
#: Most file names one line names before "+N more".
_NAMES = 6
_ids = itertools.count(1)


def _when() -> str:
    return time.strftime("%H:%M:%S")


def _quote(text: str) -> str:
    """A command as a warning quotes it: one line, its leading `cd <dir> &&` dropped (the warning
    names the repository already), at most `_QUOTE` characters."""
    line = re.sub(r"^(?:cd\s+\S+\s*&&\s*)+", "", " ".join((text or "").split()))
    return line if len(line) <= _QUOTE else line[:_QUOTE - 1] + "…"


def _names(files) -> str:
    files = sorted(files)
    shown = ", ".join(files[:_NAMES])
    return shown + (f", +{len(files) - _NAMES} more" if len(files) > _NAMES else "")


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


#: What may follow a repository's path for the text to name it: the end, a slash, or a separator.
_ENDS = r"""(?=$|[/\s'";&|)<>`])"""


@dataclass
class _Call:
    id: int
    actor: str
    who: str
    text: str
    tops: frozenset
    alive: Callable[[], bool] | None = None      # a background process: still running?
    ended: bool = False
    seen: dict = field(default_factory=dict)     # id -> _Call: other agents' calls beside it


@dataclass
class _Claim:
    who: str
    since: str
    base: tuple | None      # the file's entry when the review began (None: it was clean)


class Ledger:
    """The run's agents' calls and a review's unrestored changes, per repository. One per run."""

    def __init__(self, roots: list[str]):
        self.roots = [r for r in dict.fromkeys(roots or []) if r]
        self._tops: dict[str, str] | None = None
        self._calls: dict[int, _Call] = {}
        self._closed: set[str] = set()
        self._claims: dict[str, dict[str, dict[str, _Claim]]] = {}   # top -> actor -> path -> claim

    # ── which repositories a command is about ─────────────────────────────────────────────
    def _root_tops(self) -> dict[str, str]:
        """root (as given) -> its repository's top level, realpath'd; a root in no repository
        stands for itself. Asked of git once per run."""
        if self._tops is None:
            tops: dict[str, str] = {}
            for root in self.roots:
                top = repo_state._toplevel(root)
                tops[root] = os.path.realpath(top or root)
            self._tops = tops
        return self._tops

    def touched(self, text: str, cwd: str | None) -> list[str]:
        """The repositories (top levels) a command is about: the one it runs in, and every one of
        the run's whose path its text names — absolute, or relative to where it runs."""
        return self._about(text, cwd, runs_there=True)

    def named(self, text: str, cwd: str | None) -> list[str]:
        """The repositories (top levels) a text names by path — absolute, or relative to `cwd` —
        and not the one `cwd` is in. A delegate's task is about the repositories it names: the run
        may have started in one of them (session 9d8674e1 started in acme-api), and its
        every sub-agent "runs" there."""
        return self._about(text, cwd, runs_there=False)

    def _about(self, text: str, cwd: str | None, *, runs_there: bool) -> list[str]:
        here = os.path.realpath(cwd) if cwd else ""
        text = text or ""
        out: list[str] = []
        for root, top in self._root_tops().items():
            real = os.path.realpath(root)
            hit = runs_there and bool(here) and (_inside(here, real) or _inside(here, top))
            if not hit:
                for form in {root.rstrip(os.sep), real}:
                    if form and re.search(re.escape(form) + _ENDS, text):
                        hit = True
                        break
            if not hit and here and _inside(real, here) and real != here:
                rel = os.path.relpath(real, here)
                hit = re.search(r"(?<![\w.\-/])(?:\./)?" + re.escape(rel) + _ENDS, text) is not None
            if hit and top not in out:
                out.append(top)
        return out

    # ── calls in flight ──────────────────────────────────────────────────────────────────────
    def _active(self) -> list[_Call]:
        live = []
        for c in list(self._calls.values()):
            if not c.ended:
                live.append(c)
                continue
            running = False
            if c.alive is not None and c.actor not in self._closed:
                try:
                    running = bool(c.alive())
                except Exception:                      # noqa: BLE001 — unknown is "not running"
                    running = False
            if running:
                live.append(c)
            else:
                self._calls.pop(c.id, None)
        return live

    def begin(self, actor: str, who: str, text: str, tops: list[str]) -> _Call:
        call = _Call(next(_ids), actor, who, _quote(text), frozenset(tops))
        if call.tops:
            for other in self._active():
                if other.actor != actor and other.tops & call.tops:
                    other.seen[call.id] = call
                    call.seen[other.id] = other
        self._calls[call.id] = call
        return call

    def end(self, call: _Call, alive: Callable[[], bool] | None = None) -> None:
        call.ended = True
        if alive is not None:
            call.alive = alive                       # stays in flight while its process lives
        else:
            self._calls.pop(call.id, None)

    def close_actor(self, actor: str) -> None:
        """An agent finished: its background processes stop counting. Its claims stay — a change
        it left is still in the checkout."""
        self._closed.add(actor)
        self._active()

    # ── a review's changes ───────────────────────────────────────────────────────────────────
    def claim(self, actor: str, who: str, top: str, path: str, base: tuple | None) -> None:
        mine = self._claims.setdefault(top, {}).setdefault(actor, {})
        if path not in mine:
            mine[path] = _Claim(who, _when(), base)

    async def standing(self, top: str, actor: str | None = None,
                       exclude: str | None = None) -> dict[str, dict[str, _Claim]]:
        """The claims on `top` still true NOW — each file asked of git again, so a change someone
        has since put back is never reported as there. Ones no longer true are dropped. Only git
        runs off the event loop: the ledger itself is touched on it alone."""
        by_actor = self._claims.get(top) or {}
        wanted = {a: c for a, c in by_actor.items()
                  if (actor is None or a == actor) and a != exclude and c}
        if not wanted:
            return {}
        try:
            now = await asyncio.to_thread(repo_state._dirty, top)
        except Exception:                            # noqa: BLE001
            now = None
        if now is None:
            return {a: dict(c) for a, c in wanted.items()}   # git cannot answer: say what we saw
        files = now[0]
        out: dict[str, dict[str, _Claim]] = {}
        for a, claims in wanted.items():
            for path, cl in list(claims.items()):
                cur = files.get(path)
                back = (cur is None and cl.base is None) or (
                    cur is not None and cl.base is not None and repo_state._same(cl.base, cur))
                if back:
                    claims.pop(path, None)
                else:
                    out.setdefault(a, {})[path] = cl
        return out

    async def describe(self, call: _Call, actor: str) -> str:
        """What another agent was doing in this call's repositories: the calls beside it and the
        unrestored changes a review made there. "" when there is nothing."""
        lines: list[str] = []
        for other in list(call.seen.values()):
            where = ", ".join(sorted(os.path.basename(t) for t in other.tops & call.tops))
            bg = " (in the background)" if other.alive is not None else ""
            lines.append(f"• {other.who} was running `{other.text}` in {where} at the same "
                         f"time{bg}")
        for top in sorted(call.tops):
            for _a, claims in (await self.standing(top, exclude=actor)).items():
                who = next(iter(claims.values())).who
                since = min(c.since for c in claims.values())
                lines.append(f"• {who} changed {os.path.basename(top)}: {_names(claims)} "
                             f"(since {since}) and has not put it back")
        if not lines:
            return ""
        return ("⚠ Shared checkout — what this command saw is not only the committed state:\n"
                + "\n".join(lines)
                + "\nDo not draw a conclusion from a build or test here until that is done — wait "
                  "for its report, then run it again.")


class Watch:
    """One agent's view of the ledger, wrapped around its shell and python calls."""

    def __init__(self, ledger: Ledger, actor: str, label: str, *, report_only: bool = False,
                 process_alive: Callable[[str], bool] | None = None):
        self.ledger = ledger
        self.actor = actor
        self.who = label if actor == "main" else f"sub-agent '{_quote(label)}'"
        self.report_only = report_only
        self.process_alive = process_alive
        self._baseline: dict | None = None
        self._changed: dict[str, dict[str, str]] = {}   # top -> path -> when first changed

    async def _snapshot(self) -> dict | None:
        try:
            return await asyncio.to_thread(repo_state.snapshot, self.ledger.roots)
        except Exception:                               # noqa: BLE001 — never what breaks a call
            return None

    async def start(self) -> None:
        """A review's picture of the run's repositories as it found them — dirt already there is
        not its change."""
        if self.report_only:
            self._baseline = await self._snapshot()

    async def around(self, cwd: str | None, text: str,
                     call: Callable[[], Awaitable[dict]]) -> dict:
        try:
            tops = await asyncio.to_thread(self.ledger.touched, text, cwd)
        except Exception:                               # noqa: BLE001
            tops = []
        before = await self._snapshot() if self.report_only else None
        if self.report_only and self._baseline is None:
            self._baseline = before
        rec = self.ledger.begin(self.actor, self.who, text, tops)
        try:
            result = await call()
        except BaseException:
            self.ledger.end(rec)
            raise
        alive = None
        if (isinstance(result, dict) and result.get("background") and result.get("process_id")
                and self.process_alive is not None):
            pid = result["process_id"]
            alive = lambda: self.process_alive(pid)     # noqa: E731
        self.ledger.end(rec, alive)
        if not isinstance(result, dict):
            return result
        if self.report_only and before is not None:
            changed = await self._record(before)
            if changed:
                result["changed_checkout"] = changed
        try:
            shared = await self.ledger.describe(rec, self.actor)
        except Exception:                               # noqa: BLE001
            shared = ""
        if shared:
            result["shared_checkout"] = shared
        return result

    async def _record(self, before: dict) -> str:
        """What moved in the run's repositories during the call just made — recorded, claimed in
        the ledger, and said to the review. "" when nothing did."""
        after = await self._snapshot()
        if after is None:
            return ""
        rows, _ = repo_state.difference(before, after)
        base = self._baseline or before
        lines: list[str] = []
        for row in rows:
            top = os.path.realpath(row["root"])
            files = row["uncommitted"]
            name = os.path.basename(top)
            if files:
                mine = self._changed.setdefault(top, {})
                for path in files:
                    mine.setdefault(path, _when())
                    entry = ((base.get(row["root"]) or {}).get("files") or {}).get(path)
                    self.ledger.claim(self.actor, self.who + " (a review)", top, path, entry)
                lines.append(f"• {name}: {_names(files)}")
            if row["unpushed"]:
                lines.append(f"• {name}: {row['unpushed']} new commit(s) on {row['branch']}")
        for top, now in after.items():
            was = before.get(top)
            if was is not None and was.get("branch") != now.get("branch"):
                lines.append(f"• {os.path.basename(top)}: switched from {was.get('branch')} to "
                             f"{now.get('branch')}")
        if not lines:
            return ""
        return ("⚠ This sub-agent only reviews and reports — it may not change the checkout, and "
                "this command did:\n" + "\n".join(lines)
                + "\nPut it back now (`git checkout -- <file>` for a changed tracked file; delete a "
                  "file you added). It is recorded, and your report names it either way. Try an "
                  "experiment in a copy outside the repository instead.")

    async def close(self) -> str:
        """The agent finished. For a review that changed the checkout: the line its report ends
        with — what it changed, and whether that was put back. "" otherwise."""
        self.ledger.close_actor(self.actor)
        if not self.report_only or not self._changed:
            return ""
        parts: list[str] = []
        for top, changed in self._changed.items():
            try:
                standing = await self.ledger.standing(top, self.actor)
            except Exception:                           # noqa: BLE001
                standing = {}
            left = set((standing.get(self.actor) or {}).keys()) & set(changed)
            back = set(changed) - left
            first = min(changed.values())
            bits = []
            if back:
                bits.append(f"{_names(back)} (put back before it finished)")
            if left:
                bits.append(f"{_names(left)} (still changed at its end)")
            parts.append(f"• {os.path.basename(top)}, from {first}: " + "; ".join(bits))
        return ("⚠ This review changed the checkout although it only reports:\n"
                + "\n".join(parts))
