"""`/api/computer/*`: what Settings → Computer use shows, and its two buttons. The setup and the
controller are the host's, read at call time (never an import of the server)."""
from __future__ import annotations

import contextlib
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from glyph import config
from glyph.plugins import packages
from glyph.plugins.computer import driver

router = APIRouter()

#: The frontend's dev server (frontend/vite.config.ts: `server.port`), which proxies /api here.
DEV_FRONTEND_PORT = 5273
_LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})


def own_origin(request: Request) -> bool:
    """Was this request sent by Glyph's own page — or by no page at all?

    A browser puts `Origin` on every cross-site POST, so a web page the person merely visits can
    reach localhost:8765 but cannot hide where it came from (final review I1: a page could start the
    driver install without the Settings dialog). Glyph's own origins:
    - no `Origin` at all: the CLI and scripts on this Mac, not a web page;
    - a loopback name (localhost, 127.0.0.1, [::1]) at Glyph's port or the dev frontend's;
    - the page's own address, when the caller is NOT loopback — Glyph opened over the network
      (network access), where the login middleware has already vouched for the caller. On loopback
      a same-origin match proves nothing: DNS rebinding points evil.example at 127.0.0.1, and its
      page's Origin then equals the Host it asks.
    "null" (a sandboxed frame, a file:// page) is nobody's own."""
    origin = request.headers.get("origin")
    if origin is None:
        return True
    try:
        o = urlsplit(origin.strip())
        port = o.port or (443 if o.scheme == "https" else 80)
    except ValueError:
        return False
    if o.scheme not in ("http", "https") or not o.hostname:
        return False
    if o.hostname in _LOOPBACK_NAMES and port in (config.SERVER_PORT, DEV_FRONTEND_PORT):
        return True
    from glyph.auth import peer_is_loopback
    host = (request.headers.get("host") or "").casefold()
    return (not peer_is_loopback(request)) and bool(host) and o.netloc.casefold() == host


def _refused() -> JSONResponse:
    return JSONResponse({"ok": False, "error": "refused: this request came from a web page that is "
                                               "not Glyph's own (its Origin)"}, status_code=403)


def _host():
    return packages.host()                 # the server that is RUNNING — never import it


@router.get("/api/computer/status")
async def computer_status():
    """The install state, the two macOS permissions (asked of the installed driver only — `None`
    when it is not installed, or when it cannot say) and which conversation operates which app."""
    host = _host()
    out = dict(host.computer_setup.status()) if host.computer_setup is not None else {
        "state": "unsupported" if not driver.platform_ok() else "not_installed"}
    perms = None
    if driver.installed():
        with contextlib.suppress(Exception):
            perms = await driver.permissions()
    out["permissions"] = perms
    ctl = host.computer_controller
    out["operating"] = ctl.operating() if ctl is not None else []
    return out


@router.get("/api/computer/install/plan")
async def computer_install_plan():
    """What Install will fetch: the source URL, the size and the checksum — shown BEFORE anything
    is downloaded."""
    try:
        return await _host().computer_setup.plan()
    except Exception as exc:                       # noqa: BLE001 — said in words
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


class InstallBody(BaseModel):
    sha256: str


@router.post("/api/computer/install")
async def computer_install(body: InstallBody, request: Request):
    """The ONE way an install starts: a person pressing Install after seeing the plan. The checksum
    they were shown comes back here and must still be the release's. A web page that is not
    Glyph's own cannot press it (`own_origin`)."""
    if not own_origin(request):
        return _refused()
    return await _host().computer_setup.start(body.sha256)


@router.post("/api/computer/permissions/request")
async def computer_request_permissions(request: Request):
    """Show macOS's own permission prompts for CuaDriver (`cua-driver permissions grant`). Glyph
    cannot grant them; the person does, in System Settings."""
    if not own_origin(request):
        return _refused()
    if not driver.installed():
        return {"ok": False, "error": "Cua Driver is not installed"}
    try:
        return await driver.request_permissions()
    except Exception as exc:                       # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
