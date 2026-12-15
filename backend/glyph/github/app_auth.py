"""Which credential Glyph uses for a repository, and whether it works
(docs/superpowers/specs/2026-11-29-github-app-design.md).

A GitHub App per repository owner is the way in: its private key signs a short JWT, the JWT buys a
one-hour installation token, and the installation says which repositories that token reaches. The
bot account's personal access token (PAT) stays as the fallback for a repository no app covers — and
for anyone who cannot create an app on an organisation.

Nothing here is ever logged or returned: the key lives in the app record, tokens only in memory.
`status()` is what the person sees, and it reports what GitHub answered just now (cached a minute) —
a rejected key or token is "rejected", never a connected pill over a dead credential."""
from __future__ import annotations

import base64
import json
import re
import time
from datetime import datetime
from typing import Awaitable, Callable, Literal

import httpx

API = "https://api.github.com"
#: Reuse a token until this many seconds before GitHub says it expires.
REFRESH_BEFORE_S = 300
STATUS_TTL_S = 60

_URL = re.compile(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", re.I)


class AppError(Exception):
    """Why an app gave no token: GitHub refused its key, it is not installed, or GitHub was out of reach."""

    def __init__(self, kind: Literal["rejected", "not_installed", "unreachable"], detail: str = ""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind


def owner_repo(url_or_slug: str) -> tuple[str, str]:
    """(owner, name) from a GitHub URL (HTTPS or SSH) or a Glyph slug `owner__name`."""
    s = (url_or_slug or "").strip()
    m = _URL.search(s)
    if m:
        return m.group(1), m.group(2)
    if "__" in s and "/" not in s:
        owner, name = s.split("__", 1)
        return owner, name
    raise ValueError(f"not a GitHub repository: {url_or_slug!r}")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_jwt(app: dict, now: float) -> str:
    """The app's RS256 JWT: issued a minute in the past (clock drift), valid nine minutes (GitHub's
    ceiling is ten), issuer = the client id (GitHub's recommendation; the app id when none)."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    key = serialization.load_pem_private_key(app["pem"].encode(), password=None)
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64(json.dumps({"iat": int(now) - 60, "exp": int(now) + 540,
                            "iss": app.get("client_id") or app["app_id"]}, separators=(",", ":")).encode())
    sig = key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{_b64(sig)}"


def install_url(app: dict) -> str:
    return f"https://github.com/apps/{app['slug']}/installations/new"


def manage_url(app: dict) -> str:
    if app.get("owner_type") == "User":
        return f"https://github.com/settings/apps/{app['slug']}"
    return f"https://github.com/organizations/{app['owner']}/settings/apps/{app['slug']}"


def _epoch(iso: str) -> float:
    return datetime.fromisoformat((iso or "").replace("Z", "+00:00")).timestamp()


class GithubAuth:
    def __init__(self, apps_getter: Callable[[], dict], pat_getter: Callable[[], str], *,
                 pat_identity_getter: Callable[[], tuple[str, int] | None] = lambda: None,
                 transport: httpx.AsyncBaseTransport | None = None, clock: Callable[[], float] = time.time,
                 save_app: Callable[[dict], Awaitable[None]] | None = None):
        self._apps = apps_getter
        self._pat = pat_getter
        self._pat_identity = pat_identity_getter
        self._transport = transport
        self._clock = clock
        self._save_app = save_app
        self._tokens: dict[str, tuple[str, float, frozenset[str]]] = {}   # owner -> (token, expires, repos)
        self._failed: dict[str, tuple[float, AppError]] = {}   # owner -> (when, why): not retried for a minute
        self._reread: dict[str, float] = {}                    # owner -> when its repo list was last re-read
        self._status: tuple[float, list[dict]] | None = None

    # ---- the one HTTP door -----------------------------------------------------------------------
    async def request(self, method: str, path: str, *, token: str | None = None, jwt_app: dict | None = None,
                      json: dict | None = None) -> httpx.Response:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if jwt_app is not None:
            headers["Authorization"] = f"Bearer {make_jwt(jwt_app, self._clock())}"
        elif token:
            headers["Authorization"] = f"Bearer {token}"
        async with httpx.AsyncClient(base_url=API, transport=self._transport, timeout=20) as client:
            return await client.request(method, path, headers=headers, json=json)

    # ---- an app's token --------------------------------------------------------------------------
    def _app_for(self, owner: str) -> dict | None:
        return (self._apps() or {}).get(owner.lower())

    async def _installation(self, app: dict, *, stored: bool = True) -> int:
        if stored and app.get("installation_id"):
            return int(app["installation_id"])
        kind = "users" if app.get("owner_type") == "User" else "orgs"
        r = await self.request("GET", f"/{kind}/{app['owner']}/installation", jwt_app=app)
        if r.status_code == 404:
            raise AppError("not_installed")
        if r.status_code in (401, 403):
            raise AppError("rejected", f"HTTP {r.status_code}")
        if r.status_code != 200:
            raise AppError("unreachable", f"HTTP {r.status_code}")
        inst = int(r.json()["id"])
        if self._save_app is not None:                   # found without the setup callback: remember it
            await self._save_app({**app, "installation_id": inst})
        return inst

    async def _repos(self, token: str) -> frozenset[str]:
        names: set[str] = set()
        path: str | None = "/installation/repositories?per_page=100"
        while path:
            r = await self.request("GET", path, token=token)
            if r.status_code != 200:
                raise AppError("rejected" if r.status_code in (401, 403) else "unreachable", f"HTTP {r.status_code}")
            names.update(str(x.get("full_name") or "").lower() for x in r.json().get("repositories") or [])
            nxt = r.links.get("next", {}).get("url")
            path = nxt[len(API):] if nxt and nxt.startswith(API) else None
        return frozenset(n for n in names if n)

    async def _app_token(self, app: dict) -> tuple[str, frozenset[str]]:
        """The owner's installation token and the repositories it reaches. A failure is remembered
        for a minute — a dead app must not cost a JWT and a round trip on every git/gh call."""
        owner = app["owner"].lower()
        now = self._clock()
        cached = self._tokens.get(owner)
        if cached and cached[1] - now > REFRESH_BEFORE_S:
            return cached[0], cached[2]
        failed = self._failed.get(owner)
        if failed and now - failed[0] < STATUS_TTL_S:
            raise failed[1]
        try:
            got = await self._mint(app)
        except AppError as exc:
            self._failed[owner] = (now, exc)
            raise
        self._failed.pop(owner, None)
        return got

    async def _mint(self, app: dict) -> tuple[str, frozenset[str]]:
        owner = app["owner"].lower()
        try:
            inst = await self._installation(app)
            r = await self.request("POST", f"/app/installations/{inst}/access_tokens", jwt_app=app)
            if r.status_code == 404 and app.get("installation_id"):
                # The stored installation is gone (uninstalled, installed again without the setup
                # callback reaching Glyph): look it up by owner once.
                fresh = await self._installation(app, stored=False)
                if fresh != inst:
                    if self._save_app is not None:
                        await self._save_app({**app, "installation_id": fresh})
                    r = await self.request("POST", f"/app/installations/{fresh}/access_tokens", jwt_app=app)
            if r.status_code == 404:
                raise AppError("not_installed")
            if r.status_code in (401, 403):
                raise AppError("rejected", f"HTTP {r.status_code}")
            if r.status_code != 201:
                raise AppError("unreachable", f"HTTP {r.status_code}")
            got = r.json()
            token, expires = str(got["token"]), _epoch(got["expires_at"])
            repos = await self._repos(token)
        except httpx.HTTPError as exc:
            raise AppError("unreachable", type(exc).__name__) from None
        self._tokens[owner] = (token, expires, repos)
        return token, repos

    async def _live_repos(self, app: dict) -> frozenset[str]:
        """Ask GitHub NOW which repositories the app reaches — a cached token is not proof it still
        works. A token refused since it was cached is dropped and minted once more."""
        owner = app["owner"].lower()
        token, _repos = await self._app_token(app)
        try:
            repos = await self._repos(token)
        except AppError as exc:
            if exc.kind != "rejected":
                raise
            self._tokens.pop(owner, None)
            token, repos = await self._app_token(app)
        except httpx.HTTPError as exc:
            raise AppError("unreachable", type(exc).__name__) from None
        cached = self._tokens.get(owner)
        if cached:
            self._tokens[owner] = (cached[0], cached[1], repos)
        return repos

    async def _covering(self, url_or_slug: str) -> str:
        """The installation token of the app covering this repository, or "" when none does (or works)."""
        owner, name = owner_repo(url_or_slug)
        app = self._app_for(owner)
        if app is None:
            return ""
        try:
            token, repos = await self._app_token(app)
        except AppError:
            return ""
        full = f"{owner}/{name}".lower()
        if full not in repos and self._clock() - self._reread.get(owner.lower(), 0) >= STATUS_TTL_S:
            # Added to the installation (or created under "All repositories") since the token was
            # minted: read the list again — at most once a minute per owner.
            self._reread[owner.lower()] = self._clock()
            try:
                repos = await self._repos(token)
            except (AppError, httpx.HTTPError):
                return ""
            cached = self._tokens.get(owner.lower())
            if cached:
                self._tokens[owner.lower()] = (cached[0], cached[1], repos)
        return token if full in repos else ""

    # ---- what callers use ------------------------------------------------------------------------
    async def token_for(self, url_or_slug: str) -> str:
        return await self._covering(url_or_slug) or (self._pat() or "")

    async def via(self, url_or_slug: str) -> Literal["app", "token", "none"]:
        if await self._covering(url_or_slug):
            return "app"
        return "token" if self._pat() else "none"

    def identity_for(self, url_or_slug: str) -> tuple[str, int] | None:
        """The bot a repository's work is done as — from what is cached, never the network."""
        try:
            owner, name = owner_repo(url_or_slug)
        except ValueError:
            return self._pat_identity()
        app, cached = self._app_for(owner), self._tokens.get(owner.lower())
        if app and cached and f"{owner}/{name}".lower() in cached[2] and app.get("bot_login") and app.get("bot_id"):
            return str(app["bot_login"]), int(app["bot_id"])
        return self._pat_identity()

    def pat(self) -> str:
        return self._pat() or ""

    async def check(self, owner: str) -> str:
        """Mint a token for `owner`'s app now (finding and recording its installation on the way):
        "ok", or why not — "rejected" | "not_installed" | "unreachable" | "none" (no app)."""
        app = self._app_for(owner)
        if app is None:
            return "none"
        try:
            await self._app_token(app)
        except AppError as exc:
            return exc.kind
        return "ok"

    def invalidate(self) -> None:
        """A credential changed: the next status() and token ask GitHub again."""
        self._status = None
        self._failed.clear()

    def forget(self, owner: str) -> None:
        self._tokens.pop(owner.lower(), None)
        self._failed.pop(owner.lower(), None)
        self._status = None

    async def status(self) -> list[dict]:
        now = self._clock()
        if self._status and now - self._status[0] < STATUS_TTL_S:
            return self._status[1]
        out: list[dict] = []
        for app in (self._apps() or {}).values():
            entry = {"owner": app["owner"], "kind": "app", "state": "ok", "bot_login": app.get("bot_login") or None,
                     "slug": app.get("slug"), "repos": None, "install_url": install_url(app),
                     "manage_url": manage_url(app)}
            try:
                entry["repos"] = len(await self._live_repos(app))
            except AppError as exc:
                entry["state"] = exc.kind
            out.append(entry)
        pat = self._pat() or ""
        if pat:
            entry = {"kind": "token", "owner": "", "state": "ok", "bot_login": None}
            try:
                r = await self.request("GET", "/user", token=pat)
                if r.status_code == 200:
                    entry["bot_login"] = r.json().get("login") or None
                else:
                    entry["state"] = "rejected" if r.status_code in (401, 403) else "unreachable"
            except httpx.HTTPError:
                entry["state"] = "unreachable"
            out.append(entry)
        self._status = (now, out)
        return out
