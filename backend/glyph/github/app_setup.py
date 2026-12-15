"""Connecting GitHub in one flow — GitHub's manifest flow for apps
(docs/superpowers/specs/2026-11-29-github-app-design.md §Setup).

Glyph hands the browser a filled-in app (the manifest) to post to GitHub; the person presses Create;
GitHub sends the browser back with a one-hour code, which Glyph exchanges for the app's id and key;
the browser goes on to the app's install page, and GitHub sends it back once more after installing.
The `state` handed out with each manifest is what ties the first return to a Connect pressed here: a
code arriving with any other state is never exchanged."""
from __future__ import annotations

import re
import secrets
import time
from urllib.parse import urlparse

from glyph.github.app_auth import GithubAuth

STATE_TTL_S = 3600
#: Fixed when the app is created — adding one later makes every installation approve again.
PERMISSIONS = {"contents": "write", "issues": "write", "pull_requests": "write", "metadata": "read",
               "checks": "read", "statuses": "read"}
_OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")


class SetupError(ValueError):
    """Something the person can act on, in plain words (never carries a key)."""


def check_origin(origin: str) -> str:
    """`http(s)://host[:port]` exactly — the address the person's browser uses, so GitHub sends it
    back there. Anything else (a path, a query, another scheme) is refused."""
    u = urlparse((origin or "").strip())
    if u.scheme not in ("http", "https") or not u.netloc or u.path not in ("", "/") or u.query or u.fragment:
        raise SetupError("the address Glyph is opened at could not be read")
    return f"{u.scheme}://{u.netloc}"


def check_owner(owner: str) -> str:
    owner = (owner or "").strip()
    if not _OWNER.match(owner):
        raise SetupError(f"{owner!r} is not a GitHub organisation or account name")
    return owner


class SetupStates:
    """The states handed out with a manifest, each usable once, for an hour. In memory: a restart
    mid-setup means pressing Connect again."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._states: dict[str, dict] = {}

    def new(self, owner: str, owner_type: str, origin: str) -> str:
        now = self._clock()
        self._states = {k: v for k, v in self._states.items() if now - v["at"] < STATE_TTL_S}
        state = secrets.token_urlsafe(24)
        self._states[state] = {"at": now, "owner": owner, "owner_type": owner_type, "origin": origin}
        return state

    def take(self, state: str) -> dict | None:
        got = self._states.pop(state or "", None)
        if got is None or self._clock() - got["at"] >= STATE_TTL_S:
            return None
        return got


def manifest(owner: str, origin: str, *, existing: bool) -> dict:
    return {
        "name": f"Glyph {owner}" + (" 2" if existing else ""),
        "url": f"{origin}/",
        "public": False,
        "hook_attributes": {"url": f"{origin}/api/github/app/hook", "active": False},
        "redirect_url": f"{origin}/api/github/app/created",
        "setup_url": f"{origin}/api/github/app/installed",
        "default_permissions": dict(PERMISSIONS),
    }


def action_url(owner: str, owner_type: str, state: str) -> str:
    if owner_type == "User":
        return f"https://github.com/settings/apps/new?state={state}"
    return f"https://github.com/organizations/{owner}/settings/apps/new?state={state}"


async def owner_type(auth: GithubAuth, owner: str) -> tuple[str, str]:
    """(login as GitHub spells it, "Organization" | "User") — the manifest goes to a different page for each."""
    r = await auth.request("GET", f"/users/{owner}")
    if r.status_code == 404:
        raise SetupError(f"GitHub has no organisation or account named {owner!r}")
    if r.status_code != 200:
        raise SetupError(f"GitHub did not answer (HTTP {r.status_code})")
    got = r.json()
    kind = got.get("type")
    if kind not in ("Organization", "User"):
        raise SetupError(f"{owner!r} is not an organisation or account")
    return str(got.get("login") or owner), kind


async def bot_of(auth: GithubAuth, slug: str) -> tuple[str, int | None]:
    """The app's bot account — `<slug>[bot]` — and its numeric id (the noreply address needs it)."""
    login = f"{slug}[bot]"
    try:
        r = await auth.request("GET", f"/users/{slug}%5Bbot%5D")
    except Exception:                                    # noqa: BLE001 - the id is a nicety; keep the app
        return login, None
    if r.status_code != 200:
        return login, None
    return str(r.json().get("login") or login), int(r.json().get("id") or 0) or None


async def convert(auth: GithubAuth, code: str, entry: dict) -> dict:
    """Exchange the code GitHub sent back for the new app — the record Glyph stores."""
    r = await auth.request("POST", f"/app-manifests/{code}/conversions")
    if r.status_code != 201:
        raise SetupError(f"GitHub did not hand over the new app (HTTP {r.status_code})")
    got = r.json()
    login, bot_id = await bot_of(auth, got["slug"])
    return {"owner": entry["owner"], "owner_type": entry["owner_type"], "app_id": int(got["id"]),
            "client_id": str(got.get("client_id") or ""), "slug": str(got["slug"]), "pem": str(got["pem"]),
            "bot_login": login, "bot_id": bot_id, "installation_id": None, "origin": entry["origin"]}


async def installation_account(auth: GithubAuth, app: dict, installation_id: int) -> str | None:
    """The account `installation_id` is installed on, if it is an installation of `app`."""
    try:
        r = await auth.request("GET", f"/app/installations/{int(installation_id)}", jwt_app=app)
    except Exception:                                    # noqa: BLE001 - not this app, or unreachable
        return None
    if r.status_code != 200:
        return None
    return ((r.json().get("account") or {}).get("login")) or None


async def app_from_key(auth: GithubAuth, owner: str, kind: str, app_id: int, pem: str, origin: str) -> dict:
    """An app made by hand: its id and private key, checked by asking GitHub who the key belongs to."""
    probe = {"owner": owner, "owner_type": kind, "app_id": int(app_id), "client_id": "", "pem": pem}
    try:
        r = await auth.request("GET", "/app", jwt_app=probe)
    except ValueError:
        raise SetupError("that is not a private key (.pem) GitHub made for an app") from None
    except Exception:                                    # noqa: BLE001 - a malformed key raises from cryptography
        raise SetupError("that is not a private key (.pem) GitHub made for an app") from None
    if r.status_code != 200:
        raise SetupError(f"GitHub refused that app id and key (HTTP {r.status_code})")
    got = r.json()
    login, bot_id = await bot_of(auth, got["slug"])
    return {**probe, "client_id": str(got.get("client_id") or ""), "slug": str(got["slug"]),
            "bot_login": login, "bot_id": bot_id, "installation_id": None, "origin": origin}
