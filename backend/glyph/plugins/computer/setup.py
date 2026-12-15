"""Install Cua Driver — only when a person presses "Install Cua Driver" in Settings.

Nothing here runs on its own: not at startup, not from a run, not from the tool. `start()` is
reached from exactly one place, POST /api/computer/install, carrying the checksum the person was
shown in the dialog (one job, status read from the disk every time).

Decision D10 — fetch the release artifact, never run Cua's `install.sh`: that script sends an
install telemetry event and edits shell rc files for PATH, and verifies no checksum. Instead:

1. refuse when /Applications/CuaDriver.app exists (Glyph never replaces what it did not install);
2. re-read the release; its checksum must be the one the person approved;
3. checksums.txt must agree with the release API's digest, when both exist;
4. download the pinned artifact (`CUA_DRIVER_VERSION`) under ~/.glyph/computer/downloads;
5. its SHA-256 must equal the approved one;
6. LIST the archive with Python's tarfile and refuse an absolute path, a `..`, a member that is
   not a file, folder or symlink, a symlink leaving the archive, or anything named `perception`
   (the AGPL extension is never installed); it must hold CuaDriver.app/Contents/MacOS/cua-driver;
7. extract with the system /usr/bin/tar (bsdtar keeps the macOS metadata Python's tarfile drops);
8. `codesign --verify --deep --strict`, as Cua's own installer does;
9. `ditto` the app into /Applications/CuaDriver.app — where Cua's docs tell the person to grant
   permissions;
10. record what Glyph installed in ~/.glyph/computer/install.json; remove the staging folder and
    the download.

No symlink, no PATH change, no LaunchAgent, no Cua script, no telemetry.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import posixpath
import re
import shutil
import tarfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Optional

from glyph import config
from glyph.plugins.computer import driver

NO_CHECKSUM = "Cua publishes no checksum for this file — Glyph will not install it"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def computer_home() -> Path:
    return Path(config.GLYPH_HOME) / "computer"


def install_record() -> Path:
    return computer_home() / "install.json"


def read_install_record() -> dict:
    try:
        data = json.loads(install_record().read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# ---- the network (real; fenced, so a test can never reach it) ----------------------------------

async def fetch_json(url: str) -> dict:
    import httpx
    driver.fence()
    async with httpx.AsyncClient(timeout=30, follow_redirects=True,
                                 headers={"Accept": "application/vnd.github+json"}) as c:
        r = await c.get(url)
        r.raise_for_status()
        return r.json()


async def fetch_text(url: str) -> str:
    import httpx
    driver.fence()
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
        r = await c.get(url)
        r.raise_for_status()
        return r.text


async def http_download(url: str, dest: Path, progress: Callable[[int, Optional[int]], None], *,
                        stall_seconds: float = 60) -> None:
    """Stream `url` to `dest`. A read that brings nothing for `stall_seconds` ends the download."""
    import httpx
    driver.fence()
    dest.parent.mkdir(parents=True, exist_ok=True)
    timeout = httpx.Timeout(30, read=stall_seconds)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
        async with c.stream("GET", url) as r:
            r.raise_for_status()
            total = int(r.headers.get("content-length") or 0) or None
            done = 0
            with open(dest, "wb") as f:
                async for chunk in r.aiter_bytes(1 << 16):
                    f.write(chunk)
                    done += len(chunk)
                    progress(done, total)


# ---- the archive --------------------------------------------------------------------------------

BINARY_IN_APP = "CuaDriver.app/Contents/MacOS/cua-driver"


def inspect_members(archive: Path) -> str:
    """List the archive (never extract it here) and return the folder, inside the archive, that
    holds CuaDriver.app ("" at the top). Raises ValueError with the reason for anything refused."""
    app_root: Optional[str] = None
    with tarfile.open(archive, "r:gz") as tf:
        for m in tf.getmembers():
            name = m.name
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise ValueError(f"the archive holds an absolute path: {name}")
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if ".." in parts:
                raise ValueError(f"the archive holds a path with '..': {name}")
            if "perception" in name.casefold():
                raise ValueError(f"the archive holds the perception extension ({name}), which Glyph "
                                 "never installs")
            if not (m.isreg() or m.isdir() or m.issym()):
                raise ValueError(f"the archive holds a member of a kind Glyph does not install: {name}")
            if m.issym():
                target = m.linkname
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname("/".join(parts)), target))
                if target.startswith("/") or resolved == ".." or resolved.startswith("../"):
                    raise ValueError(f"the archive holds a link pointing outside it: {name} -> {target}")
            clean = "/".join(parts)
            if m.isreg() and clean.endswith(BINARY_IN_APP):
                prefix = clean[: -len(BINARY_IN_APP)].rstrip("/")
                if prefix.count("/") == 0:            # at the top, or one folder down
                    app_root = prefix
    if app_root is None:
        raise ValueError(f"the archive does not hold {BINARY_IN_APP}")
    return app_root


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _checksum_line(text: str, asset: str) -> Optional[str]:
    for line in (text or "").splitlines():
        bits = line.strip().split()
        if len(bits) >= 2 and bits[-1].lstrip("*") == asset and _HEX64.match(bits[0].casefold()):
            return bits[0].casefold()
    return None


def _digest_hex(asset: dict) -> Optional[str]:
    d = str(asset.get("digest") or "")
    if d.casefold().startswith("sha256:"):
        hexd = d.split(":", 1)[1].strip().casefold()
        return hexd if _HEX64.match(hexd) else None
    return None


@dataclass
class InstallJob:
    phase: str = "idle"       # checking | plan | checksums | downloading | verifying | inspecting |
    error: Optional[str] = None   # extracting | signature | installing | done | failed
    bytes_done: int = 0
    bytes_total: int = 0


class DriverSetup:
    def __init__(self, *, fetch_json: Callable[[str], Awaitable[dict]] = fetch_json,
                 fetch_text: Callable[[str], Awaitable[str]] = fetch_text,
                 download=None, run: Optional[Callable[[list[str]], Awaitable[tuple[int, str]]]] = None
                 ) -> None:
        self._fetch_json = fetch_json
        self._fetch_text = fetch_text
        self._download = download or http_download
        self._run = run or driver.run_to_end
        self.job = InstallJob()
        self._task: Optional[asyncio.Task] = None

    # ---- what the person sees ----
    def _running(self) -> bool:
        return self._task is not None and not self._task.done()

    def status(self) -> dict:
        installed = None
        if not driver.platform_ok():
            state = "unsupported"
        elif self._running():
            state = "installing"
        elif driver.installed():
            state = "installed"
            rec = read_install_record()
            by_glyph = bool(rec.get("by_glyph")) and rec.get("path") == str(driver.app_path())
            installed = {"path": str(driver.app_path()),
                         "version": (rec.get("version") if by_glyph else None) or driver.app_version(),
                         "by_glyph": by_glyph}
        elif self.job.phase == "failed":
            state = "failed"
        else:
            state = "not_installed"
        return {"state": state, "phase": self.job.phase, "bytes_done": self.job.bytes_done,
                "bytes_total": self.job.bytes_total, "error": self.job.error, "installed": installed}

    async def plan(self) -> dict:
        """What Install will fetch, for the dialog: source, size and the checksum Cua publishes."""
        v = config.CUA_DRIVER_VERSION
        asset_name = config.CUA_ASSET.format(version=v)
        try:
            rel = await self._fetch_json(config.CUA_RELEASE_API.format(version=v))
        except driver.RealDriverForbidden:
            raise
        except Exception as exc:                        # noqa: BLE001 — said in words, not raised
            return {"ok": False, "error": f"could not read Cua's release {v}: {exc}"}
        assets = [a for a in (rel or {}).get("assets") or [] if isinstance(a, dict)]
        asset = next((a for a in assets if a.get("name") == asset_name), None)
        if asset is None or not asset.get("browser_download_url"):
            return {"ok": False, "error": f"Cua's release {v} has no {asset_name}"}
        ck = next((a for a in assets if a.get("name") == "checksums.txt"), None)
        ck_url = (ck or {}).get("browser_download_url") or None
        sha = _digest_hex(asset)
        if sha is None and ck_url:
            try:
                sha = _checksum_line(await self._fetch_text(ck_url), asset_name)
            except driver.RealDriverForbidden:
                raise
            except Exception:                            # noqa: BLE001
                sha = None
        if sha is None:
            return {"ok": False, "error": NO_CHECKSUM}
        return {"ok": True, "version": v, "asset": asset_name, "url": asset["browser_download_url"],
                "size": int(asset.get("size") or 0), "sha256": sha, "checksums_url": ck_url,
                "install_to": str(driver.app_path())}

    # ---- the one button ----
    async def start(self, expected_sha256: str) -> dict:
        if self._running():
            return self.status()           # one job at a time: pressing again returns the running one
        self.job = InstallJob(phase="checking")
        self._task = asyncio.create_task(self._work((expected_sha256 or "").strip().casefold()))
        return self.status()

    async def wait(self) -> None:
        if self._task is not None:
            await self._task

    def _fail(self, message: str) -> None:
        self.job.phase, self.job.error = "failed", message

    async def _work(self, expected: str) -> None:
        home = computer_home()
        staging: Optional[Path] = None
        part: Optional[Path] = None
        try:
            # 1. never replace an app Glyph did not install
            if driver.app_path().exists():
                return self._fail("CuaDriver.app is already installed — Glyph uses it and does not "
                                  "replace it")
            if not driver.platform_ok():
                return self._fail("Computer use needs macOS 14 or later")
            # 2. the release must still be the one the person approved
            self.job.phase = "plan"
            plan = await self.plan()
            if not plan.get("ok"):
                return self._fail(plan.get("error") or "could not read the release")
            if plan["sha256"] != expected:
                return self._fail("the release changed since you approved it — look at the new "
                                  "details and press Install again")
            # 3. checksums.txt and the API digest must agree when both exist
            self.job.phase = "checksums"
            if plan.get("checksums_url"):
                listed = _checksum_line(await self._fetch_text(plan["checksums_url"]), plan["asset"])
                if listed is not None and listed != plan["sha256"]:
                    return self._fail("Cua's checksums.txt and the release's digest disagree — Glyph "
                                      "will not install it")
            # 4. download
            self.job.phase = "downloading"
            self.job.bytes_total = int(plan.get("size") or 0)
            part = home / "downloads" / f"{plan['asset']}.part"
            part.parent.mkdir(parents=True, exist_ok=True)
            part.unlink(missing_ok=True)

            def progress(done: int, total: Optional[int]) -> None:
                self.job.bytes_done = int(done)
                if total:
                    self.job.bytes_total = int(total)
            await self._download(plan["url"], part, progress)
            if plan.get("size") and part.stat().st_size != int(plan["size"]):
                return self._fail(f"the download is {part.stat().st_size} bytes, Cua says "
                                  f"{plan['size']} — it did not finish")
            # 5. its SHA-256 must be the approved one
            self.job.phase = "verifying"
            got = sha256_of(part)
            if got != expected:
                return self._fail(f"the download's SHA-256 ({got[:12]}…) does not match the one Cua "
                                  f"publishes ({expected[:12]}…) — nothing was installed")
            # 6. list before extracting
            self.job.phase = "inspecting"
            try:
                inner = inspect_members(part)
            except (ValueError, tarfile.TarError) as exc:
                return self._fail(f"Glyph refused the archive: {exc}")
            # 7. extract with the system tar
            self.job.phase = "extracting"
            staging = home / f"staging-{uuid.uuid4().hex[:8]}"
            staging.mkdir(parents=True)
            rc, out = await self._run(["/usr/bin/tar", "-xzf", str(part), "-C", str(staging)])
            if rc:
                return self._fail(f"extracting the archive failed: {out.strip()[:300]}")
            app = staging / inner / "CuaDriver.app" if inner else staging / "CuaDriver.app"
            if not (app / "Contents" / "MacOS" / "cua-driver").is_file():
                return self._fail("the extracted archive has no CuaDriver.app/Contents/MacOS/cua-driver")
            # 8. the code signature
            self.job.phase = "signature"
            rc, out = await self._run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)])
            if rc:
                return self._fail(f"the app's code signature did not verify: {out.strip()[:300]}")
            # 9. install — never over an app that appeared meanwhile
            self.job.phase = "installing"
            driver.fence()
            if driver.app_path().exists():
                return self._fail("CuaDriver.app is already installed — Glyph uses it and does not "
                                  "replace it")
            rc, out = await self._run(["/usr/bin/ditto", str(app), str(driver.app_path())])
            if rc:
                return self._fail(f"copying CuaDriver.app into {driver.APPLICATIONS} failed: "
                                  f"{out.strip()[:300]}")
            # 10. record what Glyph installed
            home.mkdir(parents=True, exist_ok=True)
            install_record().write_text(json.dumps({
                "version": plan["version"], "sha256": expected, "path": str(driver.app_path()),
                "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "by_glyph": True}, indent=2))
            self.job.phase = "done"
            self.job.error = None
        except driver.RealDriverForbidden as exc:
            self._fail(str(exc))
        except Exception as exc:                        # noqa: BLE001 — every failure said in words
            self._fail(f"{type(exc).__name__}: {exc}")
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
            if part is not None:
                with contextlib.suppress(OSError):
                    part.unlink()
            with contextlib.suppress(OSError):
                (home / "downloads").rmdir()
