"""Create an image and write it into the project — the one tool a run uses to make pictures.

The image comes from the model server that lists a `kind: "image"` model (glyph/media/discovery),
the way video does: the tool speaks the OpenAI images API to it through `client`, and holds the
server's media gate while it renders, so a chat model the router must swap out (GLM) waits in Glyph's
own queue instead of hanging behind the render. Every path it writes is judged by the registry's own
FilesTool (`refuse_write`), so a PNG is confined by exactly the rules a text file is.
Spec: docs/superpowers/specs/2026-10-10-images-from-the-server-design.md
"""
from __future__ import annotations

import asyncio
import base64
import io
import os
import stat
import tempfile
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Awaitable, Callable, Literal, Optional

from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field

from glyph import config
from glyph.agent import offclock as _offclock
from glyph.agent import progress
from glyph.documents.attachments import REF_PREFIX
from glyph.media import discovery, gate
from glyph.media.attachments import attachment_path
from glyph.plugins.images import client
from glyph.tools.base import Tool

#: Qwen-Image 2.1's recommended sizes at its native 2K (spec §1.3). The tool keeps the RATIO and
#: scales the long edge to `config.IMAGE_LONG_EDGE`, rounded to 16 (the VAE compresses 16x).
ASPECTS: dict[str, tuple[int, int]] = {
    "1:1": (2048, 2048), "4:3": (2400, 1792), "3:4": (1792, 2400), "3:2": (2528, 1696),
    "2:3": (1696, 2528), "16:9": (2752, 1536), "9:16": (1536, 2752),
}
PREVIEW_EDGE = 512
MAX_SOURCES = 4                 # the router's own limit for an edit (vengine imagegen.py)
STOP_POLL_S = 0.25
DRAIN_WAIT_S = 5.0              # shutdown waits this long for a stopped call's release, then cancels
REPORT_S = 3.0

#: Modes Pillow's PNG encoder can hold. Anything else (CMYK, YCbCr, ...) is converted BEFORE a save
#: is ever attempted, so a save never raises mid-encode over a mode the format simply cannot carry —
#: `img.save(existing_path, ...)` opens that path truncating first, so an encode failure there would
#: otherwise destroy whatever the target already held.
ALLOWED_PNG_MODES = {"1", "L", "LA", "I", "I;16", "P", "RGB", "RGBA"}

#: `tempfile.mkstemp` always makes its file 0600, regardless of umask — a plain `0o644` for a NEW
#: file is a portable, good-enough stand-in for "what a normal write would produce" (reading the
#: process umask isn't worth the race: `os.umask()` is process-wide and has no read-only form). An
#: EXISTING target keeps its own mode instead, read with `target.stat()` before the temp file
#: replaces it.
NEW_FILE_MODE = 0o644


def _scaled(w: int, h: int, long_edge: int) -> tuple[int, int]:
    scale = long_edge / max(w, h)
    return max(16, round(w * scale / 16) * 16), max(16, round(h * scale / 16) * 16)


def size_for(aspect: str, long_edge: int) -> tuple[int, int]:
    return _scaled(*ASPECTS[aspect], long_edge)


def _png_safe(img: Image.Image) -> Image.Image:
    """`img`, converted to a mode PNG can hold if it isn't one already."""
    if img.mode in ALLOWED_PNG_MODES:
        return img
    return img.convert("RGBA" if "A" in img.getbands() else "RGB")


def _has_transparency(img: Image.Image) -> bool:
    """True only when `img` actually carries transparency — an alpha channel with at least one
    non-opaque pixel, or a palette image with a tRNS chunk — never just a mode that COULD (an
    opaque RGBA is not transparent, and a mode without alpha at all never is)."""
    if img.mode in ("RGBA", "LA"):
        return img.getchannel("A").getextrema()[0] < 255
    return img.mode == "P" and "transparency" in img.info


def preview_b64(png: bytes) -> str:
    img = Image.open(io.BytesIO(png))
    img.thumbnail((PREVIEW_EDGE, PREVIEW_EDGE))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class ImageArgs(BaseModel):
    action: Literal["generate", "edit"] = Field(description=(
        "generate: make an image from the prompt. edit: start from 1-4 images — change one, or "
        "combine several."))
    prompt: str = Field(description=(
        "What the image should show. For a game asset, describe it as it should look in the game."))
    path: str = Field(description=(
        "Where to save it, relative to the project, ending in .png — e.g. assets/textures/moss.png. "
        "An existing file is replaced."))
    images: list[str] = Field(default_factory=list, description=(
        "edit only: the 1-4 images to start from — project paths, or attachment:<name> for an "
        "image the person attached to this conversation."))
    aspect: Optional[str] = Field(default=None, description=(
        "1:1, 4:3, 3:4, 3:2, 2:3, 16:9 or 9:16. generate defaults to 1:1; edit follows the first image."))
    transparent: bool = Field(default=False, description=(
        "Ask for a transparent background (a sprite, an icon, a decal) — honoured only if the "
        "image model supports it; the result says whether the image has one."))
    seed: Optional[int] = Field(default=None, description="Only to reproduce an earlier image exactly.")


class _Stopped(Exception):
    """The run was stopped while the tool waited."""


#: Releases that must outlive a stopped call: the router renders on after a Stop, and the gate must
#: stay held until it has answered, or a GLM call would be sent into the render and hang.
_cleanups: set = set()


def _spawn(coro: Awaitable) -> None:
    t = asyncio.ensure_future(coro)
    _cleanups.add(t)
    t.add_done_callback(_cleanups.discard)


async def _release_after(task: asyncio.Future, held: AsyncExitStack) -> None:
    try:
        await asyncio.wait({task})
        if not task.cancelled():
            task.exception()                # retrieved: a stopped call's failure is no one's news
    finally:
        await held.aclose()


async def drain() -> None:
    """At shutdown: give every stopped call's release DRAIN_WAIT_S to finish, then cancel the rest
    (each would otherwise wait up to its whole request timeout)."""
    left = list(_cleanups)
    if not left:
        return
    _done, pending = await asyncio.wait(left, timeout=DRAIN_WAIT_S)
    for t in pending:
        t.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


def _honest(exc: client.ImageError, name: str) -> str:
    if exc.status == 503:
        return f"the image model is starting or unavailable on {name} — try again in a minute"
    return str(exc)


class ImageTool(Tool):
    name = "image"
    description = (
        "Create an image and save it into the project as a PNG: a texture, a sprite, an icon, a "
        "skybox, a picture of how a screen should look. `generate` makes one from a prompt; `edit` "
        "starts from images in the project or attached to this conversation. It renders on the "
        "model server's image model — progress is shown. Returns the path it wrote.")
    args_model = ImageArgs
    timeout_s = config.IMAGE_TOOL_TIMEOUT

    def __init__(self, settings: Callable[[], dict], servers: Callable[[], list], *,
                 transport=None) -> None:
        self._settings = settings
        self._servers = servers
        #: The registry's own FilesTool, set by build_registry — the SAME instance this run's base
        #: dir, project parts, approver and component scope are wired into.
        self.files = None
        self._transport = transport            # tests only

    def _remaining(self, started: float) -> float:
        return max(1.0, self.timeout_s - (time.monotonic() - started) - 5)

    @staticmethod
    def _stopped() -> bool:
        check = gate.run_stopped.get()
        try:
            return bool(check and check())
        except Exception:                      # noqa: BLE001 — a broken check is "not stopped"
            return False

    async def _until(self, aw: Awaitable, on_tick: Callable[[], None], keep: bool = False):
        """`aw`'s result, ticking `on_tick` every REPORT_S; raises _Stopped when the run is stopped
        (cancelling `aw` unless `keep`: a request the router already renders must run out)."""
        fut = asyncio.ensure_future(aw)
        last = time.monotonic()
        try:
            while True:
                done, _ = await asyncio.wait({fut}, timeout=STOP_POLL_S)
                if done:
                    return fut.result()
                if self._stopped():
                    raise _Stopped()
                if time.monotonic() - last >= REPORT_S:
                    last = time.monotonic()
                    on_tick()
        except BaseException:
            if not keep and not fut.done():
                fut.cancel()
            raise

    async def _source(self, rel: str) -> tuple[Optional[bytes], Optional[str]]:
        if rel.startswith(REF_PREFIX):
            src = attachment_path(rel[len(REF_PREFIX):])
            if src is None or not src.is_file():
                return None, f"{rel!r} is not an attachment of this conversation"
        else:
            src = self.files._resolve(rel)
            if not self.files._within_base(src) or self.files._is_glyph_own_code(src):
                return None, f"{rel!r} is not a file in this project"
            if not src.is_file():
                return None, f"{rel!r} does not exist"
        return src.read_bytes(), None

    async def run(self, args: ImageArgs) -> dict:
        if self.files is None:
            return {"ok": False, "error": "this run has no access to the project's files, so it cannot save an image"}
        if not args.path.lower().endswith(".png"):
            return {"ok": False, "error": f"path must end in .png, got {args.path!r}"}
        if args.aspect is not None and args.aspect not in ASPECTS:
            return {"ok": False, "error": f"aspect must be one of {', '.join(ASPECTS)}, got {args.aspect!r}"}
        target = self.files._resolve(args.path)
        refusal = await self.files.refuse_write(target, "write")
        if refusal is not None:
            return {"ok": False, "error": refusal}
        # After refuse_write, never before: its approver can wait on a PERSON, and that wait must be
        # the run's business, not this tool's own deadline.
        started = time.monotonic()

        sources: list[bytes] = []
        source_sizes: list[tuple[int, int]] = []
        if args.action == "edit":
            if not 1 <= len(args.images) <= MAX_SOURCES:
                return {"ok": False, "error": f"edit needs 1-{MAX_SOURCES} images, got {len(args.images)}"}
            for rel in args.images:
                data, err = await self._source(rel)
                if err is not None:
                    return {"ok": False, "error": err}
                # Decoded here, for every source, before the server is asked anything: a bad source
                # must not cost a swap of the chat model out of memory just to be refused.
                try:
                    src_img = Image.open(io.BytesIO(data))
                    src_img.load()
                except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
                    return {"ok": False, "error": f"{rel!r} is not an image: {exc}"}
                sources.append(data)
                source_sizes.append(src_img.size)
        elif args.images:
            return {"ok": False, "error": "images is only for action='edit'"}

        # Read fresh on every call: a run's registry outlives a settings save that switches it off.
        settings = self._settings()
        if not settings.get("image_gen_enabled"):
            return {"ok": False, "error": "image generation is not turned on"}
        servers = list(self._servers())
        found = await discovery.find("image", servers, transport=self._transport)
        if found is None:
            down = [s.name or s.id for s in discovery.unanswered(servers)]
            return {"ok": False, "error": (f"could not reach {', '.join(down)} to ask for an image model"
                                           if down else "no model server offers an image model")}
        name = found.server.name or found.server.id

        long_edge = config.IMAGE_LONG_EDGE
        if args.aspect or args.action == "generate":
            w, h = size_for(args.aspect or "1:1", long_edge)
        else:
            w, h = _scaled(*source_sizes[0], long_edge)
        held: Optional[AsyncExitStack] = AsyncExitStack()
        try:
            writer = gate.media(found.server.id, "image", session_id=gate.run_session.get())
            progress.report(f"waiting for {name} to be free…")
            gate_started = time.monotonic()
            try:
                # Off every clock around this call: a video holding the server is not this tool's
                # time (the dispatcher credits it, as it does a person's wait).
                with _offclock.off_the_clock():
                    await self._until(held.enter_async_context(writer), lambda: progress.report(
                        f"waiting for another render or the chat calls on {name}…"))
            except _Stopped:
                return {"ok": False, "error": "stopped"}
            # The request's own bound starts now, after the gate: the wait there is not its time.
            started += time.monotonic() - gate_started
            request = dict(prompt=args.prompt, size=f"{w}x{h}",
                           background="transparent" if args.transparent else "auto", seed=args.seed,
                           api_key=found.server.api_key or "", model=found.model,
                           timeout=self._remaining(started), transport=self._transport)
            progress.report(f"generating on {name}…")
            call = (client.generate(found.server.base_url, **request) if args.action == "generate"
                    else client.edit(found.server.base_url, images=sources, **request))
            task = asyncio.ensure_future(call)
            try:
                png = await self._until(task, lambda: progress.report(
                    f"generating on {name}… {int(time.monotonic() - started)} s"), keep=True)
            except BaseException as exc:
                # Stopped, cancelled (a branch stopped, the dispatcher's bound, shutdown) or failed:
                # while the request still runs, the router renders on — keep chat off the model
                # until it answers. Only a request that is over may let the gate go here.
                if not task.done():
                    _spawn(_release_after(task, held))
                    held = None
                if isinstance(exc, _Stopped):
                    return {"ok": False, "error": "stopped"}
                raise
        except client.ImageError as exc:
            return {"ok": False, "error": _honest(exc, name)}
        finally:
            if held is not None:
                await held.aclose()

        try:
            img = Image.open(io.BytesIO(png))
            img.load()
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            return {"ok": False, "error": f"the provider's answer was not an image: {exc}"}
        img = _png_safe(img)

        # Encode to a temp file in the SAME directory (so the final os.replace is a same-filesystem
        # rename, not a copy), verify what actually landed on disk, and only then swap it in. A
        # failed encode (an odd mode, a full disk), a failed verification, or even a parent
        # directory that turns out not to be one, never touches `target` — regenerating an existing
        # asset must not be able to destroy it (spec §6.2), and none of this may escape as an
        # uncaught exception.
        tmp_path: Optional[Path] = None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), suffix=".png.tmp")
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                mode = stat.S_IMODE(target.stat().st_mode)
            except FileNotFoundError:
                mode = NEW_FILE_MODE
            os.chmod(tmp_path, mode)
            img.save(tmp_path, format="PNG")
            with Image.open(tmp_path) as check:
                check.load()
                on_disk = check.size
                transparent = _has_transparency(check)
            if on_disk != img.size:
                raise OSError(f"on disk is {on_disk}, expected {img.size}")
            os.replace(tmp_path, target)
        except (OSError, UnidentifiedImageError) as exc:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
            return {"ok": False, "error": f"{args.path} was not written: {exc}"}

        out = {"ok": True, "path": args.path, "width": on_disk[0], "height": on_disk[1],
               "seconds": round(time.monotonic() - started, 1),
               "transparent": transparent}
        # The person always sees it; the model sees it only with vision on (spec §7.2).
        out["screenshot_b64" if settings.get("browser_vision") else "preview_b64"] = \
            preview_b64(target.read_bytes())
        return out
