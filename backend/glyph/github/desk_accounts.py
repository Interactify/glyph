"""Glyph's own accounts on beta (docs/superpowers/specs/2026-11-28-issue-desk-fix-deploy-hunt-design.md §6).

Made ONCE, in an ordinary session the person watches (not unattended): the model works out how this
project creates users and runs what it takes — through the existing approval gate. The passwords are
made here, by code, and given to that session's shell as project secrets ($GLYPH_BETA_USER_PASSWORD,
$GLYPH_BETA_ADMIN_PASSWORD), so the model writes the variable and never sees the value. An account is
kept only after code signed in with it on beta, and is stored as a project account (knowledge/
surfaces.py) whose values never leave the process."""
from __future__ import annotations

import secrets
import uuid
from urllib.parse import urlparse

from glyph.knowledge.surfaces import Account, Surface, dump, parse

USER, ADMIN = "glyph-user", "glyph-admin"
USER_VAR, ADMIN_VAR = "GLYPH_BETA_USER_PASSWORD", "GLYPH_BETA_ADMIN_PASSWORD"
KIND = "beta_accounts"


def _pending_key(project_id: str) -> str:
    return f"desk_accounts_session:{project_id}"


def usernames(beta_url: str) -> tuple[str, str]:
    host = urlparse(beta_url).hostname or "beta.invalid"
    return f"glyph-user@{host}", f"glyph-admin@{host}"


def directive(deploy: dict) -> str:
    user, admin = usernames(deploy["beta_url"])
    return "\n\n".join([
        f"Create two accounts for Glyph on this project's beta at {deploy['beta_url']} — an ordinary user "
        f"`{user}` and an admin `{admin}`. Glyph uses them to test fixes on beta as a user would.",
        f"Their passwords are in the environment: ${USER_VAR} and ${ADMIN_VAR}. Use the variables in your "
        "commands; never print, echo or write the values anywhere.",
        "First find out how this project creates users — its registration page, a seeder, a framework "
        "command (artisan, manage.py, rails), or its database — by reading the code. The beta deploy "
        f"lives in {deploy['folder']} (`{deploy['command']}`); read it to see how the server is reached. "
        "Give the ordinary user its own company or organisation where the app has one, so it can never "
        "see other customers, enable the app's main modules/features for that test company, and seed a "
        "small set of realistic sample data inside it (such as a sample project, list/queue/review items "
        "or assets) so Glyph can click through and test the app's real flows like a human user instead of "
        "landing on empty screens; make the admin an admin. Ask before anything you are unsure of: this "
        "beta is a copy of production.",
        "Finish by calling `report_accounts` with the sign-in page and the two usernames. Glyph then signs "
        "in with each itself and keeps only the accounts that work.",
    ])


async def start_accounts_session(db, engine, project_id: str, deploy: dict) -> str:
    await db.set_project_var(project_id, USER_VAR, secrets.token_urlsafe(18), secret=True)
    await db.set_project_var(project_id, ADMIN_VAR, secrets.token_urlsafe(18), secret=True)
    sid = uuid.uuid4().hex
    await db.create_session(sid, project_id, "🔑 Create Glyph's beta accounts", kind=KIND)
    await db.set_session_working_dir(sid, deploy["folder"])
    await db.set_setting(_pending_key(project_id), sid)
    await engine.enqueue(sid, project_id, directive(deploy))
    return sid


async def _default_sign_in(acc: Account) -> bool:
    """Sign in on beta in a headless browser; True only when the browser LEFT the sign-in page."""
    import asyncio
    from glyph.tools.browser import BrowserArgs, BrowserTool
    tool = BrowserTool(vision=False, accounts=[acc])
    try:
        res = await tool.run(BrowserArgs(action="sign_in", account=acc.name))
        if not (isinstance(res, dict) and res.get("ok") is True):
            return False
        for _ in range(50):
            page = getattr(tool, "_page", None)
            url = str(getattr(page, "url", "") or "")
            if url and url.split("?")[0].rstrip("/") != acc.sign_in_url.split("?")[0].rstrip("/"):
                return True
            await asyncio.sleep(0.1)
        return False
    except Exception:                                  # noqa: BLE001 — an account that cannot sign in is not kept
        return False
    finally:
        try:
            await tool.close()
        except Exception:                              # noqa: BLE001
            pass


def _origin(url: str) -> str:
    u = urlparse(url or "")
    return f"{u.scheme}://{u.netloc}".lower() if u.scheme and u.netloc else ""


async def signs_in(acc: Account, *, beta_url: str, sign_in=None) -> bool:
    """Code signs in on beta with `acc` — only on beta's own origin: the password is typed there."""
    if not acc.sign_in_url or _origin(acc.sign_in_url) != _origin(beta_url):
        return False
    return await (sign_in or _default_sign_in)(acc)


async def drop_account(db, project_id: str, name: str) -> None:
    surfaces, accounts = parse((await db.get_project(project_id) or {}).get("surfaces") or "")
    accounts = [a for a in accounts if a.name != name]
    if name == USER:
        surfaces = [s for s in surfaces if s.name != "beta"]
    await db.set_project_surfaces(project_id, dump(surfaces, accounts))


async def prove_and_store(db, project_id: str, report: dict, *, beta_url: str, sign_in=None) -> dict:
    env = await db.get_project_env(project_id)
    candidates = [(USER, report.get("user_username") or "", env.get(USER_VAR) or ""),
                  (ADMIN, report.get("admin_username") or "", env.get(ADMIN_VAR) or "")]
    kept: list[Account] = []
    for name, username, password in candidates:
        if not username or not password:
            continue
        acc = Account(name=name, username=username, password=password, sign_in_url=report.get("sign_in_url") or "")
        if await signs_in(acc, beta_url=beta_url, sign_in=sign_in):
            kept.append(acc)
    surfaces, accounts = parse((await db.get_project(project_id) or {}).get("surfaces") or "")
    accounts = [a for a in accounts if a.name not in (USER, ADMIN)] + kept
    surfaces = [s for s in surfaces if s.name != "beta"]
    if any(a.name == USER for a in kept):
        surfaces.append(Surface(name="beta", url=beta_url, account=USER))
    await db.set_project_surfaces(project_id, dump(surfaces, accounts))
    return {"user": any(a.name == USER for a in kept), "admin": any(a.name == ADMIN for a in kept)}


async def finish_pending(db, project_ids, *, deploys: dict, sign_in=None) -> None:
    """When a project's accounts session has ended, prove what it reported — once."""
    from glyph.github.desk_fix import last_report
    for pid in project_ids:
        sid = await db.get_setting(_pending_key(pid))
        if not sid:
            continue
        s = await db.get_session(sid)
        if s is None:
            await db.set_setting(_pending_key(pid), "")
            continue
        if (s.get("status") or "") not in ("done", "error", "stopped"):
            continue
        await db.set_setting(_pending_key(pid), "")
        report = last_report(await db.get_tool_events(sid), "report_accounts")
        dep = deploys.get(pid)
        if report and dep:
            await prove_and_store(db, pid, report, beta_url=dep["beta_url"], sign_in=sign_in)


def account_status(raw_surfaces: str) -> dict:
    _s, accounts = parse(raw_surfaces or "")
    names = {a.name for a in accounts}
    return {"user": "ok" if USER in names else "missing", "admin": "ok" if ADMIN in names else "missing"}


def glyph_accounts(raw_surfaces: str) -> dict[str, Account]:
    _s, accounts = parse(raw_surfaces or "")
    return {a.name: a for a in accounts if a.name in (USER, ADMIN)}
