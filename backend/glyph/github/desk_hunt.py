"""Glyph's own findings (docs/superpowers/specs/2026-11-28-issue-desk-fix-deploy-hunt-design.md §9),
on a repository set to Autopilot only (30/11; Fix issues never files its own).

When the desk has nothing else to do, Glyph takes one part — the one hunted longest ago — and uses it
on beta as its own ORDINARY user (never the admin: a hunt clicks freely, and beta holds real
customers' data), reading the part's code and running its checks. Only findings whose evidence code can
check become issues (label `glyph:found`); a filed issue then enters the desk like anyone else's.
At most once per part per 24 hours, and not while a repository has three open finds."""
from __future__ import annotations

import os
import re
import traceback

from glyph.github.desk_accounts import USER, glyph_accounts
from glyph.github.desk_checkout import prepare_dependencies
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
KIND = "hunt"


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
                   setup: str = "", start_url: str = "", known_issues: list[str] | None = None) -> str:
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
        self.prepare_deps = prepare_dependencies

    async def next(self, mgr, repos: list[dict]):
        """(repo, part name, deploy_or_None, user_or_None) of the next hunt, or None."""
        d = self.desk
        now = d.clock()
        best = None
        for repo in repos:
            # Only on Autopilot: Fix issues works the issues people open and never files its own.
            if repo.get("desk_mode") != "fix" or not repo.get("desk_hunt"):
                continue
            pid = repo.get("desk_project_id") or ""
            part = await d._part_name(repo)
            deploys = await d.db.list_desk_deploys(pid)
            covering = [dep for dep in deploys if part in (dep.get("parts") or [])]
            if covering:
                dep = next((x for x in covering if x.get("state") == "ok"), None)
                proj = await d.db.get_project(pid) or {}
                user = glyph_accounts(proj.get("surfaces") or "").get(USER)
                if dep is None or user is None:
                    continue
            else:
                # Pure backend/worker part with no web deploy: allow a code-only hunt (no browser).
                dep, user = None, None
            got = await mgr.list_open_issues_rest(repo["slug"])
            if not got.get("ok"):
                continue
            open_found = sum(1 for i in got["issues"] if FOUND in (i.get("labels") or []))
            if open_found >= MAX_OPEN_FOUND:
                continue
            last_row = next((h for h in await d.db.list_desk_hunts(repo["slug"]) if h["part"] == part), None)
            if last_row is not None:
                last_result = last_row.get("result") or ""
                if last_result.startswith("filed ") and open_found < MAX_OPEN_FOUND:
                    cooldown = HUNT_AFTER_FIND_S
                elif last_result in ("the hunt did not finish", "the hunt hit an error"):
                    cooldown = HUNT_RETRY_S
                else:
                    cooldown = HUNT_EVERY_S
                if now - float(last_row["last_at"]) < cooldown:
                    continue
            key = -1.0 if last_row is None else float(last_row["last_at"])
            if best is None or key < best[0]:
                best = (key, repo, part, dep, user)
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
        try:
            path, sha = await d.checkout(mgr, repo, repo.get("desk_branch") or "", home=d.home, sub="hunt")
            setup = await self.prepare_deps(path)
            from glyph.tools.repo_check import RepoCheckTool
            checks = [c["name"] for c in RepoCheckTool(root=path).available()]
            open_issues, closed_issues = await self._known_issues(mgr, slug)
            known_titles = [f"#{i['number']} ({i.get('state', 'open')}): {i.get('title') or ''}"
                            for i in [*open_issues, *closed_issues[:15]] if i.get("title")]
            beta_url = dep["beta_url"] if dep else ""
            start_url = getattr(user, "sign_in_url", "") if user else ""
            sid = await d._start_session(
                repo, None, kind=KIND, title=f"🔭 hunt · {part}", path=path, url=beta_url,
                model=await d._worker_model(repo), accounts=[user] if user else None,
                text=hunt_directive(part, beta_url=beta_url, checks=checks, copy=path, sha=sha,
                                    setup=setup, start_url=start_url, known_issues=known_titles))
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
            elif outcome in ("timeout", "gone"):
                result = "the hunt did not finish"
        except Exception:                                  # noqa: BLE001 — a failed hunt is just recorded
            traceback.print_exc()
            result = "the hunt hit an error"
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
        open_found = [i for i in open_issues if FOUND in (i.get("labels") or [])]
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
