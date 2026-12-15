"""Turn `tailscale serve` (HTTPS on 443 -> the loopback serve listener) on and off.

The person may already use 443 for something of their own, and Glyph does not rely on how far
`serve --https=443 off` reaches. So it only ever acts after reading the status, fails closed on any
status it cannot read, and only touches a 443 whose ONLY handler is `/` -> its own proxy."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
from dataclasses import dataclass

CLI_TIMEOUT = 10.0
# Module-level so tests can point it at nothing and never reach the real app.
MAC_APP_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
DNS_ADMIN = "https://login.tailscale.com/admin/dns"


@dataclass
class ServeState:
    ok: bool = False
    url: str = ""
    ours: bool = False
    problem: str = ""
    detail: str = ""
    taken_by: str = ""


def find_cli() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    if os.path.isfile(MAC_APP_CLI) and os.access(MAC_APP_CLI, os.X_OK):
        return MAC_APP_CLI
    return None


class _NotInstalled(Exception):
    pass


async def _run(*args: str, timeout: float | None = None) -> tuple[int, str, str]:
    cli = find_cli()
    if cli is None:
        raise _NotInstalled()
    limit = CLI_TIMEOUT if timeout is None else timeout
    # Own session so a script's child (the thing actually holding the pipes) dies with it.
    proc = await asyncio.create_subprocess_exec(
        cli, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=True)
    try:
        async with asyncio.timeout(limit):
            out, err = await proc.communicate()
    except BaseException:
        # Always the group: the leader may have exited while a child still holds the pipes.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


async def _call(what: str, *args: str) -> tuple[int, str, str] | ServeState:
    """_run, with every way of not getting an answer turned into a ServeState."""
    try:
        return await _run(*args)
    except _NotInstalled:
        return ServeState(problem="not_installed", detail=(
            "Tailscale is not installed; get it from https://tailscale.com/download and log in."))
    except TimeoutError:
        return _failed(f"`tailscale {what}` did not answer in time.")
    except OSError as e:
        # e.g. "Bad CPU type in executable" on a Mac without Rosetta, or a file that is not executable.
        return _failed(f"`tailscale {what}` could not be started: {e}")


def _failed(detail: str) -> ServeState:
    return ServeState(problem="failed", detail=detail)


def _classify(stderr: str) -> ServeState:
    low = stderr.lower()
    if "access denied" in low or "--operator" in low:
        return ServeState(problem="needs_operator", detail=(
            "Tailscale only lets root change serve settings; run "
            "`sudo tailscale set --operator=$USER` once, then try again."))
    if "HTTPS" in stderr and "not enabled" in stderr:
        return ServeState(problem="https_disabled", detail=(
            f"Turn on HTTPS certificates for your tailnet at {DNS_ADMIN}, then try again."))
    if "not running" in low or "needslogin" in low or "stopped" in low or "logged out" in low:
        return ServeState(problem="not_running", detail="Open Tailscale and log in, then try again.")
    first = next((ln.strip() for ln in stderr.splitlines() if ln.strip()), "no output")
    return _failed(f"`tailscale serve` failed: {first}")


def _unreadable(why: str) -> ServeState:
    # An unreadable config is never "nothing on 443": adding to it could cover the person's own.
    return _failed(f"`tailscale serve status --json` was not understood ({why}); Glyph changed nothing.")


async def serve_status(port: int) -> ServeState:
    res = await _call("serve status", "serve", "status", "--json")
    if isinstance(res, ServeState):
        return res
    code, out, err = res
    if code != 0:
        state = _classify(out + "\n" + err)
        if state.problem in ("needs_operator", "https_disabled"):
            # Reading the status needs neither; do not blame them for an unrelated failure.
            return _failed(f"`tailscale serve status` exited {code}: {(err or out).strip()[:200]}")
        if state.problem == "failed" and not (err.strip() or out.strip()):
            state.detail = f"`tailscale serve status` exited {code} with no output."
        return state
    if not out.strip():
        return _unreadable("empty output")
    try:
        data = json.loads(out)
    except ValueError:
        return _unreadable("not JSON")
    if not isinstance(data, dict):
        return _unreadable("not an object")
    web = data.get("Web", {})
    tcp = data.get("TCP", {})
    funnel = data.get("AllowFunnel", {})
    if web is None:
        web = {}
    if tcp is None:
        tcp = {}
    if funnel is None:
        funnel = {}
    if not (isinstance(web, dict) and isinstance(tcp, dict) and isinstance(funnel, dict)):
        return _unreadable("Web, TCP or AllowFunnel is not an object")
    ours_proxy = f"http://127.0.0.1:{port}"
    off_cmd = "tailscale funnel --https=443 off"
    found: ServeState | None = None
    for hostport, conf in web.items():
        host, _, hp = str(hostport).rpartition(":")
        if hp != "443":
            continue
        handlers = conf.get("Handlers") if isinstance(conf, dict) else None
        if not isinstance(handlers, dict) or not all(isinstance(h, dict) for h in handlers.values()):
            return _unreadable("a handler is not an object")
        if funnel.get(hostport) is True:
            return ServeState(problem="port_taken", taken_by="Tailscale Funnel", detail=(
                "Funnel exposes port 443 to the public internet, and Glyph's phone door must stay on "
                f"your tailnet; turn it off with `{off_cmd}` and try again."))
        root = handlers.get("/")
        proxy = root.get("Proxy", "") if root else ""
        if set(handlers) == {"/"} and proxy == ours_proxy:
            found = found or ServeState(ok=True, url=f"https://{host}", ours=True)
            continue
        extra = sorted(p for p in handlers if p != "/")
        what = proxy or ", ".join(
            str(h.get("Proxy") or h.get("Path") or h.get("Text") or p) for p, h in handlers.items()
        ) or "something"
        if proxy == ours_proxy and extra:
            what = f"Glyph's address plus {', '.join(extra)}"
        return ServeState(problem="port_taken", taken_by=what, detail=(
            f"Port 443 on your tailnet already serves {what}; Glyph will not replace it. "
            "Run `tailscale serve --https=443 off` yourself if you want to free it."))
    if found:
        return found
    if "443" in tcp:
        return ServeState(problem="port_taken", taken_by="a TCP forward", detail=(
            "Port 443 on your tailnet is already forwarded; Glyph will not replace it. "
            "Run `tailscale serve --https=443 off` yourself if you want to free it."))
    return ServeState(ok=True)


async def serve_on(port: int) -> ServeState:
    state = await serve_status(port)
    if state.problem or state.ours:
        return state
    res = await _call("serve", "serve", "--bg", "--https=443", f"http://127.0.0.1:{port}")
    if isinstance(res, ServeState):
        return res
    code, out, err = res
    if code != 0:
        return _classify(err + "\n" + out)
    after = await serve_status(port)
    if after.problem or after.ours:
        return after
    return _failed("`tailscale serve` said it worked, but 443 does not serve Glyph.")


async def serve_off(port: int) -> ServeState:
    state = await serve_status(port)
    if not state.ours:
        return state
    res = await _call("serve off", "serve", "--https=443", "off")
    if isinstance(res, ServeState):
        return res
    code, out, err = res
    if code != 0:
        return _classify(err + "\n" + out)
    return await serve_status(port)
