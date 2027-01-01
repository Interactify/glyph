"""Glyph's own findings (steps 3–5 design §9): when the desk is idle it uses one part on beta as its own
ordinary user — never the admin — and only findings with evidence code can check become issues, which
the desk then handles like anyone else's. At most once per part per day, three open finds per repo."""
from __future__ import annotations

from types import SimpleNamespace

import pytest_asyncio

from glyph.agent.desk_kinds import wire_hunt
from glyph.agent.engine import _run_kind_blocked_tools, pushes_when_asking
from glyph.github.desk import IssueDesk
from glyph.github.desk_hunt import _issue_title, is_duplicate
from glyph.knowledge.surfaces import Account, dump
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry
from glyph.tools.browser import BrowserTool
from tests.backend.desk_fakes import NOW, FakeEngine, FakeGH, already_set_up, fake_app  # noqa: F401

HUNT = {"purpose": "The api serves the editor's projects.", "summary": "Saving an empty project fails.",
        "findings": [{"claim": "Saving an empty project returns a server error",
                      "evidence": [{"kind": "command", "quote": "PASS saving works again"}]}]}
USER = Account(name="glyph-user", username="u@b", password="pw1", sign_in_url="https://beta.example.com/login")
ADMIN = Account(name="glyph-admin", username="a@b", password="pw2", sign_in_url="https://beta.example.com/login")


@pytest_asyncio.fixture
async def env(tmp_path):
    db = await Database.connect(str(tmp_path / "t.db"))
    await db.create_project("p1", "Acme")
    await db.add_github_repo("o__r", "https://github.com/o/r", str(tmp_path / "api"), "main")
    await db.set_desk("o__r", mode="fix", scope="all", branch="beta", project_id="p1", hunt=True)   # Autopilot
    await db.create_part("p1", "api", str(tmp_path / "api"), repo_slug="o__r")
    await db.put_desk_deploy(id="d1", project_id="p1", folder=str(tmp_path / "deploy-beta"), command="./deploy.sh",
                             beta_url="https://beta.example.com", fingerprint="fp", parts=["api"], confirmed_at=1.0)
    await db.set_project_surfaces("p1", dump([], [USER, ADMIN]))
    gh, engine = FakeGH(), FakeEngine(db)
    engine.reports["hunt"] = HUNT

    async def checkout(mgr, repo, branch, *, home, sub=""):
        p = tmp_path / ("copy-" + (sub or "main"))
        p.mkdir(exist_ok=True)
        return str(p), "head1"
    desk = IssueDesk(db, engine, {"github_bot_login": "glyph-bot", "execution_model": "srv::coder"},
                     lambda: gh, home=str(tmp_path / "home"), start_app=fake_app, checkout=checkout,
                     clock=lambda: NOW, poll_session_s=0)
    try:
        yield SimpleNamespace(db=db, gh=gh, engine=engine, desk=desk)
    finally:
        await db.close()


async def run(env, times=1):
    for _ in range(times):
        await env.desk.tick()
        await env.desk.join()


async def kinds(env):
    return [(await env.db.get_session(sid))["kind"] for sid, _p, _t in env.engine.runs]


def test_hunt_is_read_only_and_report_only():
    blocked = _run_kind_blocked_tools({"kind": "hunt"})
    assert {"shell", "python", "github", "preview", "remember"} <= blocked and "browser" not in blocked
    assert pushes_when_asking(plan_mode=False, plan_task=False, kind="hunt") is False


def test_wire_hunt_drops_every_account_but_the_user(tmp_path):
    reg = ToolRegistry([BrowserTool()])
    wire_hunt(reg, {"kind": "hunt"}, str(tmp_path), {"https://beta.example.com"}, accounts=[USER, ADMIN])
    assert [a.name for a in reg.get("browser").accounts] == ["glyph-user"]
    assert reg.get("report_hunt") is not None


async def test_an_idle_desk_hunts_and_files_a_proven_finding(env):
    await run(env)
    assert await kinds(env) == ["hunt"]
    sid = env.engine.runs[0][0]
    assert [a.name for a in env.engine.accounts[sid]] == ["glyph-user"]
    assert env.engine.origins[sid] == {"https://beta.example.com"}
    (issue,) = env.gh.created_issues
    assert issue["title"] == "Saving an empty project returns a server error" and issue["labels"] == ["glyph:found"]
    assert "The api serves the editor's projects." in issue["body"] and "PASS saving works again" in issue["body"]
    assert "Found while using api on beta." in issue["body"] and "Glyph" not in issue["body"]
    (hunt,) = await env.db.list_desk_hunts("o__r")
    assert hunt["part"] == "api" and hunt["result"] == f"filed #{issue['number']}"


async def test_filed_issue_enters_the_desk(env):
    await run(env)
    await run(env)
    n = env.gh.created_issues[0]["number"]
    assert await env.db.get_desk_issue("o__r", n) is not None
    # Own glyph:found issues in Autopilot/Fix mode skip redundant investigation and go straight to fixing.
    assert (await kinds(env))[1] == "fix"


async def test_hunt_only_when_idle(env):
    env.gh.add_issue(1)
    await run(env)
    assert await kinds(env) == ["investigate"]


async def test_next_hunt_skips_recent_and_capped(env):
    await env.db.put_desk_hunt("o__r", "api", NOW - 3600, "nothing proven")
    await run(env)
    assert env.engine.runs == []
    await env.db.put_desk_hunt("o__r", "api", NOW - 25 * 3600, "nothing proven")
    for n in (31, 32, 33):
        env.gh.add_issue(n, author="glyph-bot", assoc="COLLABORATOR")
        env.gh.labels[n].add("glyph:found")
        await env.db.put_desk_issue("o__r", n, state="proposed")
    await run(env)
    assert "hunt" not in await kinds(env)


async def test_next_hunt_needs_deploy_and_account(env):
    await env.db.set_desk_deploy_state("d1", "failed")
    await run(env)
    assert env.engine.runs == []
    await env.db.set_desk_deploy_state("d1", "ok")
    await env.db.set_project_surfaces("p1", dump([], [ADMIN]))
    await run(env)
    assert env.engine.runs == []                                    # never hunts as the admin


async def test_screenshot_only_finding_is_not_filed(env):
    env.engine.reports["hunt"] = {**HUNT, "findings": [
        {"claim": "The page looks broken", "evidence": [{"kind": "screenshot", "file": "/tmp/x.png"}]}]}
    await run(env)
    assert env.gh.created_issues == []
    assert (await env.db.list_desk_hunts("o__r"))[0]["result"] == "nothing proven"


async def test_fix_issues_without_autopilot_never_hunts(env):
    """30/11: fixing the issues people open and Glyph finding its own are two choices. Fix issues alone
    works an idle desk down to nothing — no hunt run, no issue filed."""
    await env.db.set_desk("o__r", mode="fix", scope="all", branch="beta", project_id="p1")
    await run(env)
    assert env.engine.runs == [] and env.gh.created_issues == []
    assert await env.desk.hunt.next(env.gh, await env.db.list_desk_repos()) is None


async def test_a_find_about_the_hunts_own_copy_is_not_filed(env):
    """30/11: "npm test exits 127 because node_modules is not installed in the working copy" became #4 —
    the hunt's own copy, not the product. It is not filed, while a real bug next to it is."""
    env.engine.reports["hunt"] = {**HUNT, "findings": [
        {"claim": "npm test exits 127 'eslint: command not found' because node_modules is not installed "
                  "in the working copy", "evidence": [{"kind": "command", "quote": "PASS saving works again"}]},
        *HUNT["findings"]]}
    await run(env)
    assert [i["title"] for i in env.gh.created_issues] == ["Saving an empty project returns a server error"]


async def test_duplicate_is_not_filed(env):
    env.gh.add_issue(40, author="glyph-bot", assoc="COLLABORATOR")
    env.gh.issues[40]["title"] = "Saving an empty project returns a server error (500)"
    env.gh.labels[40].add("glyph:found")
    await env.db.put_desk_issue("o__r", 40, state="proposed")
    await run(env)
    assert env.gh.created_issues == []


def test_is_duplicate_by_words_and_by_permalink():
    f = {"claim": "Saving an empty project returns a server error",
         "evidence": [{"kind": "permalink", "path": "src/save.php", "start": 12, "end": 14}]}
    assert is_duplicate(f, [{"title": "server error when saving an empty project", "body": ""}])
    assert is_duplicate(f, [{"title": "unrelated", "body": "see `src/save.php` lines 12–14"}])
    assert not is_duplicate(f, [{"title": "Login button is misaligned", "body": "src/login.php"}])



async def test_a_hunt_files_at_most_up_to_the_open_cap(env):
    """I4: three open finds is the cap — a hunt with many findings fills it, never more."""
    env.engine.reports["hunt"] = {**HUNT, "findings": [
        {"claim": c, "evidence": [{"kind": "command", "quote": "PASS saving works again"}]}
        for c in ("Saving an empty project fails", "The invoice list never loads",
                  "Uploading a large video times out", "Renaming a folder loses its files")]}
    env.gh.add_issue(31, author="glyph-bot", assoc="COLLABORATOR")
    env.gh.issues[31]["title"] = "An older unrelated find about exports"
    env.gh.labels[31].add("glyph:found")
    await env.db.put_desk_issue("o__r", 31, state="no-change")
    await run(env)
    assert len(env.gh.created_issues) == 2


async def test_finds_a_person_has_to_look_at_do_not_stop_the_hunt(env):
    """1/1: two given-up fixes and one open PR filled the cap, and Autopilot stood still for 13 hours."""
    for n in (31, 32, 33):
        env.gh.add_issue(n, author="glyph-bot", assoc="COLLABORATOR")
        env.gh.issues[n]["title"] = f"An older unrelated find about exports {n}"
        env.gh.labels[n] |= {"glyph:found", "glyph:needs-human"}
        await env.db.put_desk_issue("o__r", n, state="needs-human")
    await run(env)
    assert len(env.gh.created_issues) == 1


async def test_hunt_sets_its_copy_up_and_tells_run_its_copy(env):
    prepared = []

    async def prep(repo, path):
        prepared.append(path)
        return "this copy is set up: Node 22 (.nvmrc)", ""
    env.desk.setup.prepare = prep
    await run(env)
    assert len(prepared) == 1 and prepared[0].endswith("copy-hunt")
    text = env.engine.runs[0][2]
    assert f"Your copy of the code is `{prepared[0]}`, at head1." in text
    assert "Setup of the copy: this copy is set up: Node 22 (.nvmrc)." in text
    assert "Checks you may run with `repo_check`:" in text
    assert "As a user on beta" in text and "Directly in the code" in text
    assert "Sign-in is at https://beta.example.com/login" in text


async def test_duplicate_checks_human_open_and_recently_closed_issues(env):
    # Human-opened issue (no glyph:found) and a recently closed issue must both prevent duplicates.
    env.gh.add_issue(41, author="tas", assoc="OWNER")
    env.gh.issues[41]["title"] = "Saving an empty project returns a server error (500)"
    await env.db.put_desk_issue("o__r", 41, state="no-change")
    env.gh.add_issue(42, author="glyph-bot", assoc="COLLABORATOR")
    env.gh.issues[42]["title"] = "Export button crashes on empty list"
    env.gh.issues[42]["state"] = "closed"
    env.gh.labels[42].add("glyph:found")
    env.engine.reports["hunt"] = {**HUNT, "findings": [
        *HUNT["findings"],
        {"claim": "Export button crashes on empty list",
         "evidence": [{"kind": "command", "quote": "PASS saving works again"}]},
    ]}
    await run(env)
    assert env.gh.created_issues == []
    text = env.engine.runs[0][2]
    assert "#41 (open):" in text and "#42 (closed):" in text


def test_issue_title_trims_on_word_boundary():
    long_claim = ("Content hub file listing has no company access check and exposes other "
                  "customers files to every signed-in user")
    title = _issue_title(long_claim, limit=80)
    assert len(title) <= 80 and title.endswith("…") and not title[:-1].endswith("custome")


async def test_hunt_includes_repro_steps_expected_and_uploads_screenshot(env, tmp_path):
    shot = tmp_path / "ui-bug.png"
    shot.write_bytes(b"PNG-DATA")
    real_enqueue = env.engine.enqueue

    async def with_shot(sid, project_id, text, **kw):
        import json
        import uuid
        await env.db.add_tool_event(uuid.uuid4().hex, sid, "browser", json.dumps({"action": "screenshot"}),
                                    json.dumps({"ok": True, "path": str(shot)}), True)
        await real_enqueue(sid, project_id, text, **kw)

    env.engine.enqueue = with_shot
    env.engine.reports["hunt"] = {
        "purpose": "The api serves the editor's projects.",
        "summary": "Found a save crash.",
        "findings": [{
            "claim": "Saving an empty project returns a server error",
            "steps": "1. Open /app/2/studio\n2. Click Save with empty name",
            "expected": "Validation message shown instead of HTTP 500.",
            "evidence": [
                {"kind": "command", "quote": "PASS saving works again"},
                {"kind": "screenshot", "file": str(shot)},
            ],
        }],
    }
    await run(env)
    (issue,) = env.gh.created_issues
    assert "**Steps to reproduce:**" in issue["body"] and "Click Save with empty name" in issue["body"]
    assert "**Expected:** Validation message shown" in issue["body"]
    assert "![screenshot](https://github.com/o/r/blob/glyph/evidence/hunt/api/" in issue["body"]


async def test_code_only_hunt_runs_for_repo_without_covering_deploy(env):
    await env.db.delete_desk_deploy("d1")
    await run(env)
    assert await kinds(env) == ["hunt"]
    sid, _p, text = env.engine.runs[0]
    assert env.engine.origins[sid] == set()
    assert sid not in env.engine.accounts
    assert "auditing its code" in text
    (issue,) = env.gh.created_issues
    assert "Found while auditing api." in issue["body"]


async def test_adaptive_cooldown_hunts_immediately_after_filed_issues_are_resolved(env):
    # 5 minutes after a hunt that found nothing: still inside 24h cooldown.
    await env.db.put_desk_hunt("o__r", "api", NOW - 300, "nothing proven")
    await run(env)
    assert env.engine.runs == []
    # 5 minutes after a hunt that filed real bugs, with 1 open find still below MAX_OPEN_FOUND:
    # keeps hunting immediately instead of locking out for 24 hours (e.g. while a default-branch PR awaits merge).
    env.gh.add_issue(99, author="glyph-bot", assoc="COLLABORATOR")
    env.gh.issues[99]["title"] = "An older unrelated bug"
    env.gh.labels[99].add("glyph:found")
    await env.db.put_desk_issue("o__r", 99, state="proposed", pr_number=100)
    await env.db.put_desk_hunt("o__r", "api", NOW - 300, "filed #99")
    await run(env)
    assert await kinds(env) == ["hunt"]


async def test_transient_hunt_error_retries_after_retry_cooldown(env):
    await env.db.put_desk_hunt("o__r", "api", NOW - 1800, "the hunt hit an error")
    await run(env)
    assert env.engine.runs == []
    await env.db.put_desk_hunt("o__r", "api", NOW - 3700, "the hunt hit an error")
    await run(env)
    assert await kinds(env) == ["hunt"]


async def test_hunt_rotates_focus_areas_and_sweeps_before_resting(env, tmp_path):
    async def multi_area_checkout(mgr, repo, branch, *, home, sub=""):
        p = tmp_path / "copy-areas"
        (p / "src" / "auth").mkdir(parents=True, exist_ok=True)
        (p / "src" / "billing").mkdir(parents=True, exist_ok=True)
        (p / "src" / "auth" / "login.py").write_text("x = 1\n")
        (p / "src" / "billing" / "pay.py").write_text("y = 2\n")
        return str(p), "head1"

    env.desk.checkout = multi_area_checkout
    env.engine.reports["hunt"] = {"purpose": "API.", "summary": "Clean.", "findings": []}

    # First pass audits src/auth and finds nothing — since src/billing is still unhunted, next tick sweeps it immediately.
    await run(env)
    assert "Focus this pass primarily on `src/auth`" in env.engine.runs[0][2]
    assert "up to 3 independent, concrete bugs" in env.engine.runs[0][2]

    await run(env)
    assert len(env.engine.runs) == 2
    assert "Focus this pass primarily on `src/billing`" in env.engine.runs[1][2]
    assert "Recently audited areas: `src/auth`" in env.engine.runs[1][2]

    # Once every area in the sweep is covered and came back clean, it rests for 24h.
    await run(env)
    assert len(env.engine.runs) == 2
    repo = await env.db.get_github_repo("o__r")
    st = await env.desk.hunt.describe("o__r", repo, "api")
    assert st["state"] == "resting" and st["areas_done"] == 2 and st["areas_total"] == 2

    # "Hunt now" bypasses the 24h rest and starts immediately on the next tick.
    env.desk.hunt.request_now("o__r")
    st_ready = await env.desk.hunt.describe("o__r", repo, "api")
    assert st_ready["state"] == "ready"
    await run(env)
    assert len(env.engine.runs) == 3


async def test_report_hunt_asks_to_rewrite_glyph_mentions():
    from glyph.tools.report_hunt import HuntFinding, ReportHuntArgs, ReportHuntTool
    from glyph.tools.report_investigation import Evidence
    tool = ReportHuntTool()
    bad = ReportHuntArgs(
        purpose="The api serves assets.",
        summary="Checked assets page.",
        findings=[HuntFinding(
            claim="Assets page loads jackpot data for a company glyph-user cannot access",
            steps="Signed in as glyph-user, open /app/37/assets",
            expected="403 returned.",
            evidence=[Evidence(kind="command", quote="PASS saving works again")],
        )],
    )
    res1 = await tool.run(bad)
    assert res1["ok"] is False and "ordinary user terms" in res1["error"]
    clean = ReportHuntArgs(
        purpose="The api serves assets.",
        summary="Checked assets page.",
        findings=[HuntFinding(
            claim="Assets page loads jackpot data for a company the user cannot access",
            steps="Signed in as a user of company 2, open /app/37/assets",
            expected="403 returned.",
            evidence=[Evidence(kind="command", quote="PASS saving works again")],
        )],
    )
    res2 = await tool.run(clean)
    assert res2["ok"] is True


async def test_finding_mentioning_glyph_user_is_sanitized_and_filed(env):
    # 01/12: a real cross-company jackpot bug was silently dropped because its claim named `glyph-user`.
    env.engine.reports["hunt"] = {
        "purpose": "The api serves customer assets.",
        "summary": "Found cross-company jackpot access.",
        "findings": [{
            "claim": "Assets page loads jackpot data for a company glyph-user is not a member of",
            "steps": "As glyph-user (company 2), open /app/37/assets",
            "expected": "Return 403 for companies the user cannot access.",
            "evidence": [{"kind": "command", "quote": "PASS saving works again"}],
        }],
    }
    await run(env)
    (issue,) = env.gh.created_issues
    assert "a signed-in user" in issue["title"] and "glyph-user" not in issue["title"].lower()
    assert "glyph-user" not in issue["body"].lower() and "a signed-in user" in issue["body"]
