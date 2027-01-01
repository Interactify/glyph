"""Everything the issue desk has found, fixed, tested and merged for a project, with the run behind each
step — the Issue desk tab's overview.

Nothing here is written down for the overview's sake but what GitHub knows and the desk did not keep (an
issue's title, when its PR was merged and how big it was: `learn`). The rest is read from what the runs
left: which copy a run worked in says which issue it was about, and its report says what came of it."""
from __future__ import annotations

import os
import re
from calendar import timegm
from datetime import datetime

from glyph.github.desk_report import _BLOCKING

#: A desk run's kind → the tool it reports with.
REPORTS = {"investigate": "report_investigation", "fix": "report_fix", "test_pr": "report_test",
           "hunt": "report_hunt", "setup": "report_setup"}
#: The fix is in the branch: the desk sets these only after a merge.
_MERGED = {"shipped", "deploy-wait", "deploying", "beta-testing", "revert-wait"}
#: A person is what moves these on, whatever the setting. With Fix issues the desk goes on by itself
#: from a question or an answer (desk._waiting_to_solving).
_PERSON = {"stopped", "needs-human", "proposed", "no-change"}
_PERSON_UNLESS_FIXING = {"question", "answered"}
#: Issues the desk asks GitHub about in one pass.
LEARN_PER_PASS = 25

_NUMBER = re.compile(r"#(\d+)\b")
_COPY = re.compile(r"(?:fix|beta)-(\d+)")


def epoch(text: str | None) -> float | None:
    """SQLite's and GitHub's timestamps, which are both UTC, as seconds."""
    try:
        return float(timegm(datetime.fromisoformat((text or "")[:19].replace("T", " ")).timetuple()))
    except ValueError:
        return None


def _sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.!?])\s+(?=[A-Z`\"'(])", " ".join((text or "").split()))


def _cut(text: str, limit: int = 280) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + "…"


def one_line(text: str) -> str:
    """The first sentence, cut at a word when even that is long."""
    return _cut(_sentences(text)[0])


def _claims(claims: list[str]) -> str:
    return one_line(claims[0]) + (f" (+{len(claims) - 1} more)" if len(claims) > 1 else "") if claims else ""


def _about(run: dict, slugs: list[str]) -> tuple[str, int]:
    """(the repository, the issue's number or 0) a run worked on: its copy is `<slug>` or `<slug>--<what>`.
    The longest name wins — a repository may itself be called `x--y`."""
    copy = os.path.basename((run.get("working_dir") or "").rstrip("/"))
    slug = max((s for s in slugs if copy == s or copy.startswith(s + "--")), key=len, default="")
    if not slug:
        return "", 0
    if run["kind"] in ("hunt", "setup"):
        return slug, 0
    found = _COPY.fullmatch(copy[len(slug) + 2:]) or _NUMBER.search(run.get("title") or "")
    return slug, int(found.group(1)) if found else 0


def _outcome(kind: str, report: dict | None) -> tuple[str, str]:
    """What a finished run said, as (outcome, one line). A test's outcome is the Tester's own word; the
    desk may still turn it down for want of evidence, which the issue's state then tells."""
    if report is None:
        return "none", ""
    findings = [f for f in report.get("findings") or [] if isinstance(f, dict)]
    if kind == "test_pr":
        bad = [f for f in findings if f.get("kind") in _BLOCKING]
        if bad or not report.get("passed"):
            # Without a kind a finding may be something that works: then the summary tells it — all of it,
            # since it often opens with what did work.
            return "problems", _claims([f.get("claim") or "" for f in bad]) or _cut(report.get("summary") or "")
        return "passed", one_line(report.get("summary") or "")
    if kind == "hunt":
        return "done", _claims([f.get("claim") or "" for f in findings]) or "Found nothing it could show"
    # The Worker is asked to say what it searched for, and says it first: the change comes after.
    said = _sentences(report.get("summary") or "")
    told = [x for x in said if not re.match(r"(?:I )?(?:searched|read)\b", x, re.IGNORECASE)]
    return "done", one_line((told or said)[0])


def _run_view(run: dict, report: dict | None) -> dict:
    live = run["status"] == "running"
    outcome, text = ("", "") if live else _outcome(run["kind"], report)
    return {"id": run["id"], "kind": run["kind"], "live": live, "started": epoch(run["created_at"]),
            # When it reported: a run the person wrote in later did not last until then.
            "ended": None if live else epoch(run.get("reported_at") or run.get("last_at") or run["updated_at"]),
            "outcome": outcome, "text": text}


def _group(row: dict, repo: dict) -> str:
    """now · you · merged · closed · off"""
    state, mode = row["state"], repo.get("desk_mode") or "off"
    if row.get("merged_at") and state == "closed" or state in _MERGED:
        return "merged"
    if state == "closed":
        return "closed"
    if mode == "off":
        return "off"
    if state in _PERSON or (state in _PERSON_UNLESS_FIXING and mode != "fix"):
        return "you"
    return "now"


async def history(db, project_id: str, *, limit: int = 100) -> dict:
    """The project's issues, bug hunts and setups, newest first, `limit` of them; `totals` count them all."""
    repos = {r["slug"]: r for r in await db.list_github_repos() if (r.get("desk_project_id") or "") == project_id}
    by_issue: dict[tuple[str, int], list[dict]] = {}
    alone: list[tuple[str, dict]] = []
    for run in await db.list_desk_runs(project_id, list(REPORTS)) if repos else []:
        slug, number = _about(run, list(repos))
        if number:
            by_issue.setdefault((slug, number), []).append(run)
        elif slug and run["kind"] in ("hunt", "setup"):
            alone.append((slug, run))
    items: list[dict] = []
    filed: dict[str, list[int]] = {}
    totals = {"found": 0, "merged": 0, "now": 0, "you": 0, "closed": 0, "off": 0}
    for slug, repo in repos.items():
        base = (repo.get("url") or "").rstrip("/").removesuffix(".git")
        for row in await db.list_desk_issues(slug):
            if row["state"] == "seen":
                continue
            n, runs, group = row["number"], by_issue.get((slug, row["number"]), []), _group(row, repo)
            totals[group] += 1
            totals["found"] += bool(row.get("found"))
            if row.get("found_in"):
                filed.setdefault(row["found_in"], []).append(n)
            pr = row.get("pr_number") or 0
            last = max((epoch(r["created_at"]) or 0 for r in runs), default=0)
            items.append({
                "type": "issue", "slug": slug, "number": n, "title": row.get("title") or "",
                "state": row["state"], "mode": repo.get("desk_mode") or "off", "group": group,
                "since": row.get("updated_at"),
                # What is finished belongs to the day it finished; the rest to when it last moved.
                "at": row.get("merged_at") or (last if group == "closed" and last else row.get("updated_at")) or 0,
                "url": f"{base}/issues/{n}", "pr_number": pr, "pr_url": f"{base}/pull/{pr}" if pr else "",
                "branch": repo.get("desk_branch") or "", "opened_at": row.get("opened_at"),
                "found": bool(row.get("found")), "found_in": row.get("found_in") or "",
                "merged_at": row.get("merged_at"), "added": row.get("added"), "deleted": row.get("deleted"),
                "stopped_why": (row.get("stopped_why") or row.get("reason") or "") if group == "you" else "",
                "_runs": runs})
    for slug, run in alone:
        area = re.search(r"\(([^()]*)\)\s*$", run.get("title") or "") if run["kind"] == "hunt" else None
        items.append({"type": run["kind"], "slug": slug, "at": epoch(run["created_at"]) or 0,
                      "area": area.group(1) if area else "", "filed": sorted(filed.get(run["id"], [])),
                      "_runs": [run]})
    items.sort(key=lambda i: i["at"], reverse=True)
    shown = items[:max(1, limit)]
    reports = await db.desk_reports([r["id"] for i in shown for r in i["_runs"]])
    for item in shown:
        item["runs"] = [_run_view(r, reports.get(r["id"])) for r in item.pop("_runs")]
    return {"ok": True, "totals": totals, "items": shown, "more": len(items) - len(shown)}


async def _hunt_that_filed(db, project_id: str, title: str) -> str:
    """The hunt whose finding became this issue: the issue was titled with the finding's own words."""
    from glyph.github.desk_hunt import _issue_title, _product_terms
    runs = await db.list_desk_runs(project_id, ["hunt"])
    for sid, report in (await db.desk_reports([r["id"] for r in runs])).items():
        for f in report.get("findings") or []:
            if isinstance(f, dict) and _issue_title(_product_terms(f.get("claim") or "")) == title:
                return sid
    return ""


async def learn(db, mgr, repo: dict, open_issues: dict[int, dict], asked: set) -> None:
    """Keep what only GitHub knows of the issues the desk holds. An open issue comes with the pass
    (`open_issues`); one that is closed is asked for once, and so is its PR. `asked` holds what was
    already tried, so a deleted issue costs one request and not one every pass."""
    from glyph.github.desk_fix import FOUND
    slug, left = repo["slug"], LEARN_PER_PASS
    for row in await db.list_desk_issues(slug):
        if row["state"] == "seen":
            continue
        n, facts = row["number"], {}
        issue = open_issues.get(n)
        if issue is None and not row.get("title") and (slug, n) not in asked and left > 0:
            asked.add((slug, n))
            left -= 1
            got = await mgr.issue_rest(slug, n)
            issue = got if got.get("ok") else None
        if issue is not None and issue.get("title") and issue["title"] != row.get("title"):
            facts["title"] = issue["title"]
            if not row.get("title"):
                facts["opened_at"] = epoch(issue.get("created_at"))
                facts["found"] = int(FOUND in (issue.get("labels") or []))
                if facts["found"]:
                    facts["found_in"] = await _hunt_that_filed(db, repo.get("desk_project_id") or "", issue["title"])
        pr = row.get("pr_number") or 0
        key = (slug, n, pr, row["state"])
        if pr and not row.get("merged_at") and row["state"] in (*_MERGED, "closed") and key not in asked and left > 0:
            asked.add(key)
            left -= 1
            got = await mgr.pr_facts_rest(slug, pr)
            if got.get("ok") and epoch(got.get("merged_at")):
                facts.update(merged_at=epoch(got["merged_at"]), added=got.get("additions"), deleted=got.get("deletions"))
        if facts:
            await db.note_desk_issue(slug, n, **facts)
