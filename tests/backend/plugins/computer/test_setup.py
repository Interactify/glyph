"""Install Cua Driver: fetch the pinned release artifact, verify its SHA-256 twice, list the archive
before extracting it, verify the code signature, and install CuaDriver.app — only into a temp
/Applications here. Nothing is downloaded: the "release" is JSON in this file and the "download"
copies a small .tar.gz built in tmp_path. `tar` and `ditto` run for real; `codesign` is faked."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import shutil
import tarfile
from pathlib import Path

import pytest

from glyph import config
from glyph.plugins.computer import driver, setup as setup_mod
from glyph.plugins.computer.setup import DriverSetup

V = config.CUA_DRIVER_VERSION
ASSET = config.CUA_ASSET.format(version=V)
URL = f"https://github.com/trycua/cua/releases/download/cua-driver-rs-v{V}/{ASSET}"
CK_URL = f"https://github.com/trycua/cua/releases/download/cua-driver-rs-v{V}/checksums.txt"


@pytest.fixture
def lifted(monkeypatch, tmp_path):
    """The fence lifted for the temp /Applications only."""
    apps = tmp_path / "Applications"
    assert str(driver.APPLICATIONS).startswith(str(tmp_path))
    monkeypatch.setattr(driver, "APPLICATIONS", apps)
    monkeypatch.setattr(driver, "ALLOW_REAL_DRIVER", True)
    monkeypatch.setattr(driver, "platform_ok", lambda: True)
    return apps


def _add(tf: tarfile.TarFile, name: str, data: bytes = b"", *, mode=0o644, kind=tarfile.REGTYPE,
         link: str = "") -> None:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.mode = mode
    if kind == tarfile.REGTYPE:
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    else:
        info.linkname = link
        tf.addfile(info)


def build_archive(path: Path, *, extra=None, prefix: str = "") -> bytes:
    with tarfile.open(path, "w:gz") as tf:
        _add(tf, f"{prefix}CuaDriver.app", kind=tarfile.DIRTYPE, mode=0o755)
        _add(tf, f"{prefix}CuaDriver.app/Contents", kind=tarfile.DIRTYPE, mode=0o755)
        _add(tf, f"{prefix}CuaDriver.app/Contents/MacOS", kind=tarfile.DIRTYPE, mode=0o755)
        _add(tf, f"{prefix}CuaDriver.app/Contents/MacOS/cua-driver", b"#!/bin/sh\necho stub\n", mode=0o755)
        _add(tf, f"{prefix}CuaDriver.app/Contents/Info.plist",
             b'<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleIdentifier</key>'
             b'<string>com.trycua.CuaDriver</string><key>CFBundleShortVersionString</key>'
             b'<string>0.29.1</string></dict></plist>')
        _add(tf, f"{prefix}CuaDriver.app/Contents/Frameworks", kind=tarfile.DIRTYPE, mode=0o755)
        _add(tf, f"{prefix}CuaDriver.app/Contents/Frameworks/Current", kind=tarfile.SYMTYPE, link="../MacOS")
        _add(tf, "cua-driver", b"#!/bin/sh\n", mode=0o755)
        for fn in extra or ():
            fn(tf)
    return path.read_bytes()


class World:
    """The release API, checksums.txt and the download, all local."""

    def __init__(self, tmp: Path, archive: bytes, *, digest: str | None = "auto",
                 checksums: str | None = "auto", assets=None):
        self.archive = archive
        self.sha = hashlib.sha256(archive).hexdigest()
        self.digest = f"sha256:{self.sha}" if digest == "auto" else digest
        self.checksums = f"{self.sha}  {ASSET}\n0000  other.tar.gz\n" if checksums == "auto" else checksums
        self.fetched: list[str] = []
        self.downloads = 0
        self.serve: bytes | None = None
        self.assets = assets

    def release(self) -> dict:
        assets = [{"name": ASSET, "size": len(self.archive), "browser_download_url": URL}]
        if self.digest is not None:
            assets[0]["digest"] = self.digest
        if self.checksums is not None:
            assets.append({"name": "checksums.txt", "size": len(self.checksums),
                           "browser_download_url": CK_URL})
        return {"tag_name": f"cua-driver-rs-v{V}", "assets": self.assets or assets}

    async def fetch_json(self, url: str) -> dict:
        self.fetched.append(url)
        assert url == config.CUA_RELEASE_API.format(version=V)
        return self.release()

    async def fetch_text(self, url: str) -> str:
        self.fetched.append(url)
        assert url == CK_URL and self.checksums is not None
        return self.checksums

    async def download(self, url: str, dest: Path, progress) -> None:
        assert url == URL
        self.downloads += 1
        data = self.serve if self.serve is not None else self.archive
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as f:
            for i in range(0, len(data), 1024):
                f.write(data[i:i + 1024])
                progress(min(i + 1024, len(data)), len(data))


class Runner:
    """Real tar and ditto; codesign is faked (rc chosen by the test)."""

    def __init__(self, codesign_rc: int = 0):
        self.codesign_rc = codesign_rc
        self.calls: list[list[str]] = []

    async def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[0] == "/usr/bin/codesign":
            assert argv[1:4] == ["--verify", "--deep", "--strict"]
            return self.codesign_rc, "" if self.codesign_rc == 0 else "invalid signature"
        assert argv[0] in ("/usr/bin/tar", "/usr/bin/ditto"), argv
        if argv[0] == "/usr/bin/ditto":
            assert str(driver.APPLICATIONS) in argv[-1]
        return await driver.run_to_end(argv)


def _setup(world: World, runner: Runner | None = None) -> DriverSetup:
    return DriverSetup(fetch_json=world.fetch_json, fetch_text=world.fetch_text,
                       download=world.download, run=runner or Runner())


async def _run(s: DriverSetup, sha: str) -> dict:
    await s.start(sha)
    async with asyncio.timeout(30):
        await s.wait()
    return s.status()


def _left_behind() -> list[str]:
    root = Path(config.GLYPH_HOME) / "computer"
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")
                  if p.is_file() and p.name != "install.json") if root.exists() else []


async def test_plan_names_source_size_and_checksum(lifted, tmp_path):
    w = World(tmp_path, build_archive(tmp_path / "a.tgz"))
    plan = await _setup(w).plan()
    assert plan == {"ok": True, "version": V, "asset": ASSET, "url": URL, "size": len(w.archive),
                    "sha256": w.sha, "checksums_url": CK_URL, "install_to": str(driver.app_path())}
    assert w.downloads == 0


async def test_the_happy_path_installs_into_the_temp_applications(lifted, tmp_path):
    w = World(tmp_path, build_archive(tmp_path / "a.tgz"))
    runner = Runner()
    s = _setup(w, runner)
    assert s.status()["state"] == "not_installed"
    st = await _run(s, w.sha)
    assert st["state"] == "installed", st
    assert st["installed"] == {"path": str(driver.app_path()), "version": V, "by_glyph": True}
    assert driver.installed()
    assert os.access(driver.binary_path(), os.X_OK)
    rec = json.loads((Path(config.GLYPH_HOME) / "computer" / "install.json").read_text())
    assert rec["version"] == V and rec["sha256"] == w.sha and rec["by_glyph"] is True
    assert rec["path"] == str(driver.app_path()) and rec["installed_at"]
    assert _left_behind() == []                         # staging and download removed
    assert [c[0] for c in runner.calls] == ["/usr/bin/tar", "/usr/bin/codesign", "/usr/bin/ditto"]
    assert st["bytes_done"] == st["bytes_total"] == len(w.archive)


async def test_a_nested_top_folder_is_found(lifted, tmp_path):
    w = World(tmp_path, build_archive(tmp_path / "a.tgz", prefix="cua-driver-rs/"))
    st = await _run(_setup(w), w.sha)
    assert st["state"] == "installed", st


async def test_bytes_that_do_not_match_the_checksum_install_nothing(lifted, tmp_path):
    w = World(tmp_path, build_archive(tmp_path / "a.tgz"))
    w.serve = w.archive[:-10] + b"0123456789"
    st = await _run(_setup(w), w.sha)
    assert st["state"] == "failed" and "SHA-256" in st["error"]
    assert not driver.app_path().exists()
    assert _left_behind() == []


async def test_checksums_txt_disagreeing_with_the_digest_fails_before_download(lifted, tmp_path):
    w = World(tmp_path, build_archive(tmp_path / "a.tgz"), checksums=f"{'ab' * 32}  {ASSET}\n")
    st = await _run(_setup(w), w.sha)
    assert st["state"] == "failed" and "disagree" in st["error"]
    assert w.downloads == 0


async def test_the_plan_changed_between_the_dialog_and_the_press(lifted, tmp_path):
    w = World(tmp_path, build_archive(tmp_path / "a.tgz"))
    st = await _run(_setup(w), "cd" * 32)
    assert st["state"] == "failed" and "changed since you approved it" in st["error"]
    assert w.downloads == 0


def _evil(name, **kw):
    return lambda tf: _add(tf, name, b"x", **kw)


@pytest.mark.parametrize("extra, why", [
    (_evil("../evil"), ".."),
    (_evil("CuaDriver.app/../../evil"), ".."),
    (_evil("/etc/evil"), "absolute"),
    (_evil("CuaDriver.app/Contents/Resources/perception/model.onnx"), "perception"),
    (_evil("CuaDriver.app/Contents/Resources/link", kind=tarfile.SYMTYPE, link="../../../../etc"), "outside"),
    (_evil("CuaDriver.app/Contents/Resources/abs", kind=tarfile.SYMTYPE, link="/etc/passwd"), "outside"),
    (_evil("CuaDriver.app/Contents/Resources/hard", kind=tarfile.LNKTYPE, link="cua-driver"), "kind"),
    (_evil("CuaDriver.app/Contents/Resources/fifo", kind=tarfile.FIFOTYPE), "kind"),
])
async def test_a_bad_member_is_refused_before_extraction(lifted, tmp_path, extra, why):
    w = World(tmp_path, build_archive(tmp_path / "a.tgz", extra=[extra]))
    runner = Runner()
    st = await _run(_setup(w, runner), w.sha)
    assert st["state"] == "failed" and why in st["error"], st
    assert runner.calls == []                            # never extracted
    assert not driver.app_path().exists()
    assert not (tmp_path / "evil").exists()


async def test_an_archive_without_the_binary_is_refused(lifted, tmp_path):
    p = tmp_path / "a.tgz"
    with tarfile.open(p, "w:gz") as tf:
        _add(tf, "README", b"hi")
    w = World(tmp_path, p.read_bytes())
    st = await _run(_setup(w), w.sha)
    assert st["state"] == "failed" and "CuaDriver.app/Contents/MacOS/cua-driver" in st["error"]


async def test_a_bad_signature_is_refused_and_staging_removed(lifted, tmp_path):
    w = World(tmp_path, build_archive(tmp_path / "a.tgz"))
    st = await _run(_setup(w, Runner(codesign_rc=1)), w.sha)
    assert st["state"] == "failed" and "signature" in st["error"]
    assert not driver.app_path().exists()
    assert _left_behind() == []
    assert not any(p.name.startswith("staging") for p in (Path(config.GLYPH_HOME) / "computer").iterdir())


async def test_an_existing_app_is_never_replaced(lifted, tmp_path):
    w = World(tmp_path, build_archive(tmp_path / "a.tgz"))
    mine = driver.app_path() / "Contents" / "MacOS"
    mine.mkdir(parents=True)
    (mine / "cua-driver").write_bytes(b"the person's own")
    runner = Runner()
    st = await _run(_setup(w, runner), w.sha)
    assert st["error"] and "already installed" in st["error"]
    assert (mine / "cua-driver").read_bytes() == b"the person's own"
    assert w.downloads == 0 and runner.calls == []


async def test_a_second_start_returns_the_running_job(lifted, tmp_path):
    w = World(tmp_path, build_archive(tmp_path / "a.tgz"))
    gate = asyncio.Event()
    real = w.download

    async def slow(url, dest, progress):
        await gate.wait()
        await real(url, dest, progress)
    w.download = slow
    s = _setup(w)
    first = await s.start(w.sha)
    task = s._task
    second = await s.start(w.sha)
    assert s._task is task
    assert first["state"] == second["state"] == "installing"
    gate.set()
    async with asyncio.timeout(30):
        await s.wait()
    assert s.status()["state"] == "installed"


async def test_a_release_with_no_checksum_anywhere_is_refused(lifted, tmp_path):
    w = World(tmp_path, build_archive(tmp_path / "a.tgz"), digest=None, checksums=None)
    plan = await _setup(w).plan()
    assert plan == {"ok": False,
                    "error": "Cua publishes no checksum for this file — Glyph will not install it"}


async def test_checksums_txt_alone_is_enough(lifted, tmp_path):
    w = World(tmp_path, build_archive(tmp_path / "a.tgz"), digest=None)
    plan = await _setup(w).plan()
    assert plan["ok"] and plan["sha256"] == w.sha


async def test_a_release_missing_the_asset_is_refused(lifted, tmp_path):
    w = World(tmp_path, build_archive(tmp_path / "a.tgz"), assets=[{"name": "other.zip"}])
    plan = await _setup(w).plan()
    assert plan["ok"] is False and ASSET in plan["error"]


def test_unsupported_below_macos_14(monkeypatch):
    monkeypatch.setattr(driver, "platform_ok", lambda: False)
    assert DriverSetup().status()["state"] == "unsupported"


async def test_under_the_net_the_real_network_and_install_are_fenced(tmp_path):
    with pytest.raises(driver.RealDriverForbidden):
        await setup_mod.fetch_json("https://example.invalid")
    with pytest.raises(driver.RealDriverForbidden):
        await setup_mod.fetch_text("https://example.invalid")
    with pytest.raises(driver.RealDriverForbidden):
        await setup_mod.http_download("https://example.invalid", tmp_path / "x", lambda d, t: None)


def test_found_on_this_mac_when_glyph_did_not_install_it(lifted):
    contents = driver.app_path() / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    b = contents / "MacOS" / "cua-driver"
    b.write_text("#!/bin/sh\n")
    b.chmod(0o755)
    import plistlib
    (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": "0.30.0"}))
    st = DriverSetup().status()
    assert st["state"] == "installed"
    assert st["installed"] == {"path": str(driver.app_path()), "version": "0.30.0", "by_glyph": False}


async def test_an_app_that_appears_during_the_install_is_never_replaced(lifted, tmp_path):
    """The recheck right before `ditto`: CuaDriver.app installed by someone else while Glyph was
    downloading and verifying is left exactly as it is."""
    w = World(tmp_path, build_archive(tmp_path / "a.tgz"))

    class Appears(Runner):
        async def __call__(self, argv):
            if argv[0] == "/usr/bin/codesign":
                mine = driver.app_path() / "Contents" / "MacOS"
                mine.mkdir(parents=True)
                (mine / "cua-driver").write_bytes(b"the person's own")
            return await super().__call__(argv)

    runner = Appears()
    st = await _run(_setup(w, runner), w.sha)
    assert st["state"] in ("failed", "installed")
    assert st["error"] and "already installed" in st["error"]
    assert (driver.app_path() / "Contents" / "MacOS" / "cua-driver").read_bytes() == b"the person's own"
    assert not (driver.app_path() / "Contents" / "Info.plist").exists()
    assert "/usr/bin/ditto" not in [c[0] for c in runner.calls]
    assert not (Path(config.GLYPH_HOME) / "computer" / "install.json").exists()
