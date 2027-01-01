"""Testing a fix ON beta, and reverting it (steps 3–5 design §6–8).

After a deploy the Tester walks the issue's reproduction on beta — signed in as `glyph-user`, or as
`glyph-admin` only for an issue about an admin page, and then to replay only. A pass closes the issue.
A failure reverts Glyph's OWN squash commit (never anything else), merges the revert, deploys again
(state `revert-wait`) and hands the Tester's findings to the Worker; round 3 → a person."""
from __future__ import annotations

import asyncio
import re
import traceback

from glyph.github.desk_accounts import ADMIN, USER, glyph_accounts
from glyph.github.desk_fix import FIXING, PROPOSED, SHIPPED
from glyph.github.desk_test import findings_text

_ADMIN = re.compile(r"(?i)\badmin")
SIGN_IN_ATTEMPTS = 3
SIGN_IN_RETRY_DELAY_S = 5.0


def uses_admin(issue: dict) -> bool:
    return bool(_ADMIN.search(f"{issue.get('title') or ''}\n{issue.get('body') or ''}"))


async def git_revert(path: str, sha: str, *, author: str) -> bool:
    from glyph.github.desk_proof import SAFE_GIT
    name, _, rest = author.partition("<")
    pre = [*SAFE_GIT, "-c", f"user.name={name.strip() or 'Glyph'}", "-c", f"user.email={rest.rstrip('>').strip()}"]

    async def git(*args):
        proc = await asyncio.create_subprocess_exec("git", *pre, "-C", path, *args, stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.DEVNULL, stdin=asyncio.subprocess.DEVNULL)
        return await proc.wait()
    if await git("revert", "--no-edit", sha) == 0:
        return True
    await git("revert", "--abort")
    return False


class BetaStage:
    def __init__(self, desk):
        self.desk = desk
        self.revert_commit = git_revert
        self.sign_in_attempts = SIGN_IN_ATTEMPTS
        self.sign_in_delay_s = SIGN_IN_RETRY_DELAY_S
        self.sleep = asyncio.sleep

    async def _verify_sign_in(self, acc, *, beta_url: str) -> bool:
        """Retry sign-in before concluding the account was wiped: right after a deploy beta can return a
        transient 502/503 while containers warm up, and one blip must not delete Glyph's beta account."""
        from glyph.github.desk_accounts import signs_in
        d = self.desk
        attempts = max(1, int(self.sign_in_attempts))
        delay = self.sign_in_delay_s if getattr(d, "poll_session_s", 0) > 0 else 0
        for i in range(attempts):
            if await signs_in(acc, beta_url=beta_url, sign_in=d.sign_in):
                return True
            if i + 1 < attempts and delay > 0:
                await self.sleep(delay)
        return False

    async def run(self, mgr, repo: dict, row: dict, instance: str) -> None:
        d, fix = self.desk, self.desk.fix
        slug, n = repo["slug"], row["number"]
        try:
            issue = await mgr.issue_rest(slug, n)
            dep = await d.covering_deploy(repo)
            proj = await d.db.get_project(repo.get("desk_project_id") or "") or {}
            accounts = glyph_accounts(proj.get("surfaces") or "")
            admin = uses_admin(issue) and ADMIN in accounts
            acc = accounts.get(ADMIN if admin else USER)
            if dep is None or acc is None:
                await self.ship(mgr, repo, row, instance, tested=False)
                return
            # Beta is a copy of production: refreshing it wipes Glyph's users. A login that fails is not
            # the fix failing — check it in code first (with retries for post-deploy warm-up), and never
            # let it revert a good fix.
            from glyph.github.desk_accounts import drop_account
            if not await self._verify_sign_in(acc, beta_url=dep["beta_url"]):
                await drop_account(d.db, repo.get("desk_project_id") or "", acc.name)
                await self.ship(mgr, repo, row, instance, tested=False,
                                why="Glyph's beta account no longer signs in — make the accounts again here")
                return
            path, _head = await d.checkout(mgr, repo, repo.get("desk_branch") or "", home=d.home, sub=f"beta-{n}")
            setup, why_not = await d.setup.prepare(repo, path)
            setup = setup or f"this copy could not be set up ({why_not[:600]}); beta itself is not affected"
            sha = row.get("fix_sha") or ""
            verdict, checked = "inconclusive", None
            for _try in range(2):
                verdict, checked = await d.tester.run_tester(
                    mgr, repo, row, path=path, base=f"{sha}~1", sha=sha, url=dep["beta_url"], why="",
                    where="on beta, as a user — beta is a shared environment", accounts=[acc], admin=admin,
                    setup=setup)
                if verdict != "inconclusive":
                    break
            if verdict == "pass":
                await self.ship(mgr, repo, row, instance, tested=True)
                return
            what = findings_text(checked) if checked is not None and verdict == "fail" else \
                "The Tester could not show evidence on beta either way, twice."
            await self.revert(mgr, repo, row, instance, path=path, what=what)
        except Exception as e:                             # noqa: BLE001 — never leave the issue busy
            traceback.print_exc()
            await fix.stop(mgr, repo, row, instance, f"Glyph hit an error while testing on beta ({type(e).__name__})")

    async def ship(self, mgr, repo, row, instance, *, tested: bool, why: str = "") -> None:
        branch, pr = repo.get("desk_branch") or "", row.get("pr_number")
        line = (f"Fixed on `{branch}` in #{pr}, deployed and tested on beta." if tested else
                f"Fixed on `{branch}` in #{pr} and deployed; not tested on beta yet.")
        # Why it was not tested is Glyph's business (no account, a login beta wiped): the Issue desk tab
        # shows it from the row; the issue only learns it is not tested (30/11).
        await self.desk.fix._end(mgr, repo, row, instance, state="shipped", heading="Fixed", lines=[line],
                                 add=(SHIPPED,), remove=(FIXING, PROPOSED, "glyph:answered"), reason="",
                                 stopped_why="" if tested else (why or "Glyph has no beta account yet"))
        # Done is tested on beta (30/11): an issue merged and deployed but not tested there stays open,
        # so nobody reads a fix nobody saw work as finished.
        if tested:
            await mgr.close_issue_rest(repo["slug"], row["number"], "")

    async def revert(self, mgr, repo, row, instance, *, path: str, what: str) -> None:
        from glyph.github.desk import NEEDS_HUMAN
        d, fix = self.desk, self.desk.fix
        slug, n = repo["slug"], row["number"]
        branch, pr, sha = repo.get("desk_branch") or "", row.get("pr_number"), row.get("fix_sha") or ""
        default = await d.live_default_branch(mgr, repo)

        async def human(why: str):
            await fix._end(mgr, repo, row, instance, state="needs-human",
                           heading="The fix failed on beta and could not be reverted — a person needs to look",
                           lines=[why, what], add=(NEEDS_HUMAN,), reason=what)
        if not default or branch == default:
            await human(f"`{branch}` is the default branch, so a person reverts the fix")
            return
        if not sha or not await self.revert_commit(path, sha, author=fix._author(mgr, repo)):
            await human("the revert does not apply cleanly — someone built on the fix")
            return
        pushed, err = await fix.push(mgr, repo, path, f"glyph/revert-{n}")
        if not pushed:
            await human(f"the revert could not be pushed ({err})")
            return
        opened = await mgr.create_pr_rest(slug, head=f"glyph/revert-{n}", base=branch, title=f"Revert #{pr} (fix for #{n})",
                                          body=f"The fix for #{n} failed when tested on beta:\n\n{what}")
        if not opened.get("ok"):
            await human(f"the revert PR could not be opened ({opened.get('error', '')[:200]})")
            return
        merged = await mgr.merge_pr_rest(slug, opened["number"], title=f"Revert #{pr} (fix for #{n}) (#{opened['number']})")
        if not merged.get("ok"):
            await human(f"the revert #{opened['number']} could not be merged ({merged.get('error', '')[:200]})")
            return
        await fix._end(mgr, repo, row, instance, state="revert-wait",
                       heading=f"The fix failed on beta; it is reverted in #{opened['number']} and beta is deployed again",
                       lines=[what], remove=(FIXING,), reason=what)

    async def after_revert_deployed(self, mgr, repo, row, instance) -> None:
        """The revert is on beta: hand the Tester's findings to the Worker (or a person at round 3)."""
        fresh = await self.desk.db.get_desk_issue(repo["slug"], row["number"]) or row
        await self.desk.tester.failed_round(mgr, repo, fresh, instance, what=fresh.get("reason") or "",
                                            where="on beta")
