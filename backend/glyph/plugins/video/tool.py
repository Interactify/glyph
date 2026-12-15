"""Make one short MP4 with the router's video model and write it into the project.

A simple blocking call — the agent needs the clip to go on — that holds its server's gate for the
render, so Glyph's own chat calls to that server wait in Glyph's queue instead of in a hanging HTTP
request (gate.py). Every path it writes is judged by the registry's own FilesTool (`refuse_write`),
as the image tool's are. Stop, the 20-minute job deadline and the tool clock all end the same way:
the router's job is cancelled, given up to 5 s to turn `cancelled` so the next chat call does not hit
a GPU still rendering, and deleted. The model sees only what it can act on; never media.
"""
from __future__ import annotations

import asyncio
import base64
import os
import re
import shutil
import stat
import time
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from typing import Awaitable, Callable, Literal, Optional

from pydantic import BaseModel, Field

from glyph import config
from glyph.agent import progress
from glyph.documents.attachments import REF_PREFIX
from glyph.media import discovery, gate
from glyph.media.attachments import attachment_path
from glyph.plugins.video.client import VideoClient, VideoError
from glyph.tools.base import Tool

#: The router renders 768x448 with 8 turbo steps in about a minute for 5 s; 1344x768 takes ~6 min.
SIZES: dict[str, str] = {"fast": "768x448", "wide": "864x480", "tall": "448x768", "full": "1344x768"}
POLL_S = 3.0
#: How often a wait (the gate, the create, a poll) looks at the run's stop flag.
STOP_POLL_S = 0.5
WAIT_REPORT_S = 3.0
JOB_DEADLINE_S = 20 * 60
#: The router interrupts a render in ~1.5 s (measured); past 5 s it is not worth holding Stop for.
CANCEL_WAIT_S = 5.0
RETRY_BACKOFF_S = (3.0, 6.0, 12.0)
NEW_FILE_MODE = 0o644
TERMINAL = ("completed", "failed", "cancelled")
LOST = "the video server restarted and lost the job — try again"
#: The router's limit per image (2026-10-09). Decimal MB: if the router means MiB, this refuses a
#: still slightly early with a clear message rather than sending one it would refuse.
MAX_IMAGE_BYTES = 20 * 1000 * 1000
#: The router's limit per reference video or audio clip (2026-11-11: 200 MiB; decimal here, as above).
MAX_MEDIA_BYTES = 200 * 1000 * 1000
#: The router takes png, jpeg and webp; judged by the bytes, not the name.
_IMAGE_KINDS = (("image/png", lambda h: h.startswith(b"\x89PNG\r\n\x1a\n")),
                ("image/jpeg", lambda h: h.startswith(b"\xff\xd8\xff")),
                ("image/webp", lambda h: h[:4] == b"RIFF" and h[8:12] == b"WEBP"))
#: A session or tool-call id that names one file under GLYPH_HOME/videos — never "..", never a path.
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]+")


class _Stopped(Exception):
    pass


class _Deadline(Exception):
    pass


class VideoReference(BaseModel):
    path: str = Field(description=(
        "An image (png, jpeg, webp, up to 20 MB), a video or an audio clip (2-15 s, up to 200 MB): "
        "a project path, or a file the person attached in chat as `attachment:<name>`."))
    label: Optional[str] = Field(default=None, description=(
        "To choose its number: e.g. \"Picture 2\", \"Video 1\", \"Audio 1\". Give one to every "
        "reference or to none; without labels they are numbered in the order listed."))
    sound: bool = Field(default=False, description=(
        "A video only: its own sound is a reference too, and it gets the next <Audio N> as well."))


class VideoArgs(BaseModel):
    prompt: str = Field(description=(
        "What the clip shows, as one shot: subject, action, setting, camera, light."))
    path: str = Field(description=(
        "Where to save it, relative to the project, ending in .mp4 — e.g. media/lighthouse.mp4. "
        "An existing file is replaced."))
    seconds: float = Field(default=5, ge=1, le=15, description="Length, 1-15 seconds.")
    size: Optional[Literal["fast", "wide", "tall", "full"]] = Field(default=None, description=(
        "fast = 768x448 (about a minute for 5 s), wide = 864x480, tall = 448x768 (portrait), "
        "full = 1344x768 (about 6 minutes for 5 s). Leave it out for fast — or, with `image`, for "
        "a clip the shape of the still (a portrait still gives a portrait clip)."))
    seed: Optional[int] = Field(default=None, description="Only to reproduce an earlier clip exactly.")
    image: Optional[str] = Field(default=None, description=(
        "Image to video: the still the clip starts from — a png, jpeg or webp up to 20 MB, as a "
        "project path (e.g. one made with the `image` tool), or an image the person attached in "
        "chat as `attachment:<name>`, exactly as the message it was attached with names it."))
    last_image: Optional[str] = Field(default=None, description=(
        "With `image` only: a still the clip should end on, given the same way."))
    image_fit: Literal["crop", "pad", "stretch"] = Field(default="crop", description=(
        "How a still of another shape than `size` is fitted: crop (default), pad or stretch."))
    references: Optional[list[VideoReference]] = Field(default=None, max_length=12, description=(
        "Reference mode, instead of `image`: up to 9 images, 3 videos and 3 audio clips (12 in all) "
        "the clip is made from — people, things, places, a motion or camera move, a voice, music. "
        "The prompt cites them as <Picture N>, <Video N> and <Audio N>, numbered from 1 per kind in "
        "the order listed (a video with `sound` also takes the next <Audio N>, before its "
        "<Video N>), or as their `label`s say. Audio needs an image or a video beside it. Slower "
        "than a clip from text."))


class VideoTool(Tool):
    name = "video"
    description = (
        "Make a short video clip (MP4, with sound) with the video model on your model router and save "
        "it into the project: a cutscene, a trailer shot, a hero clip for a website. To animate a "
        "still the project already has (one made with `image`, a screenshot, concept art) or one the "
        "person attached, pass it as `image`: the clip starts from it. Blocks until the clip is "
        "written; progress is shown. While it renders, some chat models on the same server wait. "
        "Returns the path it wrote.")
    args_model = VideoArgs
    #: 25 min: a `full` clip is ~6 min of render, and time queued at the gate counts too, so a long
    #: queue of videos fails visibly instead of hanging.
    timeout_s = 1500

    def __init__(self, settings: Callable[[], dict], servers: Callable[[], list], files=None,
                 transport=None, now: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self._settings = settings
        self._servers = servers
        #: The registry's own FilesTool, set by build_registry (as the image tool's is).
        self.files = files
        self._transport = transport           # tests only
        self._now = now
        self._sleep = sleep

    # ── stop-aware waiting ──────────────────────────────────────────────────────────────────────

    @staticmethod
    def _stopped() -> bool:
        """The run's Stop, as the engine binds it for every task of the run (gate.run_stopped) —
        the same flag a chat call held at this gate listens to. A check that raises reads as not
        stopped: a broken flag must not end every video."""
        fn = gate.run_stopped.get()
        if fn is None:
            return False
        try:
            return bool(fn())
        except Exception:                    # noqa: BLE001
            return False

    async def _until(self, aw: Awaitable, on_tick: Optional[Callable[[], None]] = None,
                     keep: bool = False):
        """`aw`'s result, or `_Stopped` as soon as Stop is seen (every STOP_POLL_S). `aw` runs as
        its own task so Stop need not wait for it: a create that hangs for its whole CREATE_TIMEOUT
        must not hold Stop that long. On any exit the task is cancelled — unless `keep`, when the caller owns
        it (a create the router may already have accepted must be followed to its job id).
        `on_tick` runs on each tick `aw` is still not done — never before the first, so a gate that
        is free says nothing about waiting."""
        task = asyncio.ensure_future(aw)
        try:
            while True:
                if task.done():
                    return task.result()
                if self._stopped():
                    raise _Stopped
                tick = asyncio.ensure_future(self._sleep(STOP_POLL_S))
                try:
                    await asyncio.wait({task, tick}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    tick.cancel()
                if not task.done() and on_tick is not None:
                    on_tick()
        finally:
            if not task.done() and not keep:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    # The task's own cancellation is ours to swallow; a cancel aimed at THIS task
                    # (Stop's branch cancel, the tool clock) arriving meanwhile is not.
                    if asyncio.current_task().cancelling():
                        raise
                except Exception:              # noqa: BLE001 — it was being thrown away
                    pass

    async def _pause(self, seconds: float) -> None:
        for _ in range(max(1, round(seconds / STOP_POLL_S))):
            if self._stopped():
                raise _Stopped
            await self._sleep(STOP_POLL_S)

    # ── the call ────────────────────────────────────────────────────────────────────────────────

    async def run(self, args: VideoArgs) -> dict:
        if self.files is None:
            return {"ok": False, "error": "this run has no access to the project's files, so it cannot save a video"}
        if not args.path.lower().endswith(".mp4"):
            return {"ok": False, "error": f"path must end in .mp4, got {args.path!r}"}
        # Read fresh on every call: a run's registry outlives a settings save that switches video off.
        if not self._settings().get("video_gen_enabled"):
            return {"ok": False, "error": "video generation is not turned on"}
        if args.last_image and not args.image:
            return {"ok": False, "error": "last_image needs image: the still the clip starts from"}
        if args.references and args.image:
            return {"ok": False, "error": "references and image cannot be combined: cite a <Picture N> "
                    "in the prompt as the first frame instead"}
        target = self.files._resolve(args.path)
        refusal = await self.files.refuse_write(target, "write")
        if refusal is not None:
            return {"ok": False, "error": refusal}
        # Every still is judged before the router is asked anything: a bad one must not cost a
        # swap of the chat model out of memory just to be refused.
        stills: list[Optional[str]] = []
        for rel in (args.image, args.last_image):
            if rel is None:
                stills.append(None)
                continue
            url, err = await self._still(rel)
            if err is not None:
                return {"ok": False, "error": err}
            stills.append(url)
        first, last = stills
        refs: list[dict] = []
        for ref in args.references or []:
            url, err = await self._medium(ref.path)
            if err is not None:
                return {"ok": False, "error": err}
            item = {"data": url, "name": ref.path}
            if ref.label:
                item["label"] = ref.label
            if ref.sound:
                item["audio"] = True
            refs.append(item)
        # No size chosen: fast for a clip from text; with a still, the router follows its shape.
        size = SIZES[args.size] if args.size else (None if first else SIZES["fast"])
        servers = list(self._servers())
        found = await discovery.find("video", servers, now=self._now, transport=self._transport)
        if found is None:
            return {"ok": False, "error": _no_video(servers)}
        name = found.server.name or found.server.id
        client = VideoClient(found.server.base_url, found.server.api_key, transport=self._transport)

        held = AsyncExitStack()
        handed_off = False
        try:
            waited = [None]
            writer = gate.video(found.server.id, session_id=gate.run_session.get())

            def waiting() -> None:
                t = self._now()
                if waited[0] is None or t - waited[0] >= WAIT_REPORT_S:
                    waited[0] = t
                    if writer.behind_another_render():
                        progress.report(f"waiting for another video on {name} to finish…")
                    else:
                        progress.report(f"waiting for the chat calls on {name} to finish…")
            try:
                await self._until(held.enter_async_context(writer), on_tick=waiting)
            except _Stopped:
                return {"ok": False, "error": "stopped"}

            progress.report(f"starting the video model on {name}…")
            create = asyncio.ensure_future(client.create(
                found.model, args.prompt, float(args.seconds), size, seed=args.seed,
                input_reference=first, last_frame=last,
                image_fit=args.image_fit if first else None, references=refs or None))
            try:
                job = await self._until(create, keep=True)
            except (_Stopped, asyncio.CancelledError) as exc:
                # The router may already have accepted the POST — it answers only once the chat
                # model is swapped out — so a create given up on can still start a render. The
                # gate goes with the create to a cleanup that follows it to its job id, cancels
                # and deletes that job, and only then lets chat calls back onto the server.
                _spawn_cleanup(self._settle(create, client, held))
                handed_off = True
                if isinstance(exc, asyncio.CancelledError):
                    raise
                return {"ok": False, "error": "stopped"}
            except VideoError as exc:
                if exc.kind == "unavailable":
                    return {"ok": False, "error": f"the video model could not start on {name} (memory)"}
                return {"ok": False, "error": exc.message}
            job_id = str((job or {}).get("id") or "")
            if not job_id:
                return {"ok": False, "error": f"the video server on {name} answered without a job id"}
            return await self._follow(client, job_id, job, args, target, name, size)
        finally:
            if not handed_off:
                await held.aclose()

    async def _read(self, rel: str, limit: int) -> tuple[Optional[bytes], Optional[str]]:
        """Up to `limit` + 1 bytes of `rel`, or why not. Confined as the image tool's edit sources
        are — this project, never Glyph's own code — plus this conversation's own attachments."""
        if rel.startswith(REF_PREFIX):
            src = attachment_path(rel[len(REF_PREFIX):])
            if src is None:
                return None, f"{rel!r} is not a file attached in this conversation"
        else:
            src = self.files._resolve(rel)
            if not self.files._within_base(src) or self.files._is_glyph_own_code(src):
                return None, f"{rel!r} is not a file in this project"
        try:
            if not stat.S_ISREG(src.stat().st_mode):
                return None, f"{rel!r} does not exist"
        except OSError:
            return None, f"{rel!r} does not exist"
        try:
            return await asyncio.to_thread(_read_at_most, src, limit + 1), None
        except OSError as exc:
            return None, f"{rel!r} could not be read: {exc}"

    async def _still(self, rel: str) -> tuple[Optional[str], Optional[str]]:
        """`rel`, an image, as a data URL, or why not."""
        data, err = await self._read(rel, MAX_IMAGE_BYTES)
        if err is not None:
            return None, err
        # Judged on what was read, not on a stat before it: a file can grow between the two.
        if len(data) > MAX_IMAGE_BYTES:
            return None, f"{rel!r} is over 20 MB; the video model takes up to 20 MB"
        mime = next((m for m, ok in _IMAGE_KINDS if ok(data[:12])), None)
        if mime is None:
            return None, f"{rel!r} is not a png, jpeg or webp image"
        b64 = await asyncio.to_thread(lambda: base64.b64encode(data).decode("ascii"))
        return f"data:{mime};base64,{b64}", None

    async def _medium(self, rel: str) -> tuple[Optional[str], Optional[str]]:
        """`rel`, a reference — an image, a video or an audio clip — as a data URL, or why not. The
        router tells video from audio itself (it decodes them); an image is judged here as a still is."""
        data, err = await self._read(rel, MAX_MEDIA_BYTES)
        if err is not None:
            return None, err
        mime = next((m for m, ok in _IMAGE_KINDS if ok(data[:12])), None)
        if mime is not None and len(data) > MAX_IMAGE_BYTES:
            return None, f"{rel!r} is over 20 MB; the video model takes images up to 20 MB"
        if len(data) > MAX_MEDIA_BYTES:
            return None, f"{rel!r} is over 200 MB; the video model takes videos and audio up to 200 MB"
        b64 = await asyncio.to_thread(lambda: base64.b64encode(data).decode("ascii"))
        return f"data:{mime or 'application/octet-stream'};base64,{b64}", None

    async def _settle(self, create: asyncio.Future, client: VideoClient, held: AsyncExitStack) -> None:
        """A create given up on (Stop, or the call cancelled): wait for its answer — bounded by the
        client's own CREATE_TIMEOUT — and if it made a job, cancel and delete it. The gate, held
        all along, is released last, whatever happens here (shutdown cancels this task)."""
        try:
            try:
                job = await create
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                job = None
            except Exception:                  # noqa: BLE001 — no job was made, or none is known
                job = None
            job_id = str((job or {}).get("id") or "") if isinstance(job, dict) else ""
            if job_id:
                await self._cancel(client, job_id)
                await client.delete(job_id)
        finally:
            if not create.done():
                create.cancel()
            await held.aclose()

    async def _follow(self, client: VideoClient, job_id: str, job: dict, args: VideoArgs,
                      target: Path, name: str, size: Optional[str]) -> dict:
        """From a created job to a file in the project. Whatever happens, the job is deleted and no
        temp file is left; a job still running is cancelled first and given CANCEL_WAIT_S to stop."""
        created = self._now()
        tmp = target.parent / (target.name + ".tmp")
        running = True                      # the job may still be using the GPU
        try:
            while True:
                status = job.get("status")
                if status in TERMINAL:
                    running = False
                if status == "completed":
                    break
                if status == "failed":
                    err = job.get("error")
                    msg = err.get("message") if isinstance(err, dict) else None
                    return {"ok": False, "error": msg or "the video failed on the server"}
                if status == "cancelled":
                    return {"ok": False, "error": "the video was cancelled on the server"}
                progress.report(_rendering(int(self._now() - created), job.get("progress")))
                await self._pause(POLL_S)
                if self._now() - created >= JOB_DEADLINE_S:
                    raise _Deadline
                job = await self._get(client, job_id)

            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                await self._until(client.download(job_id, tmp))
                with tmp.open("rb") as f:
                    head = f.read(12)
                # An MP4 opens with its `ftyp` box; an HTML error page or an empty body does not.
                if len(head) < 12 or b"ftyp" not in head[4:12]:
                    return {"ok": False, "error": "the video server's answer was not an MP4 video"}
                try:
                    mode = stat.S_IMODE(target.stat().st_mode)
                except FileNotFoundError:
                    mode = NEW_FILE_MODE
                os.chmod(tmp, mode)
                os.replace(tmp, target)
            except VideoError as exc:
                return {"ok": False, "error": f"the video could not be downloaded: {exc.message}"}
            except OSError as exc:
                return {"ok": False, "error": f"{args.path} was not written: {exc}"}

            gen = job.get("generation_s")
            out = {"ok": True, "path": args.path,
                   "seconds": _number(job.get("seconds"), float(args.seconds)),
                   # The router's own: with a still and no size, only it knows the shape.
                   "size": str(job.get("size") or size or "the router's default"),
                   "seed": job.get("seed", args.seed),
                   "render_s": round(float(gen), 1) if isinstance(gen, (int, float))
                   else round(self._now() - created, 1)}
            if args.image:
                out["image_to_video"] = True
            if isinstance(job.get("references"), list):   # the label each reference got
                out["references"] = job["references"]
            copy = await _session_copy(target)
            if copy is not None:
                out.update(has_video=True, _video_copy=str(copy))
            return out
        except _Stopped:
            await self._cancel(client, job_id)
            running = False
            return {"ok": False, "error": "stopped"}
        except _Deadline:
            await self._cancel(client, job_id)
            running = False
            return {"ok": False, "error": "the video did not finish within 20 minutes"}
        except VideoError as exc:
            if exc.kind == "not_found":
                running = False
                return {"ok": False, "error": LOST}
            if exc.kind in ("network", "timeout"):
                return {"ok": False, "error": f"lost contact with the video server on {name}: {exc.message}"}
            return {"ok": False, "error": exc.message}
        except asyncio.CancelledError:
            # Stop cancelled the branch, or the tool clock ran out: the task dies, the render must not.
            if running:
                await self._cancel(client, job_id)
                running = False
            raise
        finally:
            await client.delete(job_id)
            tmp.unlink(missing_ok=True)

    async def _get(self, client: VideoClient, job_id: str) -> dict:
        """One poll, with the network retried RETRY_BACKOFF_S apart: a render keeps the router busy
        enough that one read can time out without anything being wrong."""
        for backoff in (*RETRY_BACKOFF_S, None):
            try:
                return await self._until(client.get(job_id))
            except VideoError as exc:
                if exc.kind not in ("network", "timeout") or backoff is None:
                    raise
            await self._pause(backoff)
        raise AssertionError("unreachable")

    async def _cancel(self, client: VideoClient, job_id: str) -> None:
        """Cancel and wait — bounded by CANCEL_WAIT_S on both clocks — until the job is terminal."""
        try:
            async with asyncio.timeout(CANCEL_WAIT_S + 1):
                with suppress(VideoError):
                    await client.cancel(job_id)
                end = self._now() + CANCEL_WAIT_S
                while self._now() < end:
                    try:
                        job = await client.get(job_id)
                    except VideoError as exc:
                        if exc.kind == "not_found":
                            return
                        job = {}
                    if job.get("status") in TERMINAL:
                        return
                    await self._sleep(STOP_POLL_S)
        except TimeoutError:
            pass


#: Cleanups that outlive the call that started them (`_settle`). Held here so none is garbage
#: collected mid-flight, and so the plugin's shutdown can finish or cancel them (`drain`).
_cleanups: set[asyncio.Task] = set()


def _spawn_cleanup(coro) -> asyncio.Task:
    task = asyncio.get_running_loop().create_task(coro)
    _cleanups.add(task)
    task.add_done_callback(_cleanups.discard)
    return task


async def drain(timeout: float = CANCEL_WAIT_S + 1) -> None:
    """Give outstanding cleanups `timeout` to finish, then cancel them — each releases its gate in
    `finally` either way."""
    pending = [t for t in _cleanups if not t.done()]
    if not pending:
        return
    _done, still = await asyncio.wait(pending, timeout=timeout)
    for t in still:
        t.cancel()
    if still:
        await asyncio.gather(*still, return_exceptions=True)


def _no_video(servers) -> str:
    """Why no video server was found, naming the configured servers: unreachable is not "none"."""
    silent = discovery.unanswered(servers)
    names = ", ".join(s.name or s.id for s in silent)
    if servers and len(silent) == len(servers):
        return f"could not reach your model servers ({names}) to look for a video model"
    if silent:
        return (f"none of your model servers that answered offers a video model; {names} did not "
                "answer")
    listed = ", ".join(s.name or s.id for s in servers)
    return f"none of your model servers ({listed}) offers a video model" if servers else \
        "no model server is configured, so there is no video model"


def _rendering(elapsed: int, pct) -> str:
    """The router's progress counts its sampler's steps (3 → 15 → … → 100) since 2026-10-09, so it
    is said as it is; without one, only the time is."""
    if isinstance(pct, (int, float)) and not isinstance(pct, bool):
        return f"rendering… {elapsed} s ({int(pct)} %)"
    return f"rendering… {elapsed} s"


def _read_at_most(p: Path, n: int) -> bytes:
    with p.open("rb") as f:
        return f.read(n)


def _number(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


async def _session_copy(target: Path) -> Optional[Path]:
    """The conversation's own copy, GLYPH_HOME/videos/<session>/<tool call id>.mp4, beside the
    screenshots: the project file may be replaced by the next clip, the player must not change.
    None when this call has no session or call id (outside a run), or the copy failed — then the
    row shows no player rather than a broken one."""
    session, call = gate.run_session.get(), progress.call_id.get()
    if not _SAFE_ID.fullmatch(session or "") or not _SAFE_ID.fullmatch(call or ""):
        return None
    dest = Path(config.GLYPH_HOME) / "videos" / session / f"{call}.mp4"
    part = dest.with_name(dest.name + ".tmp")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        # A clip is megabytes: copied on the loop, every session's stream stalls for it.
        await asyncio.to_thread(shutil.copyfile, target, part)
        os.replace(part, dest)
    except OSError:
        part.unlink(missing_ok=True)
        return None
    return dest
