"""Where Cua Driver lives on this Mac, and the fence that keeps a test run away from it.

Cua Driver (MIT, github.com/trycua/cua, libs/cua-driver) is installed as /Applications/CuaDriver.app;
its binary is `Contents/MacOS/cua-driver`, the target `_install-rust.sh` symlinks to. Glyph reaches
it only through the computer plugin's own MCP connection (decision D1) — never the host's MCP
manager, never the generic gateway (`is_driver_config`, used by mcp/adapter.py).

Every function in this package that would spawn the binary, `open` the app, or write under
`APPLICATIONS` calls `fence()` first. The test suite's autouse net sets `ALLOW_REAL_DRIVER = False`
and points `APPLICATIONS` at an empty temp folder, so nothing in a test run can reach the desktop.
"""
from __future__ import annotations

import os
import platform
import shlex
import sys
from pathlib import Path

APPLICATIONS = Path("/Applications")
APP_NAME = "CuaDriver.app"
BINARY_NAME = "cua-driver"

#: False under the test suite's net (tests/backend/conftest.py). Never set False in the product.
ALLOW_REAL_DRIVER = True


class RealDriverForbidden(RuntimeError):
    """A test run reached for the real Cua Driver (the fence is up)."""


def fence() -> None:
    """Refuse to go on when the real driver is off limits (a test run)."""
    if not ALLOW_REAL_DRIVER:
        raise RealDriverForbidden("the real Cua Driver is off limits here (the test net is up)")


def app_path() -> Path:
    return APPLICATIONS / APP_NAME


def binary_path() -> Path:
    return app_path() / "Contents" / "MacOS" / BINARY_NAME


def platform_ok() -> bool:
    """macOS 14 or later — what Cua Driver requires."""
    if sys.platform != "darwin":
        return False
    try:
        major = int((platform.mac_ver()[0] or "0").split(".")[0])
    except (ValueError, IndexError):
        return False
    return major >= 14


def installed() -> bool:
    """Is the driver's binary here, executable, on a Mac that can run it? Read from the disk every
    time; nothing is remembered."""
    if not platform_ok():
        return False
    b = binary_path()
    try:
        return b.is_file() and os.access(b, os.X_OK)
    except OSError:
        return False


def _inside_driver_bundle(path: str) -> bool:
    return any(part.casefold() == APP_NAME.casefold() for part in Path(path).parts)


def _names_the_driver(token: str) -> bool:
    """Does one command-line word start Cua Driver — by its name, from inside its bundle, or through
    a link that resolves into one? Compared casefolded: the Mac's file system is."""
    if not token:
        return False
    if os.path.basename(token).casefold() == BINARY_NAME:
        return True
    if _inside_driver_bundle(token):
        return True
    try:
        real = os.path.realpath(token)
    except (OSError, ValueError):
        return False
    return _inside_driver_bundle(real) or real == str(binary_path())


def _words(args: list[str]) -> list[str]:
    out: list[str] = []
    for a in args or []:
        out.append(a)
        try:
            out.extend(shlex.split(a))
        except ValueError:
            out.extend(a.split())
    return out


def is_driver_config(cfg) -> bool:
    """Is this MCP server config Cua Driver, however it is spelled? A stdio config whose command —
    or a word of its arguments (`sh -c "cua-driver mcp"` is the same act) — has the basename
    `cua-driver`, sits in (or resolves into) a CuaDriver.app bundle, or is `binary_path()`."""
    if getattr(cfg, "transport", None) != "stdio":
        return False
    command = getattr(cfg, "command", None) or ""
    if command and (command == str(binary_path()) or _names_the_driver(command)):
        return True
    return any(_names_the_driver(w) for w in _words(list(getattr(cfg, "args", None) or [])))


def touches_the_desktop(argv: list[str]) -> bool:
    """For the test suite's Popen guard: would this command reach the desktop? The driver itself,
    `open` (it launches any app), or `osascript` (it drives any app)."""
    if not argv:
        return False
    head = os.path.basename(argv[0]).casefold()
    if head in ("open", "osascript"):
        return True
    return _names_the_driver(argv[0])



# ---- what the installed app says about itself ----------------------------------------------------

def _info_plist() -> dict:
    import plistlib
    try:
        with open(app_path() / "Contents" / "Info.plist", "rb") as f:
            data = plistlib.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, Exception):            # noqa: BLE001 — unreadable reads as nothing
        return {}


def bundle_id() -> str | None:
    """CuaDriver.app's own bundle id, read from its Info.plist (refused as a target app)."""
    v = _info_plist().get("CFBundleIdentifier")
    return v if isinstance(v, str) and v else None


def app_version() -> str | None:
    v = _info_plist().get("CFBundleShortVersionString")
    return v if isinstance(v, str) and v else None


# ---- running the driver's own commands -----------------------------------------------------------

async def run_to_end(argv: list[str], *, timeout: float | None = None) -> tuple[int, str]:
    """Run a command to completion in its own process group, reaped after; (returncode, the last
    ~2 KB of its output). A timeout kills the group and answers (124, "... timed out")."""
    import asyncio

    from glyph.procgroup import group_pgid, reap_group
    fence()
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL, start_new_session=True)
    pgid = group_pgid(proc)
    try:
        if timeout is None:
            out, _ = await proc.communicate()
        else:
            async with asyncio.timeout(timeout):
                out, _ = await proc.communicate()
    except TimeoutError:
        reap_group(pgid)
        return 124, f"{os.path.basename(argv[0])} timed out after {timeout:g} s"
    finally:
        reap_group(pgid)
    return proc.returncode or 0, (out or b"").decode("utf-8", "replace")[-2000:]


async def _bounded(run, argv: list[str], seconds: float) -> tuple[int, str]:
    import asyncio
    try:
        async with asyncio.timeout(seconds):
            return await run(argv)
    except TimeoutError:
        return 124, f"{argv[1] if len(argv) > 1 else argv[0]} timed out"


def _says_running(rc: int, out: str) -> bool:
    text = (out or "").casefold()
    return rc == 0 and "running" in text and "not running" not in text


async def ensure_daemon(run=None, open_app=None, *, wait_s: float = 10, poll: float = 0.5) -> None:
    """CuaDriver.app's daemon must run for `cua-driver mcp` on macOS (its docs). Start it only when
    an attended run first needs it (decision D11) — never at boot, never from Settings — the way
    Cua's own tutorial does, in the background (`open -n -g`), then wait on `cua-driver status`."""
    import asyncio
    fence()
    run = run or run_to_end
    b = str(binary_path())
    rc, out = await _bounded(run, [b, "status"], 10)
    if _says_running(rc, out):
        return
    fence()
    rc, out = await _bounded(open_app or run,
                             ["/usr/bin/open", "-n", "-g", "-a", str(app_path()), "--args", "serve"], 20)
    if rc:
        raise RuntimeError(f"Cua Driver did not start: {out.strip()[:300]}")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    while loop.time() < deadline:
        rc, out = await _bounded(run, [b, "status"], 10)
        if _says_running(rc, out):
            return
        await asyncio.sleep(poll)
    raise RuntimeError("Cua Driver did not start")


def real_manager():
    """The dedicated `McpManager` holding only Cua Driver (decision D1): `cua-driver mcp` over
    stdio, never `--direct` (that attributes the macOS permissions to the spawning process — Glyph —
    instead of CuaDriver.app)."""
    from glyph import config
    from glyph.mcp.config import McpServerConfig
    from glyph.mcp.manager import McpManager
    fence()
    cfg = McpServerConfig(name="cua-driver", transport="stdio", command=str(binary_path()),
                          args=["mcp"], trusted=False, call_timeout=config.COMPUTER_CALL_TIMEOUT,
                          connect_timeout=config.COMPUTER_CONNECT_TIMEOUT)
    return McpManager([cfg], connect_timeout=config.COMPUTER_CONNECT_TIMEOUT,
                      call_timeout=config.COMPUTER_CALL_TIMEOUT)


async def permissions(run=None) -> dict:
    """{accessibility, screen_recording, source} from `cua-driver permissions status --json` (read-only
    per Cua's docs), bounded to 10 s. An answer Glyph cannot read is None ("unknown") for each —
    never granted."""
    import json

    from glyph.plugins.computer.client import parse_perms
    fence()
    rc, out = await _bounded(run or run_to_end, [str(binary_path()), "permissions", "status", "--json"], 10)
    data = None
    if rc == 0:
        try:
            data = json.loads(out)
        except ValueError:
            start = out.find("{")
            if start >= 0:
                try:
                    data = json.JSONDecoder().raw_decode(out[start:])[0]
                except ValueError:
                    data = None
    p = parse_perms(data)
    out_d = {"accessibility": p.accessibility, "screen_recording": p.screen_recording,
             "source": p.source or "cua-driver permissions status"}
    if rc:
        out_d["error"] = out.strip()[:300]
    return out_d


async def request_permissions(run=None) -> dict:
    """`cua-driver permissions grant`: opens CuaDriver through LaunchServices so macOS's prompts name
    the app. Reached only from the person's button in Settings."""
    fence()
    rc, out = await _bounded(run or run_to_end, [str(binary_path()), "permissions", "grant"], 60)
    return {"ok": rc == 0, **({} if rc == 0 else {"error": out.strip()[:300]})}
