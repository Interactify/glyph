"""The beta deploy (docs/superpowers/specs/2026-11-28-issue-desk-fix-deploy-hunt-design.md §5).

Part 1, here: FINDING the project's own deploy scripts — read, never run — so the person can confirm
one. Deploy is the team's own script (deploy.sh, npm run deploy); Glyph never guesses one: on the
proving ground `npm run deploy` builds and restarts pm2 on whatever machine runs it — it is meant for
the server, and on the person's Mac it would restart something there. So a script that looks
server-side carries a plain warning, and what is confirmed is remembered with a fingerprint: a changed
script is asked about again.

Part 2 (below the candidates) RUNS a confirmed deploy from the project's own folders."""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
from dataclasses import dataclass, field

_SERVER_SIDE = re.compile(r"\b(pm2|systemctl|service\s)")
_URL = re.compile(r"https://[^\s'\"`)>]+")
_FILE_IN_LINE = re.compile(r"(?:^|[\s;&|])(?:\./|bash\s+|sh\s+)([\w./-]+\.sh)\b")


@dataclass
class Candidate:
    folder: str
    command: str
    label: str
    about: str = ""
    warning: str = ""
    suggested_url: str = ""
    covers: list[str] = field(default_factory=list)


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _header(text: str) -> str:
    """The first comment block of a script (≤ 5 lines), without the shebang."""
    out = []
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith("#!"):
            continue
        if not s.startswith("#"):
            if out or s:
                break
            continue
        body = s.lstrip("#").strip()
        if body:
            out.append(body)
        if len(out) == 5:
            break
    return "\n".join(out)


def _search_folders(parts: list[dict]) -> list[str]:
    roots = [os.path.abspath(p["root_dir"]) for p in parts if p.get("root_dir")]
    if not roots:
        return []
    parent = os.path.commonpath(roots) if len(roots) > 1 else os.path.dirname(roots[0])
    if parent in roots and len(roots) > 1:
        parent = os.path.dirname(parent)
    folders = list(roots) + [parent]
    try:
        folders += sorted(os.path.join(parent, d) for d in os.listdir(parent)
                          if os.path.isdir(os.path.join(parent, d)) and not d.startswith("."))
    except OSError:
        pass
    seen, out = set(), []
    for f in folders:
        if f not in seen:
            seen.add(f)
            out.append(f)
    return out


def _referenced_file(folder: str, line: str) -> str:
    m = _FILE_IN_LINE.search(line or "")
    if not m:
        return ""
    path = os.path.normpath(os.path.join(folder, m.group(1)))
    return path if path.startswith(os.path.abspath(folder) + os.sep) and os.path.isfile(path) else ""


def _covers(text: str, folder: str, parts: list[dict]) -> list[str]:
    out = []
    for p in parts:
        root = os.path.abspath(p.get("root_dir") or "")
        base = os.path.basename(root)
        if not base:
            continue
        named = re.search(r"(?<![\w.-])(?:\.\./)?" + re.escape(base) + r"(?![\w-])", text)
        if root == os.path.abspath(folder) or named:
            out.append(p["name"])
    return out


def _suggested_url(text: str) -> str:
    for url in reversed(_URL.findall(text)):
        m = re.match(r"https://([^/:]+)", url)
        if m and any(w in m.group(1) for w in ("beta", "staging", "dev")):
            return f"https://{m.group(1)}"
    return ""


def _candidate(folder: str, command: str, text: str, about: str, parts: list[dict]) -> Candidate:
    hit = _SERVER_SIDE.search(text)
    warning = ""
    if hit:
        what = hit.group(1).strip()
        warning = (f"This looks like it runs ON the server (it restarts {what}). Run on this machine it "
                   "would do that here.")
    return Candidate(folder=folder, command=command, label=f"{os.path.basename(folder)}: {command}",
                     about=about, warning=warning, suggested_url=_suggested_url(text),
                     covers=_covers(text, folder, parts))


def find_candidates(parts: list[dict]) -> list[Candidate]:
    out: list[Candidate] = []
    for folder in _search_folders(parts):
        for script in sorted(glob.glob(os.path.join(folder, "deploy*.sh"))):
            text = _read(script)
            out.append(_candidate(folder, f"./{os.path.basename(script)}", text, _header(text), parts))
        pkg = os.path.join(folder, "package.json")
        try:
            scripts = (json.loads(_read(pkg) or "{}").get("scripts") or {}) if os.path.isfile(pkg) else {}
        except ValueError:
            scripts = {}
        for name, line in scripts.items():
            if "deploy" not in name or not isinstance(line, str):
                continue
            ref = _referenced_file(folder, line)
            text = line + "\n" + (_read(ref) if ref else "")
            about = f"`{name}`: {line}" + (("\n" + _header(_read(ref))) if ref else "")
            out.append(_candidate(folder, f"npm run {name}", text, about, parts))
    return out


def fingerprint(folder: str, command: str) -> str:
    """What the person confirmed: the script file's bytes, or the package.json line plus the file it calls."""
    h = hashlib.sha256()
    if command.startswith("./"):
        h.update(_read(os.path.join(folder, command[2:])).encode())
    elif command.startswith("npm run "):
        name = command[len("npm run "):]
        try:
            line = (json.loads(_read(os.path.join(folder, "package.json")) or "{}").get("scripts") or {}).get(name, "")
        except ValueError:
            line = ""
        h.update(str(line).encode())
        ref = _referenced_file(folder, str(line))
        if ref:
            h.update(b"\0" + _read(ref).encode())
    return h.hexdigest()


# ---- part 2: running a confirmed deploy ------------------------------------------------------------
import asyncio as _asyncio                                             # noqa: E402
import time as _time                                                   # noqa: E402
import traceback as _traceback                                         # noqa: E402

DEPLOY_TIMEOUT_S = 30 * 60
#: A merged fix waits in `deploy-wait`; a revert Glyph merged after a failed beta test, in `revert-wait`.
WAITING = ("deploy-wait", "revert-wait")
LOCK_REF = "refs/heads/glyph/deploy-lock"
LOCK_STALE_S = DEPLOY_TIMEOUT_S + 10 * 60
TAIL_LINES = 40
_SECRET_LINE = re.compile(r"(?i)(key|token|secret|password)\s*[=:]")
#: The deploy runs with no terminal: a prompt fails instead of waiting for a person nobody asked.
NO_TERMINAL = {"GIT_TERMINAL_PROMPT": "0", "SSH_ASKPASS": "", "DISPLAY": "",
               "GIT_SSH_COMMAND": "ssh -o BatchMode=yes"}


async def _git(cwd: str, *args: str) -> tuple[int, str, str]:
    proc = await _asyncio.create_subprocess_exec(
        "git", "-C", cwd, *args, stdout=_asyncio.subprocess.PIPE, stderr=_asyncio.subprocess.PIPE,
        stdin=_asyncio.subprocess.DEVNULL, env={**os.environ, **NO_TERMINAL})
    out, err = await proc.communicate()
    return proc.returncode, out.decode(errors="replace").strip(), err.decode(errors="replace").strip()


async def honest_folders(folders: list[tuple[str, str]], *, git=None) -> tuple[bool, str, list[str]]:
    """Whether every folder the deploy reads is exactly what was merged (approach A, the person's choice).

    For each git folder: nothing uncommitted (ignored files such as api.env are fine), on the required
    branch when one is given, an upstream, not ahead of it. A folder only BEHIND is fast-forwarded —
    the one change Glyph makes in the person's folders. Never stash, reset, checkout or commit.
    (ok, reason, notes)."""
    run = git or _git
    notes: list[str] = []
    for path, required in folders:
        name = os.path.basename(path.rstrip("/")) or path
        rc, inside, _e = await run(path, "rev-parse", "--is-inside-work-tree")
        if rc != 0 or inside != "true":
            notes.append(f"{name} is not a git repository, so it was not checked")
            continue
        rc, out, _e = await run(path, "status", "--porcelain")
        dirty = [ln for ln in out.splitlines() if ln.strip()]
        if dirty:
            return False, f"{name} has {len(dirty)} uncommitted file(s)", notes
        _rc, cur, _e = await run(path, "rev-parse", "--abbrev-ref", "HEAD")
        if required and cur != required:
            return False, f"{name} is on {cur}, not {required}", notes
        rc, upstream, _e = await run(path, "rev-parse", "--abbrev-ref", "@{u}")
        if rc != 0 or not upstream:
            # A branch made without `-u` tracks nothing, though origin has it (30/11: every `beta` of the
            # person's): origin's branch of the same name is what was merged.
            rc, _o, _e = await run(path, "ls-remote", "--exit-code", "--heads", "origin", cur)
            if rc != 0:
                return False, f"{name}'s branch {cur} has no upstream, and origin has no {cur}", notes
            upstream = f"origin/{cur}"
        remote, _, branch = upstream.partition("/")
        rc, _o, err = await run(path, "fetch", "--quiet", remote, f"+refs/heads/{branch}:refs/remotes/{upstream}")
        if rc != 0:
            return False, f"{name} could not fetch {upstream} ({err[:200]})", notes
        _rc, counts, _e = await run(path, "rev-list", "--left-right", "--count", f"HEAD...{upstream}")
        try:
            ahead, behind = (int(x) for x in counts.split())
        except ValueError:
            return False, f"{name}: could not compare with {upstream}", notes
        if ahead:
            return False, f"{name} has {ahead} commit(s) not on {upstream}", notes
        if behind:
            rc, _o, err = await run(path, "merge", "--ff-only", "--quiet", upstream)
            if rc != 0:
                return False, f"{name} could not fast-forward to {upstream} ({err[:200]})", notes
            notes.append(f"{name} fast-forwarded to {upstream}")
    return True, "", notes


def excerpt(output: str, n: int = TAIL_LINES) -> str:
    lines = [ln for ln in (output or "").splitlines() if not _SECRET_LINE.search(ln)]
    return "\n".join(lines[-n:])


async def run_deploy(deploy: dict, *, run=None, timeout_s: float = DEPLOY_TIMEOUT_S) -> dict:
    if run is None:
        from glyph.tools.captured import run_shell_captured as run
    try:
        async with _asyncio.timeout(timeout_s):
            code, output = await run(deploy["command"], cwd=deploy["folder"], env=dict(NO_TERMINAL))
    except TimeoutError:
        return {"ok": False, "exit": -1, "tail": "timed out after 30 minutes"}
    return {"ok": code == 0, "exit": int(code), "tail": excerpt(output)}


async def take_lock(mgr, slug: str, *, clock=_time.time) -> bool:
    """The deploy lock on GitHub: creating a ref is atomic — it fails when the ref exists. A lock older
    than LOCK_STALE_S (its commit's date) is a Glyph that went down mid-deploy, and is taken over."""
    made = await mgr.lock_commit(slug, f"Glyph deploy lock {int(clock())}")
    if not made.get("ok"):
        return False
    got = await mgr.create_ref(slug, LOCK_REF, made["sha"])
    if got.get("ok"):
        return True
    if not got.get("exists"):
        return False
    cur = await mgr.get_ref(slug, LOCK_REF)
    if cur.get("ok") and cur.get("date") is not None and clock() - cur["date"] > LOCK_STALE_S:
        await mgr.delete_ref(slug, LOCK_REF)
        return bool((await mgr.create_ref(slug, LOCK_REF, made["sha"])).get("ok"))
    return False


async def release_lock(mgr, slug: str) -> None:
    try:
        await mgr.delete_ref(slug, LOCK_REF)
    except Exception:                                  # noqa: BLE001 — a stale lock expires anyway
        _traceback.print_exc()


def default_lock_slug(deploy: dict, parts: list[dict]) -> str:
    """Where the lock lives — the same answer on every Glyph: the deploy folder's own GitHub repository
    when it is one of the covered parts' repositories, else the alphabetically first of those."""
    covered = sorted(p["repo_slug"] for p in parts if p.get("repo_slug") and p["name"] in (deploy.get("parts") or []))
    import subprocess
    try:
        url = subprocess.run(["git", "-C", deploy["folder"], "remote", "get-url", "origin"], capture_output=True,
                             text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        url = ""
    # HTTPS or SSH (`git@github.com:owner/name.git`) — the person's own checkouts are usually SSH.
    m = re.search(r"github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", url)
    own = f"{m.group(1)}__{m.group(2)}" if m else ""
    return own if own in covered else (covered[0] if covered else "")


class DeployStage:
    """One deploy at a time per Glyph; it takes no model slot. Rows wait in `deploy-wait`."""

    def __init__(self, desk, *, run=None, honest=honest_folders):
        self.desk = desk
        self.run = run
        self.honest = honest
        self.fingerprint = fingerprint
        self.lock_slug = default_lock_slug
        self._task: _asyncio.Task | None = None
        self._said: dict[tuple[str, int], str] = {}     # what each waiting issue was last told

    async def join(self) -> None:
        if self._task is not None:
            await self._task

    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    async def tick(self, mgr, repos: list[dict], instance: str) -> None:
        if self.busy():
            return
        await self._orphans(mgr, repos, instance)
        if self.desk.model_busy():
            return                                 # never swap beta under a run that is looking at it
        job = await self._next(repos)
        if job is not None:
            self._task = _asyncio.create_task(self._deploy(mgr, *job, instance))

    async def _orphans(self, mgr, repos: list[dict], instance: str) -> None:
        """Merged work no deploy will ever pick up — the deploy was removed, its part unticked, or the
        repository moved off Fix on beta — must not wait for ever, saying "it deploys beta next"."""
        from glyph.github.desk import NEEDS_HUMAN
        from glyph.github.desk_fix import FIXING, PROPOSED, SHIPPED
        db = self.desk.db
        for r in repos:
            dep = await self.desk.covering_deploy(r) if r.get("desk_mode") == "fix" else None
            if dep is not None:
                continue
            branch = r.get("desk_branch") or ""
            for row in await db.list_desk_issues(r["slug"], state="deploy-wait"):
                await self.desk.fix._end(mgr, r, row, instance, state="shipped", heading="Fixed",
                                         lines=[f"Merged to `{branch}` in #{row.get('pr_number')}."],
                                         add=(SHIPPED,), remove=(FIXING, PROPOSED, "glyph:answered"), stopped_why="")
                await mgr.close_issue_rest(r["slug"], row["number"], "")
            for row in await db.list_desk_issues(r["slug"], state="revert-wait"):
                await self.desk.fix._end(mgr, r, row, instance, state="needs-human",
                                         heading="The fix is reverted but not deployed to beta — a person needs to look",
                                         lines=[row.get("reason") or ""], add=(NEEDS_HUMAN,))

    async def _next(self, repos: list[dict]):
        db = self.desk.db
        for pid in sorted({r.get("desk_project_id") or "" for r in repos if r.get("desk_mode") == "fix"}):
            parts = await db.list_parts(pid)
            for dep in await db.list_desk_deploys(pid):
                if dep.get("state") != "ok":
                    continue
                covered = {p.get("repo_slug") for p in parts if p["name"] in (dep.get("parts") or [])}
                waiting = [(r, row) for r in repos if r["slug"] in covered
                           for st in WAITING for row in await db.list_desk_issues(r["slug"], state=st)]
                if waiting:
                    return dep, parts, waiting
        return None

    async def _notify(self, waiting, text: str) -> None:
        """Why each waiting issue is not deployed — for the Issue desk tab, never the issue: a folder on the
        wrong branch or a failed script is Glyph's business, and the issue already says the fix is merged
        and deploys next (30/11). Written once, not on every tick."""
        for repo, row in waiting:
            key = (repo["slug"], row["number"])
            if self._said.get(key) == text:
                continue
            self._said[key] = text
            await self.desk.db.put_desk_issue(repo["slug"], row["number"], stopped_why=text)

    async def _deploy(self, mgr, dep: dict, parts: list[dict], waiting, instance: str) -> None:
        db = self.desk.db
        try:
            if self.fingerprint(dep["folder"], dep["command"]) != dep.get("fingerprint"):
                await db.set_desk_deploy_state(dep["id"], "failed")
                await self._notify(waiting, "the deploy script changed since it was confirmed — "
                                   "confirm it again")
                return
            slug = self.lock_slug(dep, parts)
            if not slug or not await take_lock(mgr, slug, clock=self.desk.clock):
                return                                         # another Glyph is deploying this beta
            try:
                await self._deploy_locked(mgr, dep, parts, waiting, instance)
            finally:
                await release_lock(mgr, slug)
        except Exception:                                      # noqa: BLE001 — never leave rows deploying
            _traceback.print_exc()
            for repo, row in waiting:
                now = await db.get_desk_issue(repo["slug"], row["number"]) or {}
                if now.get("state") == "deploying":
                    await db.put_desk_issue(repo["slug"], row["number"], state=row["state"])

    async def _deploy_locked(self, mgr, dep, parts, waiting, instance) -> None:
        import uuid
        db = self.desk.db
        fix_branch = {r["slug"]: r.get("desk_branch") or "" for r, _row in waiting}
        for r in await db.list_desk_repos():
            if r.get("desk_mode") == "fix":
                fix_branch.setdefault(r["slug"], r.get("desk_branch") or "")
        # Only the parts this deploy sends (30/11: every part of the project was checked, so a part the
        # script never reads — acme.example — stopped a deploy of three others).
        sent = set(dep.get("parts") or [])
        folders = [(p["root_dir"], fix_branch.get(p.get("repo_slug") or "", ""))
                   for p in parts if p.get("root_dir") and p["name"] in sent]
        folders.append((dep["folder"], ""))
        ok, why, _notes = await self.honest(folders)
        if not ok:
            await self._notify(waiting, f"not deployed: {why}")
            return
        # The fast-forward above may have changed the script: what runs must be what was confirmed.
        if self.fingerprint(dep["folder"], dep["command"]) != dep.get("fingerprint"):
            await db.set_desk_deploy_state(dep["id"], "failed")
            await self._notify(waiting, "the deploy script changed since it was confirmed — "
                               "confirm it again")
            return
        commits = {}
        for path, _req in folders:
            rc, sha, _e = await _git(path, "rev-parse", "HEAD")
            if rc == 0:
                commits[os.path.basename(path.rstrip("/"))] = sha
        issues = [[r["slug"], row["number"]] for r, row in waiting]
        run_id = uuid.uuid4().hex
        was = {(r["slug"], row["number"]): row["state"] for r, row in waiting}
        for r, row in waiting:
            await db.put_desk_issue(r["slug"], row["number"], state="deploying")
        await db.add_deploy_run(id=run_id, deploy_id=dep["id"], started_at=self.desk.clock(), commits=commits,
                                issues=issues)
        res = await run_deploy(dep, run=self.run)
        await db.finish_deploy_run(run_id, ended_at=self.desk.clock(), exit_code=res["exit"], tail=res["tail"],
                                   state="ok" if res["ok"] else "failed")
        if not res["ok"]:
            await db.set_desk_deploy_state(dep["id"], "failed")
            for r, row in waiting:
                await db.put_desk_issue(r["slug"], row["number"], state=was[(r["slug"], row["number"])])
            last = " / ".join(ln.strip() for ln in (res["tail"] or "").splitlines()[-3:] if ln.strip())[-300:]
            await self._notify(waiting,
                               f"the deploy script failed (exit {res['exit']})" + (f": {last}" if last else "")
                               + " — confirm the deploy again once it works")
            return
        at = _time.strftime("%H:%M UTC", _time.gmtime(self.desk.clock()))
        for r, row in waiting:
            if was[(r["slug"], row["number"])] == "revert-wait":
                await self.desk.beta.after_revert_deployed(mgr, r, row, instance)
                continue
            others = [f"#{n}" if s == r["slug"] else f"{s.replace('__', '/')}#{n}" for s, n in issues
                      if (s, n) != (r["slug"], row["number"])]
            together = f" together with {', '.join(others)}" if others else ""
            await db.put_desk_issue(r["slug"], row["number"], state="beta-testing", stopped_why="")
            fresh = await db.get_desk_issue(r["slug"], row["number"]) or row
            await self.desk.fix.status(mgr, r, fresh, instance, state="beta-testing",
                                       heading="The fix is deployed to beta",
                                       lines=[f"Deployed to beta at {at}{together}. Testing it there next."])

    async def recover(self, mgr, repos: list[dict], instance: str) -> None:
        """A deploy left running by a restart: unknown outcome, lock released, rows deploy again."""
        db = self.desk.db
        for pid in sorted({r.get("desk_project_id") or "" for r in repos if r.get("desk_mode") == "fix"}):
            parts = await db.list_parts(pid)
            for dep in await db.list_desk_deploys(pid):
                for run in await db.list_deploy_runs(dep["id"], state="running"):
                    await db.finish_deploy_run(run["id"], state="unknown", ended_at=self.desk.clock())
                    slug = self.lock_slug(dep, parts)
                    if slug:
                        await release_lock(mgr, slug)
        for r in repos:
            for row in await db.list_desk_issues(r["slug"], state="deploying"):
                # The issue still reads "merged, deployed next", which is true; why is for the tab.
                await db.put_desk_issue(r["slug"], row["number"], state="deploy-wait",
                                        stopped_why="Glyph restarted during a deploy — check beta; it deploys again")
