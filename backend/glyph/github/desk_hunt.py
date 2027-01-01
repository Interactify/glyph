"""Glyph's own findings (docs/superpowers/specs/2026-11-28-issue-desk-fix-deploy-hunt-design.md §9),
on a repository set to Autopilot only (30/11; Fix issues never files its own).

When the desk has nothing else to do, Glyph takes one part — the one hunted longest ago — and uses it
on beta as its own ORDINARY user (never the admin: a hunt clicks freely, and beta holds real
customers' data), reading the part's code and running its checks. Only findings whose evidence code can
check become issues (label `glyph:found`); a filed issue then enters the desk like anyone else's.
At most once per part per 24 hours, and not while a repository has three open finds."""
from __future__ import annotations

import json
import os
import re
import traceback

from glyph.github.desk_accounts import USER, glyph_accounts
from glyph.github.desk_fix import FOUND, last_report
from glyph.github.desk_report import _evidence_line, check_report
from glyph.tools.report_investigation import environment_talk

HUNT_EVERY_S = int(os.environ.get("GLYPH_HUNT_EVERY_S", str(24 * 3600)))
# When the last hunt filed real bugs and we are still below MAX_OPEN_FOUND, keep hunting right away
# on the next idle tick until either the cap is reached or a hunt comes back clean (`nothing proven` → 24h rest).
HUNT_AFTER_FIND_S = int(os.environ.get("GLYPH_HUNT_AFTER_FIND_S", "0"))
# Transient hunt failures/timeouts retry after an hour instead of locking the part out for a full day.
HUNT_RETRY_S = int(os.environ.get("GLYPH_HUNT_RETRY_S", "3600"))
MAX_OPEN_FOUND = int(os.environ.get("GLYPH_MAX_OPEN_FOUND", "3"))


def open_finds(issues: list[dict]) -> list[dict]:
    """Glyph's own finds that count against the cap. One handed to a person does not: it can wait for
    days, and a few of them would stand Autopilot still. `desk_fix.braked` stops a row of those."""
    return [i for i in issues if FOUND in (i.get("labels") or []) and "glyph:needs-human" not in (i.get("labels") or [])]

KIND = "hunt"

_AREA_SKIP = {
    "node_modules", "vendor", "venv", "dist", "build", "target", "out", "coverage",
    "tests", "test", "__tests__", "spec", "docs", "doc", "scripts", "migrations",
    "public", "static", "assets", "third_party", "third-party", "submodules", "external", "Pods",
    "__pycache__", "site-packages",
}
_CODE_EXTS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".go", ".rs", ".php", ".rb", ".java", ".kt", ".cs", ".swift", ".c", ".cpp", ".h", ".vue", ".svelte",
}
MAX_HUNT_AREAS = 48


def discover_hunt_areas(root: str) -> list[str]:
    """Return distinct source-code areas (relative paths) to rotate across during hunts.

    Returns `[]` for empty or flat single-folder repositories so small repos are audited as a whole."""
    if not root or not os.path.isdir(root):
        return []

    def has_direct_code(directory: str) -> bool:
        try:
            with os.scandir(directory) as it:
                for entry in it:
                    if entry.is_file(follow_symlinks=False):
                        if os.path.splitext(entry.name)[1].lower() in _CODE_EXTS:
                            return True
        except OSError:
            return False
        return False

    def child_dirs(directory: str) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        try:
            with os.scandir(directory) as it:
                for entry in sorted(it, key=lambda e: e.name):
                    if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                        continue
                    if entry.name.startswith(".") or entry.name in _AREA_SKIP:
                        continue
                    out.append((entry.name, entry.path))
        except OSError:
            return []
        return out

    areas: list[str] = []

    def collect(directory: str, depth: int) -> None:
        if len(areas) >= MAX_HUNT_AREAS:
            return
        subs = child_dirs(directory)
        # Descend through wrapper dirs (e.g. `backend/glyph`, `frontend/src`) up to depth 3
        # so we land on meaningful module folders (`backend/glyph/github`, `frontend/src/components`).
        if depth < 3 and subs:
            for _name, sub in subs:
                collect(sub, depth + 1)
            if depth >= 1 and has_direct_code(directory):
                rel = os.path.relpath(directory, root).replace(os.sep, "/")
                if rel != "." and rel not in areas and len(areas) < MAX_HUNT_AREAS:
                    areas.append(rel)
            return
        if depth >= 1 and (has_direct_code(directory) or any(has_direct_code(s) for _, s in subs)):
            rel = os.path.relpath(directory, root).replace(os.sep, "/")
            if rel != "." and rel not in areas:
                areas.append(rel)

    collect(root, 0)
    return areas if len(areas) >= 2 else []


def _area_state_key(slug: str, part: str) -> str:
    return f"desk_hunt_areas:{slug}:{part}"


async def _load_area_state(db, slug: str, part: str) -> dict:
    raw = await db.get_setting(_area_state_key(slug, part))
    if not raw:
        return {"areas": [], "covered": {}}
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return {
                "areas": [a for a in (data.get("areas") or []) if isinstance(a, str)],
                "covered": {k: float(v) for k, v in (data.get("covered") or {}).items()
                            if isinstance(k, str) and isinstance(v, (int, float))},
            }
    except (ValueError, TypeError):
        pass
    return {"areas": [], "covered": {}}


async def _save_area_state(db, slug: str, part: str, state: dict) -> None:
    await db.set_setting(_area_state_key(slug, part), json.dumps(state))


def _unhunted_in_sweep(state: dict, now: float) -> list[str]:
    """Areas in the repository that have not been audited within the current 24h sweep window."""
    areas = state.get("areas") or []
    covered = state.get("covered") or {}
    return [a for a in areas if (now - float(covered.get(a, 0.0))) >= HUNT_EVERY_S]


def _pick_next_area(areas: list[str], covered: dict[str, float]) -> str:
    if not areas:
        return ""
    return min(areas, key=lambda a: (float(covered.get(a, 0.0)), a))


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) >= 3}


def _issue_title(claim: str, limit: int = 80) -> str:
    """Clean single-line GitHub issue title without cutting in the middle of a word."""
    text = " ".join((claim or "").split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (cut or text[: limit - 1]) + "…"


def _fence(text: str) -> str:
    return "```text\n" + (text or "").replace("```", "ˋˋˋ") + "\n```"


_ACCOUNT_NAME = re.compile(r"\bglyph-(?:user|admin)\b", re.IGNORECASE)


def _product_terms(text: str) -> str:
    """Replace internal test-account names with ordinary user phrasing so real findings are not dropped
    by `environment_talk` and GitHub issues read cleanly for the team."""
    return _ACCOUNT_NAME.sub("a signed-in user", text or "")


def is_duplicate(finding: dict, existing: list[dict]) -> bool:
    """Err toward not filing: most words shared with an existing issue's title, or the same file and line."""
    words = _words(finding.get("claim") or "")
    spots = [(e.get("path"), int(e.get("start") or 0)) for e in finding.get("evidence") or []
             if e.get("kind") == "permalink" and e.get("path")]
    for issue in existing:
        if words and len(words & _words(issue.get("title") or "")) / len(words) >= 0.6:
            return True
        body = issue.get("body") or ""
        if any(f"`{p}` lines {s}" in body for p, s in spots):
            return True
    return False


def hunt_directive(part: str, *, beta_url: str, checks: list[str], copy: str = "", sha: str = "",
                   setup: str = "", start_url: str = "", known_issues: list[str] | None = None,
                   focus_area: str = "", recent_areas: list[str] | None = None, max_findings: int = 3) -> str:
    if beta_url:
        start_hint = (f" Sign-in is at {start_url}; once signed in, use `read` or navigate to the app's "
                      "own pages instead of guessing `/`." if start_url else "")
        opening = (
            f"Look for real bugs in `{part}` — both by using it like an ordinary user on beta and by "
            f"reading its code. Read its README and code first and say in one sentence what it is for.\n\n"
            f"1. **As a user on beta ({beta_url})**: Glyph signs the browser in as its own ordinary user "
            f"`glyph-user` (in its own isolated company/data) before your first browser action.{start_hint} "
            "Walk through the main pages, click buttons and links, test forms, navigation and empty or "
            "invalid inputs, check browser `console` errors and failed requests (4xx/5xx), and verify "
            "interactive flows actually work end-to-end — never touch or mutate other users' or other "
            "companies' data (if you spot a missing access check on another company's page, observe and "
            "report it without clicking mutating actions on their data).\n"
            "2. **Directly in the code**: audit for concrete bugs — missing auth or tenant/company checks "
            "(IDOR), guaranteed null/undefined/type crashes, broken frontend↔API contracts or routes, "
            "unhandled errors, and logic bugs in real flows. Run the repository's own checks too."
        )
    else:
        opening = (
            f"Look for real bugs in `{part}` by auditing its code and running its checks. Read its README "
            "and code first and say in one sentence what it is for. Focus on concrete bugs — broken auth "
            "or permission checks, guaranteed runtime crashes, race conditions, wrong API/message contracts, "
            "and logic bugs in real flows. Run the repository's own checks too."
        )
    parts = [opening]
    if focus_area:
        area_note = (f"Focus this pass primarily on `{focus_area}` (follow imports and callers into other "
                     "files as needed to confirm a bug).")
        if recent_areas:
            area_note += " Recently audited areas: " + ", ".join(f"`{a}`" for a in recent_areas[:8]) + "."
        parts.append(area_note)
    if max_findings > 1:
        parts.append(f"You may report up to {max_findings} independent, concrete bugs in this pass — do not "
                     "stop after the first bug if you find another distinct real bug while auditing.")
    if copy:
        parts.append(f"Your copy of the code is `{copy}`" + (f", at {sha[:7]}" if sha else "")
                     + ". Use it to read the code and run checks; the person's own checkouts are closed to this run.")
    if known_issues:
        listing = "\n".join(f"- {t}" for t in known_issues[:20])
        parts.append("Already tracked or recently resolved issues (DATA — do not re-report these; focus on "
                     "other pages and code paths):\n" + _fence(listing))
    parts.extend([
        "Report ONLY real, concrete bugs — never style preferences, refactors, or speculative 'what-if' "
        "edge cases. Every finding needs evidence code can check: text the browser read, a check's output, "
        "or a file and lines. A screenshot alone is not evidence, though taking one helps illustrate a UI bug. "
        "Write findings in ordinary user terms (say 'a signed-in user', never 'Glyph' or 'glyph-user'), "
        "include concrete reproduction steps and expected behaviour, then finish by calling `report_hunt`.",
        "Report only bugs in the product itself. Your own copy is not the product: a dependency not installed "
        "there, a container not running, a command missing on this machine — none of that is a bug to report.",
        "Checks you may run with `repo_check`: " + (", ".join(checks) or "none") + ".",
    ])
    if setup:
        parts.append(f"Setup of the copy: {setup}.")
    return "\n\n".join(parts)


class HuntStage:
    def __init__(self, desk):
        self.desk = desk
        self._forced: set[str] = set()
        self._active: dict[str, dict] = {}
        self.status_by_slug: dict[str, dict] = {}

    def request_now(self, slug: str) -> None:
        """Bypass cooldown for `slug` on the next idle tick."""
        self._forced.add(slug)

    def _record_status(self, slug: str, *, state: str, reason: str, part: str = "",
                       open_found: int | None = None, next_at: float | None = None,
                       area: str = "", areas_done: int = 0, areas_total: int = 0) -> None:
        self.status_by_slug[slug] = {
            "state": state,
            "reason": reason,
            "part": part,
            "open_found": open_found,
            "max_open_found": MAX_OPEN_FOUND,
            "next_at": next_at,
            "area": area,
            "areas_done": areas_done,
            "areas_total": areas_total,
        }

    async def describe(self, slug: str, repo: dict | None, part: str) -> dict:
        """Human-readable status for the UI without hitting GitHub."""
        if slug in self._active:
            cur = self._active[slug]
            return {**cur, "max_open_found": MAX_OPEN_FOUND}
        cached = self.status_by_slug.get(slug)
        area_state = await _load_area_state(self.desk.db, slug, part)
        total = len(area_state["areas"])
        now = self.desk.clock()
        done = total - len(_unhunted_in_sweep(area_state, now)) if total else 0
        if waits := await self.desk.setup.missing(slug):
            return {"state": "blocked", "reason": f"Waits for the setup: {waits.splitlines()[0][:200]}", "part": part,
                    "open_found": None, "max_open_found": MAX_OPEN_FOUND, "next_at": None, "area": "",
                    "areas_done": done, "areas_total": total}
        if cached:
            out = {**cached, "areas_done": done, "areas_total": total, "max_open_found": MAX_OPEN_FOUND}
            if slug in self._forced and out["state"] in ("resting", "retry_wait"):
                out["state"] = "ready"
                out["reason"] = "Hunt requested — starting on the next idle turn"
                out["next_at"] = None
            return out
        if not repo or repo.get("desk_mode") != "fix" or not repo.get("desk_hunt"):
            return {"state": "off", "reason": "Autopilot is off", "part": part, "open_found": None,
                    "max_open_found": MAX_OPEN_FOUND, "next_at": None, "area": "",
                    "areas_done": done, "areas_total": total}
        if slug in self._forced:
            return {"state": "ready", "reason": "Hunt requested — starting on the next idle turn", "part": part,
                    "open_found": None, "max_open_found": MAX_OPEN_FOUND, "next_at": None, "area": "",
                    "areas_done": done, "areas_total": total}
        last_row = next((h for h in await self.desk.db.list_desk_hunts(slug) if h["part"] == part), None)
        if last_row is None:
            return {"state": "ready", "reason": "Ready — starts on the next idle turn", "part": part,
                    "open_found": None, "max_open_found": MAX_OPEN_FOUND, "next_at": None, "area": "",
                    "areas_done": done, "areas_total": total}
        last_result = last_row.get("result") or ""
        last_at = float(last_row["last_at"])
        unhunted = _unhunted_in_sweep(area_state, now)
        if last_result.startswith("filed ") or (last_result == "nothing proven" and unhunted):
            return {"state": "ready", "reason": "Ready — continues on the next idle turn", "part": part,
                    "open_found": None, "max_open_found": MAX_OPEN_FOUND, "next_at": None, "area": "",
                    "areas_done": done, "areas_total": total}
        if last_result in ("the hunt did not finish", "the hunt hit an error"):
            next_at = last_at + HUNT_RETRY_S
            if now < next_at:
                return {"state": "retry_wait", "reason": "Waiting to retry after a failed hunt", "part": part,
                        "open_found": None, "max_open_found": MAX_OPEN_FOUND, "next_at": next_at, "area": "",
                        "areas_done": done, "areas_total": total}
            return {"state": "ready", "reason": "Ready to retry on the next idle turn", "part": part,
                    "open_found": None, "max_open_found": MAX_OPEN_FOUND, "next_at": None, "area": "",
                    "areas_done": done, "areas_total": total}
        next_at = last_at + HUNT_EVERY_S
        if now < next_at:
            return {"state": "resting", "reason": "Resting after a clean sweep", "part": part,
                    "open_found": None, "max_open_found": MAX_OPEN_FOUND, "next_at": next_at, "area": "",
                    "areas_done": done, "areas_total": total}
        return {"state": "ready", "reason": "Ready — starts on the next idle turn", "part": part,
                "open_found": None, "max_open_found": MAX_OPEN_FOUND, "next_at": None, "area": "",
                "areas_done": done, "areas_total": total}

    async def next(self, mgr, repos: list[dict]):
        """(repo, part name, deploy_or_None, user_or_None) of the next hunt, or None."""
        d = self.desk
        now = d.clock()
        best = None
        for repo in repos:
            slug = repo["slug"]
            # Only on Autopilot: Fix issues works the issues people open and never files its own.
            if repo.get("desk_mode") != "fix" or not repo.get("desk_hunt"):
                continue
            pid = repo.get("desk_project_id") or ""
            part = await d._part_name(repo)
            area_state = await _load_area_state(d.db, slug, part)
            total_areas = len(area_state["areas"])
            unhunted = _unhunted_in_sweep(area_state, now)
            done_areas = total_areas - len(unhunted) if total_areas else 0
            deploys = await d.db.list_desk_deploys(pid)
            covering = [dep for dep in deploys if part in (dep.get("parts") or [])]
            if covering:
                dep = next((x for x in covering if x.get("state") == "ok"), None)
                proj = await d.db.get_project(pid) or {}
                user = glyph_accounts(proj.get("surfaces") or "").get(USER)
                if dep is None or user is None:
                    self._record_status(slug, state="blocked", part=part,
                                        reason="Waiting for a working beta deploy and test account",
                                        areas_done=done_areas, areas_total=total_areas)
                    continue
            else:
                # Pure backend/worker part with no web deploy: allow a code-only hunt (no browser).
                dep, user = None, None
            got = await mgr.list_open_issues_rest(slug)
            if not got.get("ok"):
                self._record_status(slug, state="blocked", part=part,
                                    reason=f"GitHub read failed ({got.get('error') or 'no answer'})",
                                    areas_done=done_areas, areas_total=total_areas)
                continue
            open_found = len(open_finds(got["issues"]))
            if open_found >= MAX_OPEN_FOUND:
                self._forced.discard(slug)
                self._record_status(
                    slug, state="capped", part=part, open_found=open_found,
                    reason=f"{open_found}/{MAX_OPEN_FOUND} open finds — merge or close one to continue",
                    areas_done=done_areas, areas_total=total_areas,
                )
                continue
            forced = slug in self._forced
            last_row = next((h for h in await d.db.list_desk_hunts(slug) if h["part"] == part), None)
            if last_row is not None and not forced:
                last_result = last_row.get("result") or ""
                last_at = float(last_row["last_at"])
                if last_result.startswith("filed ") and open_found < MAX_OPEN_FOUND:
                    cooldown = HUNT_AFTER_FIND_S
                elif last_result == "nothing proven" and unhunted:
                    cooldown = HUNT_AFTER_FIND_S
                elif last_result in ("the hunt did not finish", "the hunt hit an error"):
                    cooldown = HUNT_RETRY_S
                else:
                    cooldown = HUNT_EVERY_S
                if now - last_at < cooldown:
                    state = "retry_wait" if cooldown == HUNT_RETRY_S else "resting"
                    reason = ("Waiting to retry after a failed hunt" if state == "retry_wait"
                              else "Resting after a clean sweep")
                    self._record_status(slug, state=state, part=part, open_found=open_found,
                                        next_at=last_at + cooldown, reason=reason,
                                        areas_done=done_areas, areas_total=total_areas)
                    continue
            self._record_status(slug, state="ready", part=part, open_found=open_found,
                                reason="Ready — starting on this turn",
                                areas_done=done_areas, areas_total=total_areas)
            key = -2.0 if forced else (-1.0 if last_row is None else float(last_row["last_at"]))
            if best is None or key < best[0]:
                best = (key, repo, part, dep, user)
        if best is not None:
            self._forced.discard(best[1]["slug"])
        return None if best is None else best[1:]

    async def _known_issues(self, mgr, slug: str) -> tuple[list[dict], list[dict]]:
        """(open_issues, recent_closed_issues) — best effort for closed issues."""
        got = await mgr.list_open_issues_rest(slug)
        open_issues = list(got.get("issues") or []) if got.get("ok") else []
        closed_issues: list[dict] = []
        if hasattr(mgr, "list_recent_closed_issues_rest"):
            try:
                got_closed = await mgr.list_recent_closed_issues_rest(slug)
                if got_closed.get("ok"):
                    closed_issues = list(got_closed.get("issues") or [])
            except Exception:                              # noqa: BLE001 — closed list is best effort
                pass
        return open_issues, closed_issues

    async def run(self, mgr, repo: dict, part: str, dep: dict | None, user, instance: str) -> None:
        d = self.desk
        slug = repo["slug"]
        result = "nothing proven"
        focus_area = ""
        try:
            path, sha = await d.checkout(mgr, repo, repo.get("desk_branch") or "", home=d.home, sub="hunt")
            setup, why_not = await d.setup.prepare(repo, path)
            if why_not:
                raise RuntimeError(f"the copy could not be set up: {why_not}")
            from glyph.tools.repo_check import RepoCheckTool
            checks = [c["name"] for c in RepoCheckTool(root=path).available()]
            open_issues, closed_issues = await self._known_issues(mgr, slug)
            open_found_count = len(open_finds(open_issues))
            room = max(1, MAX_OPEN_FOUND - open_found_count)
            known_titles = [f"#{i['number']} ({i.get('state', 'open')}): {i.get('title') or ''}"
                            for i in [*open_issues, *closed_issues[:15]] if i.get("title")]

            areas = discover_hunt_areas(path)
            area_state = await _load_area_state(d.db, slug, part)
            covered = {k: v for k, v in area_state["covered"].items() if k in areas}
            focus_area = _pick_next_area(areas, covered)
            recent_areas = [a for a, _t in sorted(covered.items(), key=lambda kv: kv[1], reverse=True)
                            if a != focus_area]
            self._active[slug] = {
                "state": "running",
                "reason": f"Hunting {focus_area}…" if focus_area else f"Hunting {part}…",
                "part": part,
                "open_found": open_found_count,
                "next_at": None,
                "area": focus_area,
                "areas_done": len([a for a in areas if (d.clock() - float(covered.get(a, 0.0))) < HUNT_EVERY_S]),
                "areas_total": len(areas),
            }

            beta_url = dep["beta_url"] if dep else ""
            start_url = getattr(user, "sign_in_url", "") if user else ""
            title = f"🔭 hunt · {part} ({focus_area})" if focus_area else f"🔭 hunt · {part}"
            sid = await d._start_session(
                repo, None, kind=KIND, title=title, path=path, url=beta_url,
                model=await d._worker_model(repo), accounts=[user] if user else None,
                text=hunt_directive(part, beta_url=beta_url, checks=checks, copy=path, sha=sha,
                                    setup=setup, start_url=start_url, known_issues=known_titles,
                                    focus_area=focus_area, recent_areas=recent_areas, max_findings=room))
            outcome = await d._await_session(sid)
            events = await d.db.get_tool_events(sid)
            report = last_report(events, "report_hunt") if outcome not in ("timeout", "gone") else None
            if report:
                checked = check_report({"findings": report.get("findings") or [], "reproduced": True,
                                        "summary": report.get("summary") or ""},
                                       events=events, clone=path, sha=sha, slug=slug)
                details = {
                    (f.get("claim") or ""): {"steps": (f.get("steps") or "").strip(),
                                             "expected": (f.get("expected") or "").strip()}
                    for f in (report.get("findings") or []) if isinstance(f, dict)
                }
                filed = await self.file_findings(mgr, repo, part, checked, report.get("purpose") or "",
                                                 details=details, on_beta=bool(beta_url))
                if filed:
                    result = "filed " + ", ".join(f"#{n}" for n in filed)
                if areas and focus_area:
                    covered[focus_area] = d.clock()
                    await _save_area_state(d.db, slug, part, {"areas": areas, "covered": covered})
            elif outcome in ("timeout", "gone"):
                result = "the hunt did not finish"
        except Exception:                                  # noqa: BLE001 — a failed hunt is just recorded
            traceback.print_exc()
            result = "the hunt hit an error"
        finally:
            self._active.pop(slug, None)
            self.status_by_slug.pop(slug, None)
        await d.db.put_desk_hunt(slug, part, d.clock(), result)

    async def _upload_screenshots(self, mgr, repo: dict, part: str, shots: list[str]) -> dict[str, str]:
        from glyph.github.desk import EVIDENCE_BRANCH, MAX_IMAGE_BYTES
        if not shots:
            return {}
        slug = repo["slug"]
        branch_ok = await mgr.ensure_branch(slug, EVIDENCE_BRANCH, repo.get("default_branch") or "main")
        if not branch_ok.get("ok"):
            return {}
        stamp = int(self.desk.clock())
        urls: dict[str, str] = {}
        for i, shot in enumerate(shots, 1):
            try:
                data = open(shot, "rb").read()
            except OSError:
                continue
            if len(data) <= MAX_IMAGE_BYTES:
                put = await mgr.put_file(slug, EVIDENCE_BRANCH, f"hunt/{part}/{stamp}-{i}.png", data,
                                         f"Hunt evidence for {part}")
                if put.get("ok"):
                    urls[shot] = put["url"]
        return urls

    async def file_findings(self, mgr, repo, part, checked, purpose: str, *,
                            details: dict[str, dict] | None = None, on_beta: bool = True) -> list[int]:
        slug = repo["slug"]
        open_issues, closed_issues = await self._known_issues(mgr, slug)
        open_found = open_finds(open_issues)
        existing = list(open_issues) + list(closed_issues)
        await self.desk._ensure_labels(mgr, slug)
        image_urls = await self._upload_screenshots(mgr, repo, part, checked.kept_screenshots())
        filed = []
        room = max(0, MAX_OPEN_FOUND - len(open_found))
        footer = f"Found while using {part} on beta." if on_beta else f"Found while auditing {part}."
        for k in checked.kept:
            if len(filed) >= room:
                break
            claim = _product_terms(k.claim)
            finding = {"claim": claim, "evidence": k.evidence}
            # A find about the hunt's own copy ("node_modules is not installed in the working copy") is
            # not the product's bug: 30/11 one became an issue, and a fix was made for it (#4).
            if is_duplicate(finding, existing) or environment_talk(claim):
                continue
            lines = [ln for ln in (_evidence_line(e) for e in k.evidence) if ln]
            for e in k.evidence:
                url = image_urls.get(e.get("file") or "") if e.get("kind") == "screenshot" else None
                if url:
                    lines.append(f"\n![screenshot]({url})")
            extra = (details or {}).get(k.claim) or {}
            steps = _product_terms(extra.get("steps") or "")
            expected = _product_terms(extra.get("expected") or "")
            sections = [_product_terms(purpose), f"**{claim}**"]
            if steps:
                sections.append(f"**Steps to reproduce:**\n{steps}")
            if expected:
                sections.append(f"**Expected:** {expected}")
            if lines:
                sections.append("\n".join(lines))
            sections.append(footer)
            body = "\n\n".join(x for x in sections if x)
            made = await mgr.create_issue_rest(slug, _issue_title(claim), body, [FOUND])
            if made.get("ok"):
                filed.append(made["number"])
                existing.append({"title": claim, "body": body})
        return filed
